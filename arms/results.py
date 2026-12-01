"""Reconcile owned reservations and verify QNAP results without changing them."""
import json
import re
from pathlib import Path

from .booking import entries, owns, save
from .config import setting
from .identity import key
from .recording_state import QUALITY_FAILURES, axes, encoding_state
from .storage import media_details, probe_media

GRACE = 30 * 60 * 1000
ENCODE_GRACE = 2 * 60 * 60 * 1000


def worker_states(root, relevant):
    if not relevant:
        return {}
    states = {}
    try:
        for job in (Path(root) / ".qnap-encode-queue").iterdir():
            if not re.fullmatch(r"[a-f0-9]{64}", job.name) or job.is_symlink():
                continue
            request = read_metadata(job / "request.json")
            source = request.get("input")
            if source not in relevant or request.get("profile") != setting("QNAP_QUEUE_PROFILE", "h265-hq"):
                continue
            asset = relevant[source]
            mtime = asset.get("mtime_ns")
            if request.get("size") != asset["size"] or mtime is not None and request.get("mtime") != mtime // 10**9:
                continue
            status = read_metadata(job / "status.json")
            if not status:
                status = {"state": "cancelled" if (job / "cancel").is_file() else "queued"}
            result = read_metadata(job / "result.json") if status.get("state") == "done" else {}
            if source in states:
                states[source] = {"state": "ambiguous"}
                continue
            states[source] = {"job_id": job.name, "state": status.get("state"), "attempt": status.get("attempt"),
                              "elapsed_seconds": result.get("elapsedSeconds"), "source_seconds": result.get("sourceSeconds"),
                              "output_seconds": result.get("outputSeconds"), "output_bytes": result.get("bytes")}
    except OSError:
        pass
    return states


def read_metadata(path):
    try:
        if not path.is_symlink() and path.stat().st_size <= 65536:
            value = json.loads(path.read_text())
            if isinstance(value, dict):
                return value
    except (OSError, ValueError):
        pass
    return {}


def record_for(entry, records, owned_assets):
    occurrence = [record for record in records
                  if record.get("programId") == entry["program_id"] and record.get("channelId") == entry["channel_id"]
                  and key(record.get("name")) == key(entry["name"])
                  and abs(record["startAt"] - entry["start_ms"]) < 86400000]
    known = next((record for record in occurrence if record["id"] == entry.get("recorded_id")), None)
    if known:
        return known
    ids = {rid for asset in owned_assets for rid in asset.get("recorded_ids", ())}
    matches = [record for record in occurrence
               if record["id"] in ids or record.get("isRecording") and entry.get("reserve_id")]
    return matches[0] if len(matches) == 1 else None


def reconcile(db, reserves, records, assets, root, storage, now, site=None):
    attempts = entries(db)
    linked_assets = {}
    for asset in assets:
        parts = Path(asset["path"]).parts
        if len(parts) > 2 and parts[0] in {"ARM", "ARMs"}:
            linked_assets.setdefault("/".join(parts[:2]), []).append(asset)
    jobs = worker_states(root, {asset["path"]: asset for asset in assets if asset["media_kind"] == "recording_ts"
                                and asset["path"].startswith(("ARM/", "ARMs/"))}) if (
                                    root is not None and "free_bytes" in storage and setting("QNAP_ENABLED") == "1"
                                ) else {}
    for entry in attempts:
        if site and entry.get("site") not in (None, site):
            continue
        if entry["state"] in {"rejected", "cancelled"} or axes(entry)[0] == "deleted":
            continue
        matches = [reserve for reserve in reserves if owns(entry, reserve)]
        if len(matches) > 1:
            save(db, entry, now, "review", "multiple_matching_reservations")
            continue
        reserve = matches[0] if matches else None
        if reserve:
            if entry.get("reserve_id") not in (None, reserve["id"]):
                save(db, entry, now, "review", "reservation_id_changed_with_same_marker")
                continue
            changed_time = entry["start_ms"] != reserve["startAt"] or entry["end_ms"] != reserve["endAt"]
            save(db, entry, now, reason="broadcast_time_changed" if changed_time else "reservation_reconciled",
                 reserve_id=reserve["id"], start_ms=reserve["startAt"], end_ms=reserve["endAt"])
        own_assets = linked_assets.get(entry["directory"], [])
        record = record_for(entry, records, own_assets)
        if record:
            drop = record.get("dropLogFile") or record.get("dropLog") or {}
            save(db, entry, now, reason="epgstation_record_observed", recorded_id=record["id"],
                 epg_recording_window_seconds=(record["endAt"] - record["startAt"]) / 1000,
                 epg_drop_counts={field: drop.get(field) for field in ("dropCnt", "errorCnt", "scramblingCnt")})
            if record.get("isRecording"):
                save(db, entry, now, "recording", "epgstation_recording", recording_state="recording")
                continue
        if entry["state"] in {"failed", "waiting_rerun"} and axes(entry)[0] in QUALITY_FAILURES:
            if not reserve or reserve["endAt"] <= now:
                save(db, entry, now, "waiting_rerun", "confirmed_recording_failure")
            continue
        if record:
            check_record(db, entry, record, own_assets, jobs, root, storage, now)
        elif entry["state"] in {"cancelling", "cancel_uncertain"}:
            # A missing row alone cannot prove whether it was cancelled or started.
            if not reserve:
                save(db, entry, now, "review", "cancellation_outcome_unverified")
        elif reserve:
            state = "review" if reserve.get("isConflict") or reserve.get("isSkip") or reserve.get("isOverlap") else "reserved"
            if now > entry["end_ms"] + GRACE:
                state = "review"
            save(db, entry, now, state, "reservation_status_observed", recording_state=state)
        elif entry["state"] in {"submitting", "uncertain"}:
            save(db, entry, now, "uncertain", "post_outcome_not_proven")
        elif entry["state"] == "completed" and "free_bytes" not in storage:
            continue
        elif entry["state"] in {"completed", "recorded", "encoding", "recording"} or now > entry["end_ms"] + GRACE:
            save(db, entry, now, "review", "recorded_result_missing_or_unobservable", recording_state="review")
        elif now < entry["start_ms"]:
            save(db, entry, now, "review", "reservation_missing_before_broadcast")
    return attempts


def check_record(db, entry, record, assets, jobs, root, storage, now):
    drop = record.get("dropLogFile") or record.get("dropLog") or {}
    dropped = any(drop.get(k, 0) for k in ("dropCnt", "errorCnt", "scramblingCnt"))
    if "free_bytes" not in storage:
        if dropped and axes(entry)[0] != "success":
            save(db, entry, now, "failed", "recording_error_counters", recording_state="failed")
        return

    linked = [asset for asset in assets if record["id"] in asset.get("recorded_ids", ())]
    ts = next((asset for asset in linked if asset["media_kind"] == "recording_ts"), None)
    mp4 = next((asset for asset in linked if asset["media_kind"] == "encoded"), None)
    job = (jobs.get(ts["path"]) if ts else None) or entry.get("qnap_worker") or {}
    elapsed = (entry["end_ms"] - entry["start_ms"]) / 1000
    ts_valid, ts_details, ts_key = inspect_file(root, ts, entry, "ts", elapsed, "mpegts")
    mp4_valid, mp4_details, mp4_key = inspect_file(root, mp4, entry, "mp4", elapsed, "mp4")
    source_bad = ts_details is not None and not ts_valid
    quality_valid = mp4_valid or (ts_valid and not dropped)
    quality = ("success" if quality_valid else "failed" if dropped else "corrupt" if source_bad else "review")
    encoding = encoding_state(entry, job, record, mp4_valid)
    if mp4_details is not None and not mp4_valid and encoding == "not_started":
        encoding = "failed"
    fields = dict(recording_state=quality, encoding_state=encoding, integrity_verified=quality_valid,
                  ts_bytes=ts["size"] if ts else None, mp4_bytes=mp4["size"] if mp4 else None,
                  ts_integrity_verified=ts_valid, mp4_integrity_verified=mp4_valid,
                  ts_probe_fingerprint=ts_key if ts_valid else None,
                  mp4_probe_fingerprint=mp4_key if mp4_valid else None,
                  media_details={"ts": ts_details, "mp4": mp4_details}, qnap_worker=job)

    # Keep the previous lifecycle field for old clients; the two axes determine collection and retry.
    if quality in QUALITY_FAILURES:
        legacy, reason = "failed", "recording_error_counters" if dropped else "source_ts_integrity_failed"
    elif encoding == "running" or encoding == "queued":
        legacy, reason = "encoding", "encode_activity_observed"
    elif mp4_valid or ts_valid and encoding == "not_applicable":
        legacy, reason = "completed", "playable_media_verified"
    elif encoding == "cancelled":
        legacy, reason = "review", "qnap_encode_cancelled"
    elif encoding == "failed":
        legacy, reason = "review", "encoded_file_failed"
    elif ts and not mp4 and now <= entry["end_ms"] + ENCODE_GRACE and entry["state"] != "completed":
        legacy, reason = "recorded", "ts_linked_waiting_for_encoding"
    else:
        legacy, reason = "review", "media_confirmation_needed"
    save(db, entry, now, legacy, reason, **fields)


def inspect_file(root, asset, entry, kind, elapsed, container):
    if not asset:
        return False, None, None
    fingerprint = [asset["path"], asset["size"], asset.get("inode"), asset.get("mtime_ns"), elapsed]
    if entry.get(f"{kind}_probe_fingerprint") == fingerprint and entry.get(f"{kind}_integrity_verified"):
        return True, (entry.get("media_details") or {}).get(kind), fingerprint
    valid = probe_media(root, asset, elapsed, container)
    return valid, media_details(root, asset), fingerprint

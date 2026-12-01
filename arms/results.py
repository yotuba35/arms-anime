"""Reconcile owned reservations and verify QNAP results without changing them."""
import json
import re
from pathlib import Path

from .booking import entries, owns, save
from .config import setting
from .identity import key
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
            if not status and (job / "cancel").is_file():
                status = {"state": "cancelled"}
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
        if entry["state"] in {"rejected", "waiting_rerun", "cancelled"}:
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
                save(db, entry, now, "recording", "epgstation_recording")
                continue
        if entry["state"] == "failed":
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
            save(db, entry, now, state, "reservation_status_observed")
        elif entry["state"] in {"submitting", "uncertain"}:
            save(db, entry, now, "uncertain", "post_outcome_not_proven")
        elif entry["state"] == "completed" and "free_bytes" not in storage:
            continue
        elif entry["state"] in {"completed", "recorded", "encoding", "recording"} or now > entry["end_ms"] + GRACE:
            save(db, entry, now, "review", "recorded_result_missing_or_unobservable")
        elif now < entry["start_ms"]:
            save(db, entry, now, "review", "reservation_missing_before_broadcast")
    return attempts


def check_record(db, entry, record, assets, jobs, root, storage, now):
    drop = record.get("dropLogFile") or record.get("dropLog") or {}
    if "free_bytes" not in storage:
        if any(drop.get(k, 0) for k in ("dropCnt", "errorCnt", "scramblingCnt")):
            save(db, entry, now, "failed", "recording_error_counters")
        return
    linked = [asset for asset in assets if record["id"] in asset.get("recorded_ids", ())]
    ts = next((asset for asset in linked if asset["media_kind"] == "recording_ts"), None)
    mp4 = next((asset for asset in linked if asset["media_kind"] == "encoded"), None)
    job = jobs.get(ts["path"]) if ts else None
    save(db, entry, now, reason="nas_media_observed",
         ts_bytes=ts["size"] if ts else None, mp4_bytes=mp4["size"] if mp4 else None,
         **({"qnap_worker": job} if job else {}))
    if any(drop.get(k, 0) for k in ("dropCnt", "errorCnt", "scramblingCnt")):
        save(db, entry, now, "failed", "recording_error_counters")
        return
    needs_ts = entry.get("retain_ts", True) or not entry.get("encode_profile")
    if not ts and needs_ts:
        save(db, entry, now, "review", "original_file_unverified")
        return
    durations = (entry["end_ms"] - entry["start_ms"]) / 1000
    ts_fingerprint = [ts["path"], ts["size"], ts.get("inode"), ts.get("mtime_ns")] if ts else None
    if ts and entry.get("ts_probe_fingerprint") != ts_fingerprint:
        verified = probe_media(root, ts, durations, "mpegts")
        details = media_details(root, ts) if verified else None
        fields = {"ts_probe_fingerprint": ts_fingerprint} if verified else {}
        save(db, entry, now, reason="original_ts_checked", ts_integrity_verified=verified,
             media_details=(entry.get("media_details") or {}) | {"ts": details}, **fields)
    worker_state = (job or {}).get("state")
    if record.get("isEncoding") or worker_state in {"queued", "running", "encoding", "waiting", "working"}:
        save(db, entry, now, "encoding", "encode_activity_observed")
        return
    only_ts = "encode_profile" in entry and entry["encode_profile"] is None
    if not mp4 and not only_ts:
        if worker_state == "cancelled":
            save(db, entry, now, "review", "qnap_encode_cancelled")
        elif worker_state == "failed":
            save(db, entry, now, "failed", "qnap_encode_failed")
        elif now > entry["end_ms"] + ENCODE_GRACE or entry["state"] == "completed":
            save(db, entry, now, "review", "encoded_file_unverified")
        else:
            save(db, entry, now, "recorded", "ts_linked_waiting_for_encoding")
        return
    media = {"ts": (ts, "mpegts")} if needs_ts else {}
    if not only_ts:
        media["mp4"] = (mp4, "mp4")
    fingerprint = [[asset["path"], asset["size"], asset.get("inode"), asset.get("mtime_ns")]
                   for asset, _ in media.values()]
    if entry.get("media_fingerprint") == fingerprint or (
        all(entry.get("ts_integrity_verified", False) if kind == "ts" else probe_media(root, asset, durations, form)
            for kind, (asset, form) in media.items())
    ):
        details = entry.get("media_details") if entry.get("media_fingerprint") == fingerprint else {
            kind: (entry.get("media_details") or {}).get("ts") if kind == "ts" else media_details(root, asset)
            for kind, (asset, _) in media.items()
        }
        save(db, entry, now, "completed", "ts_size_duration_streams_verified" if only_ts else "ts_and_encoded_mp4_size_duration_streams_verified" if needs_ts else "encoded_mp4_size_duration_streams_verified",
             media_fingerprint=fingerprint, media_details=details, integrity_verified=True)
    else:
        save(db, entry, now, "review", "ts_integrity_not_verified" if only_ts else "encoded_integrity_not_verified", integrity_verified=False)

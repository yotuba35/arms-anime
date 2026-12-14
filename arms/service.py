"""Collect read-only inputs and publish a complete scan to ARMs's SQLite database."""
import fcntl
import json
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import httpx

from .config import OVERRIDES, VERSION, recording_root, setting
from .booking import blocked, entries as booking_entries
from .capacity import evaluate as evaluate_capacity, fetch as fetch_capacity
from .channels import inventory as channel_inventory
from .identity import CalendarMatcher, unresolved_reason
from .inventory import link_recordings, scan_nas
from .notices import observe_premieres
from .program_content import observe as observe_program_content
from .operation import Runtime, event, recording_plan, site, sync
from .preferences import load_catalog, observe_catalog
from .policy import WorkCatalog, load
from .planner import assess, enrich_inventory, occupied_slots
from .results import reconcile
from .recording_state import QUALITY_FAILURES, axes
from .trial import fingerprint, shortlist, slot_for
from .simulation import coverage, simulate
from .sources import Calendar, Epg, JST, SourceError, jst
from .storage import estimate, trend
from .store import channel_policies, connect, copy_database, latest_channels, publish, save_channel_policy

DEFAULT_EPG = "http://localhost:8888"
DEFAULT_MIRAKURUN = "http://localhost:40772"


def data_dir():
    return Path(setting("DATA", "data"))


@contextmanager
def scan_lock(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (path / ".scan.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SourceError("ARMs scan already running") from None
        yield


def scan(no_calendar=False, mode="dry-run"):
    path = data_dir()
    with scan_lock(path), connect(path / "arm.sqlite") as db:
        return scan_engine(path, db, mode, no_calendar=no_calendar)


def scan_engine(path, db, mode, no_calendar=False, selected=()):
    revision, policy = load(db)
    from .merge import effective_policy
    policy = effective_policy(policy)
    policy["catalog"] = load_catalog(db)
    overrides = OVERRIDES.set(policy["settings"])
    try:
        with httpx.Client(timeout=12, trust_env=False, headers={"User-Agent": f"ARMs/{VERSION} (https://github.com/yotuba35/arms-anime)"}) as client:
            runtime = Runtime(path, mode)
            runtime.selected = selected
            runtime.policy_revision = revision
            result = collect(db, client, no_calendar, runtime, policy)
        replica_root = setting("PUBLISH_REPLICA")
        if replica_root:
            from .replica import refresh

            replica = Path(replica_root).resolve()
            replica.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not refresh(path.resolve(), replica):
                event("replica_refresh_failed", run_id=result["run_id"])
        return result
    finally:
        OVERRIDES.reset(overrides)


def change_channel(channel_id, changes, reason):
    root = data_dir()
    db_path = root / "arm.sqlite"
    with scan_lock(root):
        if not db_path.exists() or channel_id not in {row["id"] for row in latest_channels(db_path)}:
            raise SourceError("channel ID not found in the latest Phase 1.1 scan")
        with connect(db_path, readonly=True) as db:
            policy = channel_policies(db).get(channel_id, {})
        now = datetime.now(JST)
        backup = root / "channel-backups" / f"arm-{now:%Y%m%dT%H%M%S%f}.sqlite"
        backup.parent.mkdir(mode=0o700, exist_ok=True)
        copy_database(db_path, backup)
        change_evidence = {"reason": reason, "updated_at": now.isoformat()}
        field_evidence = policy.get("field_evidence", {}) | {field: change_evidence for field in changes}
        policy.update(changes, field_evidence=field_evidence)
        with connect(db_path) as db:
            save_channel_policy(db, channel_id, policy)
        return {"channel_id": channel_id, "policy": policy, "backup": str(backup)}


def collect(db, client, no_calendar=False, runtime=None, policy=None):
    retries = 2 if runtime else 0
    epg = Epg(client, setting("EPG_URL", DEFAULT_EPG), retries)
    mirakurun = Epg(client, setting("MIRAKURUN_URL", DEFAULT_MIRAKURUN), retries)
    channels = {row["id"]: row for row in epg.read("channels")}
    schedules = epg.schedules()
    programs = {}
    for group in schedules:
        channel = group["channel"]
        channels.setdefault(channel["id"], channel)
        programs.update({row["id"]: row for row in group["programs"]})
    records = {row["id"]: row for row in epg.pages("recorded", "records")}
    recording = epg.pages("recording", "records")
    for row in recording:
        records[row["id"]] = row | {"isRecording": True}
    reserves = epg.pages("reserves", "reserves", type="all")
    warnings = []
    capacity = None
    if runtime:
        # Evaluated before the rest of the scan so that a later failure cannot hold back a full-disk alert.
        checked = int(time.time())
        capacity = fetch_capacity(epg, recording_root(), checked)
        if capacity["ok"]:
            with db:
                evaluate_capacity(db, capacity, (policy or {}).get("settings", {}), checked)
        else:
            warnings.append(f"EPGStation storages: {capacity['reason']}")
    try:
        tuners = [row["types"] for row in mirakurun.read("tuners")
                  if row.get("isAvailable") and not row.get("isFault")]
    except SourceError as exc:
        tuners = None
        warnings.append(f"Mirakurun tuners: {exc}")
    try:
        services = mirakurun.read("services")
    except SourceError as exc:
        services = []
        warnings.append(f"Mirakurun services: {exc}")
    channel_status = channel_inventory(channels, services, programs.values(), tuners, channel_policies(db))
    storage = runtime.storage() if runtime else {}
    assets, ignored, nas_warnings = [], [], []
    mounted_path = setting("NAS")
    if mounted_path and (not runtime or "free_bytes" in storage):
        assets, nas_warnings, ignored = scan_nas(Path(mounted_path))
    elif mounted_path and runtime:
        nas_warnings = [storage["reason"]]
    warnings.extend(nas_warnings)
    link_recordings(assets, records.values())
    calendar = Calendar(client, db)
    period = [min(row["startAt"] for row in programs.values()), max(row["endAt"] for row in programs.values())] if programs else []
    if not period:
        warnings.append("EPG returned no broadcasts")
    source_data = calendar.collect(*period) if period and not no_calendar else ([], [], {})
    matcher = CalendarMatcher(*source_data)
    if policy is not None:
        matcher = WorkCatalog(matcher, policy)
    inventory = list(records.values())
    enrich_inventory(inventory, assets, matcher, channels)
    now = datetime.now(JST)
    now_ms = int(now.timestamp() * 1000)
    epg_version = epg.read("version")["version"]
    attempts = []
    trial = None
    if runtime:
        attempts = reconcile(db, reserves, inventory, assets, runtime.nas, storage, now_ms, site(epg))
        quality_by_record = {row.get("recorded_id"): axes(row) for row in attempts if row.get("recorded_id")}
        for record in inventory:
            if record["id"] not in quality_by_record or record.get("isRecording"):
                continue
            quality, encoding = quality_by_record[record["id"]]
            record.update(recording_state=quality, encoding_state=encoding)
            if quality == "success":
                record["status"] = "recorded"
            elif quality in QUALITY_FAILURES:
                record["status"] = "failed"
            elif quality == "deleted":
                record["status"] = "unverified"
    decisions = assess(programs.values(), inventory, assets, reserves, matcher, channels, tuners, now_ms, channel_status)
    if runtime:
        with db:
            observe_catalog(db, decisions, source_data[2], now.isoformat())
            content_inventory = inventory
            if not db.execute("SELECT 1 FROM program_content LIMIT 1").fetchone():
                stored = {row["id"]: row for raw, in db.execute("SELECT metadata FROM recording_history")
                          if (row := json.loads(raw)).get("id") is not None}
                for row in inventory:
                    prior = stored.get(row["id"], {})
                    reused = {field: prior[field] for field in ("description", "extended")
                              if not row.get(field) and prior.get(field)}
                    stored[row["id"]] = row | reused
                content_inventory = list(stored.values())
            content_coverage = observe_program_content(db, decisions, programs, content_inventory, attempts,
                                                       (policy or {}).get("aliases", {}))
            observe_premieres(db, decisions, source_data, now)
    occupied = occupied_slots(inventory, reserves)
    simulation = (recording_plan(decisions, programs, occupied, tuners, channels, now_ms, attempts)
                  if runtime else simulate(decisions, programs, occupied, tuners, channels))
    if runtime:
        # Exclude ledger-protected episodes from the Trial proposal in every mode.
        selectable = [row for row in decisions if row["decision"] in {"candidate", "alternative"}
                      and not blocked(slot_for(row, programs[row["program_id"]]), attempts)]
        trial = shortlist(selectable, programs, occupied, tuners, channels, now_ms)
        trial["site"] = site(epg)
        trial["recording_root"] = recording_root()
    novel = [row for row in decisions if "episode_group" in row]
    scoped = [row for row in channel_status.values() if row["in_scope"]]
    for row in inventory:
        del row["_identity"]
    classifications = Counter(row["classification"] for row in decisions)
    decisions_count = Counter(row["decision"] for row in decisions)
    future = [row for row in decisions if row["decision"] in {"candidate", "alternative", "reserved", "recorded",
                                                             "collected", "recording", "encoding", "access_review",
                                                             "channel_excluded"}]
    identity_unknown = [row for row in future if row["classification"] == "unknown" or row["identity"]["confidence"] == "low"]
    for row in identity_unknown:
        row["unresolved_reason"] = unresolved_reason(row)
    works = count_works(decisions)
    future_works = count_works(future)
    calendar_matches = sum(bool(row["identity"]["tid"]) for row in decisions if row["classification"] == "anime")
    report = {
        "mode": (runtime.mode.replace("-", "_") if runtime else "dry_run"),
        "phase": "2" if runtime else "1.1", "generated_at": now.isoformat(), "epg_version": epg_version,
        "epg_period": [jst(value).isoformat() for value in period],
        "channels": dict(Counter(group["channel"]["channelType"] for group in schedules if group["programs"])),
        "epg_programs": len(programs), "classification_counts": dict(classifications),
        "channel_counts": {
            "total": len(channel_status), "in_scope": len(scoped),
            "reception": dict(Counter(row["reception"] for row in scoped)),
            "excluded": sum(row["excluded"] for row in scoped),
            "subscription": dict(Counter(row["subscription"] for row in scoped)),
        },
        "broadcast_access_counts": dict(Counter(row["access"]["type"] for row in decisions)),
        "candidate_access_counts": dict(Counter(row["access"]["evidence"][-1] for row in novel)),
        "identity_coverage": coverage(novel), "simulation": simulation,
        "access_review": decisions_count["access_review"], "channel_excluded": decisions_count["channel_excluded"],
        "works": works, "future_works": future_works, "calendar_anime_matches": calendar_matches,
        "candidates": decisions_count["candidate"], "alternatives": decisions_count["alternative"],
        "duplicate_avoidance": sum(decisions_count[name] for name in ("alternative", "reserved", "recorded", "collected", "recording", "encoding")),
        "identity_duplicates_all_access": len(novel) - len({row["episode_group"] for row in novel}),
        "unresolved": len(identity_unknown),
        "unresolved_reasons": dict(Counter(row["unresolved_reason"] for row in identity_unknown)),
        "calendar_anime_match_rate": calendar_matches / classifications["anime"] if classifications["anime"] else None,
        "calendar_miss_reasons": dict(Counter(row["evidence"][0] for row in decisions
                                              if row["classification"] == "anime" and not row["identity"]["tid"])),
        "subscription_unverified_candidates": sum(row["access"]["evidence"][-1] == "subscription_unconfirmed"
                                                  for row in novel),
        "existing_reservations": len(reserves), "reported_reservation_conflicts": sum(bool(row.get("isConflict")) for row in reserves),
        "candidate_conflicts_with_existing": sum(bool(row.get("conflict_with_existing")) for row in future) if tuners is not None else None,
        "candidate_conflicts_if_all_selected": sum(bool(row.get("conflict_if_all_selected")) for row in future) if tuners is not None else None,
        "tuners": tuners, "recording_history": len(records), "record_statuses": dict(Counter(row["status"] for row in inventory)),
        "nas_files": len(assets),
        "nas_distinct_file_objects": len({row["inode"] or row["path"] for row in assets}),
        "nas_unclassified": sum(row["classification"] == "unclassified" for row in assets),
        "nas_archives": sum(row["archive"] for row in assets),
        "nas_media_kinds": dict(Counter(row["media_kind"] for row in assets)),
        "nas_ignored_dirs": ignored,
        "decision_counts": dict(decisions_count),
        "calendar": {"disabled": no_calendar, **calendar.sources}, "warnings": warnings,
    }
    if runtime:
        report["program_content_coverage"] = content_coverage
        report["recording_storage"] = capacity
        report["upcoming_reservations"] = [
            {"reserve_id": row["id"], "name": row.get("name"),
             "channel": channels.get(row["channelId"], {}).get("name"), "start": row["startAt"]}
            for row in reserves if row["startAt"] >= now_ms and row in occupied
        ]
        ts_pending = sum(estimate(row["start_ms"], row["end_ms"])["workspace_and_output_bytes"]
                         for row in attempts if axes(row)[1] in {"queued", "running"}
                         and row.get("start_ms") and row.get("end_ms"))
        future_bytes = sum(estimate(max(now_ms, row["startAt"]), row["endAt"])["required_bytes"]
                           for row in occupied if row["endAt"] > now_ms)
        report["storage_projection"] = {"additional_bytes": ts_pending + future_bytes}
        report.update(trend(db, runtime, storage, now_ms, ts_pending + future_bytes))
        report.update(version=VERSION, policy_revision=getattr(runtime, "policy_revision", 0), storage=storage, encode_profile=trial.get("profile"), trial_plan=trial, trial_fingerprint=fingerprint(trial),
                      booking=sync(db, epg, mirakurun, runtime, decisions, programs, channels, epg_version, simulation))
        report["owned_states"] = dict(Counter(row["state"] for row in booking_entries(db)))
    return {"run_id": publish(db, report, decisions, inventory, assets, channel_status.values()), **report}


def count_works(rows):
    # A title-only observation can share the display count with a unique catalog work.
    # This reconciliation never changes an episode-level decision.
    titles = {}
    anime = [row for row in rows if row["classification"] == "anime"]
    for row in anime:
        identity = row["identity"]
        if identity["tid"]:
            titles.setdefault(identity["normalized_title"], set()).add(row["work_id"])
    return len({next(iter(titles[row["identity"]["normalized_title"]]))
                if not row["identity"]["tid"] and len(titles.get(row["identity"]["normalized_title"], ())) == 1
                else row["work_id"] for row in anime})

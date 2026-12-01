"""Read models for the local UI. No booking or configuration writes."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from time import time
from urllib.parse import urlsplit, urlunsplit

import httpx

from .config import VERSION, encode_profile, setting
from .recording_state import axes
from .booking import entries, events
from .identity import key
from .operation import get_approval
from .service import DEFAULT_EPG, DEFAULT_MIRAKURUN
from .sources import JST, jst
from .store import connect, read_channel_assessments

VIEWS = {"dashboard", "library", "recordings", "review", "system", "trial"}
RECORDED = {"completed", "collected", "recorded", "encoding"}
PLANNED = {"reserved", "recording"}
FAILED = {"failed", "waiting_rerun", "review", "uncertain", "cancel_uncertain"}


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def table_exists(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def url_base(value):
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path.rstrip("/"), "", ""))


def epg_link(base, program_id=None, recorded_id=None):
    if not base:
        return None
    if type(recorded_id) is int and recorded_id > 0:
        return f"{base}/#/recorded/detail/{recorded_id}"
    if type(program_id) is int and program_id > 0:
        return f"{base}/api/schedules/detail/{program_id}?isHalfWidth=false"
    return None


def probe(url, endpoint):
    try:
        response = httpx.get(f"{url.rstrip('/')}/api/{endpoint}", timeout=2, follow_redirects=False)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        return None


@lru_cache(maxsize=8)
def connections(epg_url, mir_url, cache_window):
    with ThreadPoolExecutor(max_workers=2) as pool:
        epg = pool.submit(probe, epg_url, "version")
        mir = pool.submit(probe, mir_url, "tuners")
        version, tuners = epg.result(), mir.result()
    return {
        "epg": {"ok": isinstance(version, dict), "version": version.get("version") if isinstance(version, dict) else None},
        "mirakurun": {"ok": isinstance(tuners, list)},
        "tuners": [{field: row.get(field) for field in ("name", "types", "isFree", "isUsing", "isAvailable", "isFault")}
                   for row in tuners] if isinstance(tuners, list) else [],
    }


def report_context(root, view):
    root = root.resolve()
    with connect(root / "arm.sqlite", readonly=True) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT id, report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        run, payload = row
        report = json.loads(payload)
        attempts = entries(db) if table_exists(db, "arm_attempts") else []
        approval = get_approval(db) if table_exists(db, "arm_control") else None
        transitions = events(db) if view in {"trial", "system"} and table_exists(db, "arm_events") else []
        channels = read_channel_assessments(db, run) if view in {"review", "system", "recordings", "dashboard"} and table_exists(db, "channel_assessments") else []
        broadcasts = []
        if view in {"library", "recordings", "review", "dashboard"}:
            selection = ("AND json_extract(assessment, '$.decision')='reserved' " if view == "dashboard" else "")
            broadcasts = [json.loads(item) for item, in db.execute(
                "SELECT assessment FROM broadcasts WHERE run_id=? AND "
                "json_extract(assessment, '$.classification') IN ('anime','unknown') "
                + selection + "ORDER BY json_extract(assessment, '$.start_at'), program_id", (run,)
            )]
        recordings = []
        if view in {"library", "recordings", "dashboard"} and table_exists(db, "recording_history"):
            recordings = [dict(json.loads(meta), present=seen == run) for seen, meta in db.execute(
                "SELECT last_run, metadata FROM recording_history ORDER BY last_run DESC, recorded_id DESC"
            )]
        if view in {"library", "dashboard"} and table_exists(db, "file_inventory"):
            archives = (json.loads(meta) for meta, in db.execute(
                "SELECT metadata FROM file_inventory WHERE last_run=? "
                "AND json_extract(metadata, '$.archive_metadata_valid')=1", (run,)
            ))
            recordings.extend(row | {"status": "collected", "present": True} for row in archives)
    progress = read_json(root / "phase2-trial-progress.json") or {}
    proof = read_json(root / "phase2-trial-rebroadcast-proof.json") or {}
    final = (root / "PHASE-2-TRIAL.md").is_file()
    last_sync = datetime.fromisoformat(report["generated_at"])
    replica = read_json(root / "replica.json")
    replica_status = read_json(root.parent / "replica-status.json") if replica else None
    interval = int(setting("SCAN_INTERVAL", "900"))
    now = datetime.now(JST)
    replica_updated = datetime.fromisoformat(replica["updated_at"]) if replica else None
    replica_age = (now - replica_updated).total_seconds() if replica_updated else 0
    replica_stale = bool(replica and (replica_age > max(150, interval * 2) or not replica_status or not replica_status.get("ok")))
    last_monitor = jst(progress["time_ms"]) if progress.get("time_ms") else None
    stopped = (root / "STOP_BOOKING").exists()
    alive = bool(last_monitor and (now - last_monitor).total_seconds() <= 180)
    service = "finished" if final else "monitoring" if alive else "stale" if last_monitor else "snapshot"
    epg_url = setting("EPG_URL", DEFAULT_EPG)
    mir_url = setting("MIRAKURUN_URL", DEFAULT_MIRAKURUN)
    demo = setting("DEMO") == "1"
    base = "" if demo else url_base(epg_url)
    if not demo and view in {"dashboard", "recordings", "system"}:
        connection = connections(epg_url, mir_url, int(time() // 45))
    else:
        connection = {}
    storage = progress.get("storage") or report.get("storage") or {}
    return build_view(view, report, attempts, approval, transitions, broadcasts, recordings, channels, base, now, {
        "run_id": run, "mode": "trial" if alive and approval else report.get("mode"),
        "service": service, "stopped": stopped, "final_available": final,
        "last_sync": last_sync.isoformat(), "last_observation": last_monitor.isoformat() if last_monitor else None,
        "next_sync": (last_sync + timedelta(seconds=interval)).isoformat() if alive and not final else None,
        "interval": interval, "storage": storage, "connection": connection,
        "data_updated_at": replica_updated.isoformat() if replica_updated else last_sync.isoformat(),
        "data_stale": replica_stale,
        "progress": progress, "proof": proof,
    })


def from_attempt(row, base):
    hidden = {"site", "directory", "token", "media_fingerprint"}
    data = {field: value for field, value in row.items() if field not in hidden}
    for field in ("start", "end"):
        if row.get(f"{field}_ms"):
            data[f"{field}_at"] = jst(row[f"{field}_ms"]).isoformat()
    recording, encoding = axes(row)
    return data | {"recording_state": recording, "encoding_state": encoding,
                   "link": epg_link(base, row.get("program_id"), row.get("recorded_id"))}


def from_recording(row, base, station_names):
    return {
        "program_id": row.get("programId"), "recorded_id": row.get("id"), "name": row.get("name"),
        "channel": station_names.get(row.get("channelId")), "identity": row.get("identity", {}),
        "state": row.get("status", "unknown") if row["present"] else "review",
        "start_at": jst(row["startAt"]).isoformat() if row.get("startAt") else None,
        "end_at": jst(row["endAt"]).isoformat() if row.get("endAt") else None,
        "epg_drop_counts": row.get("dropLogFile") or row.get("dropLog"),
        "files": row.get("videoFiles", []), "evidence": row.get("evidence", []),
        "link": epg_link(base, row.get("programId"), row.get("id")),
    }


def event_view(row):
    return {field: row[field] for field in ("time_ms", "state", "reason")}


def build_view(view, report, attempts, approval, transitions, broadcasts, recordings, channels, base, now, meta):
    station_names = {r["id"]: r["name"] for r in channels}
    if view == "dashboard":
        future = [from_attempt(r, base) for r in attempts if r["state"] == "reserved" and r["start_ms"] >= now.timestamp() * 1000]
        known = {row["program_id"] for row in future}
        future.extend(row | {"state": "reserved"} for row in broadcasts if not row.get("fallback")
                      and row["program_id"] not in known and datetime.fromisoformat(row["start_at"]) >= now)
        future.sort(key=lambda row: row["start_at"])
        active = [from_attempt(row, base) for row in attempts if row["state"] in {"recording", "encoding"}]
        owned_record_ids = {r.get("recorded_id") for r in attempts}
        active.extend(from_recording(r, base, station_names) for r in recordings if r["present"] and r.get("status") in {"recording", "encoding"}
                      and r.get("id") not in owned_record_ids)
        owned = [row for row in attempts if axes(row)[0] == "success"]
        held = library([], owned, recordings, now.year)
        completed_keys = {(r.get("identity", {}).get("tid") or r.get("identity", {}).get("normalized_title"),
                           r.get("identity", {}).get("season"), r.get("identity", {}).get("episode"))
                          for r in owned}
        return meta | {"upcoming": future[:5], "active": active,
                       "counts": {"completed": len(completed_keys),
                                  "works": sum(r["collected"] > 0 for r in held),
                                  "detected_works": report.get("works"), "duplicates": report.get("duplicate_avoidance"),
                                  "failures": sum(row["state"] in {"failed", "waiting_rerun"} for row in attempts),
                                  "unidentified": report.get("unresolved")}}
    selected = {r["program_id"]: r for r in broadcasts}
    if view == "library":
        return {"works": library(broadcasts, attempts, recordings, now.year)}
    if view == "recordings":
        scheduled = [from_attempt(r, base) for r in attempts if r["state"] in PLANNED and (r["end_ms"] >= now.timestamp() * 1000)]
        known = {r["program_id"] for r in scheduled}
        scheduled.extend(r | {"state": r["decision"], "link": epg_link(base, r["program_id"])}
                         for r in broadcasts if r.get("decision") == "reserved" and not r.get("fallback") and r["program_id"] not in known)
        history = [from_attempt(r, base) for r in attempts if r["state"] != "reserved"]
        used = {r.get("recorded_id") for r in attempts}
        history.extend(from_recording(r, base, station_names) for r in recordings if r.get("id") not in used)
        alternatives = [r | {"link": epg_link(base, r["program_id"])} for r in broadcasts
                        if r["decision"] == "alternative" or r.get("fallback")]
        return {"scheduled": sorted(scheduled, key=lambda r: r["start_at"]), "history": history, "alternatives": alternatives,
                "tuners": meta["connection"].get("tuners", [])}
    if view == "review":
        filtered = [r | {"link": epg_link(base, r["program_id"]),
                         "related": (selected.get(r.get("primary_id")) or {}).get("name")
                                    or (f"録画ID {r['recorded_id']}" if r.get("recorded_id") else None)
                                    or (f"予約ID {r['reserve_id']}" if r.get("reserve_id") else None)
                                    or r.get("file_path")}
                    for r in broadcasts if r["decision"] in {"recorded", "collected", "alternative", "reserved", "encoding", "recording"}
                    and (r.get("fallback") or r["decision"] != "reserved")]
        uncertain = [r | {"link": epg_link(base, r["program_id"])} for r in broadcasts
                     if r.get("unresolved_reason") or (r.get("identity", {}).get("confidence") == "low" and r["decision"] != "started_or_past")]
        return {"duplicates": filtered, "unidentified": uncertain,
                "failed": [from_attempt(r, base) for r in attempts if r["state"] in FAILED],
                "channels": [r for r in channels if r.get("reception") == "unknown"]}
    if view == "system":
        return meta | {"channels": channels, "warnings": report.get("warnings", []), "calendar": report.get("calendar", {}),
                       "settings": {"ui": VERSION, "worker": report.get("version"), "encode": report.get("encode_profile", encode_profile()),
                                    "retain_ts": setting("RETAIN_TS", True), "trial_limit": 5, "auto": report.get("mode") == "auto", "min_free": meta["storage"].get("minimum_free_bytes")},
                       "events": [event_view(r) for r in transitions[-30:][::-1]]}
    trial = []
    for item in (approval or {}).get("plan", {}).get("episodes", []):
        primary = item["primary"]
        ids = {r["program_id"] for r in [primary, *item["alternatives"]]}
        bookmark = next((row for row in meta["progress"].get("episodes", []) if row["primary_id"] == primary["program_id"]), {})
        rows = [r for r in attempts if r["program_id"] in ids]
        actual = from_attempt(rows[-1], base) if rows else None
        trial.append({"primary": primary | {"link": epg_link(base, primary["program_id"])}, "attempt": actual,
                      "alternatives": [r | {"link": epg_link(base, r["program_id"])} for r in item["alternatives"]],
                      "observation": bookmark, "proof": [meta["proof"][str(pid)] for pid in ids if str(pid) in meta["proof"]],
                      "events": [event_view(r) for r in transitions if r["token"] in {a["token"] for a in rows}]})
    return {"episodes": trial, "approval_run": (approval or {}).get("run_id"),
            "last_observation": meta["last_observation"], "final_available": meta["final_available"]}


def library(broadcasts, attempts, recordings, year):
    works = {}
    order = {"missing": 0, "reserved": 1, "recording": 2, "recorded": 3, "encoding": 4, "collected": 5, "completed": 6}
    for row in [*broadcasts, *attempts, *[r for r in recordings if r["present"]]]:
        identity = row.get("identity") or {}
        title = identity.get("title")
        if not title or row.get("classification") == "unknown":
            continue
        work_id = row.get("work_id") or identity.get("master_id") or (f"syoboi:{identity['tid']}" if identity.get("tid") else f"epg:{identity.get('normalized_title') or key(title)}")
        work = works.setdefault(work_id, {"title": title, "year": identity.get("year") or None, "seasons": {}})
        season = str(identity.get("season") or "unknown")
        episodes = work["seasons"].setdefault(season, {})
        state = ("collected" if row.get("recording_state") == "success" else None) or row.get("state") or row.get("decision") or row.get("status")
        state = state if state in RECORDED | PLANNED else "missing"
        if row.get("fallback"):
            state = "missing"
        for number in identity.get("episodes") or ([identity["episode"]] if identity.get("episode") else []):
            signature = (identity.get("variant") or "standard", str(number))
            value = {"number": str(number), "variant": signature[0], "subtitle": identity.get("subtitle"), "state": state}
            if signature not in episodes or order[state] > order[episodes[signature]["state"]]:
                episodes[signature] = value
    for work in works.values():
        all_eps = [episode for season in work["seasons"].values() for episode in season.values()]
        work["observed"] = len(all_eps)
        work["collected"] = sum(episode["state"] in RECORDED for episode in all_eps)
        work["scheduled"] = sum(episode["state"] in PLANNED for episode in all_eps)
        work["missing"] = work["observed"] - work["collected"] - work["scheduled"]
        work["total"] = None
        first = work["year"]
        work["era"] = "new" if str(first) == str(year) else "old" if first and str(first).isdigit() and int(first) < year else "unknown"
        work["seasons"] = [{"season": k, "episodes": sorted(v.values(), key=lambda r: float(r["number"]) if r["number"].replace(".", "", 1).isdigit() else float("inf"))}
                           for k, v in sorted(work["seasons"].items())]
    return sorted(works.values(), key=lambda r: (-r["scheduled"], -r["collected"], key(r["title"])))

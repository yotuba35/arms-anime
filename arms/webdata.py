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
from .policy import load
from .preferences import load_catalog
from .merge import project_rows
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


def failure_reason(error):
    """Short, display-only cause for a failed read-only probe."""
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if isinstance(error, httpx.HTTPStatusError):
        return f"http_{error.response.status_code}"
    if isinstance(error, httpx.TransportError):
        return "unreachable"
    return "invalid_response"


def failure_of(value):
    return value.get("__failure__", "invalid_response") if isinstance(value, dict) else "invalid_response"


def probe(url, endpoint):
    try:
        response = httpx.get(f"{url.rstrip('/')}/api/{endpoint}", timeout=2, follow_redirects=False)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as error:
        return {"__failure__": failure_reason(error)}


@lru_cache(maxsize=8)
def connections(epg_url, mir_url, cache_window):
    with ThreadPoolExecutor(max_workers=2) as pool:
        epg = pool.submit(probe, epg_url, "version")
        mir = pool.submit(probe, mir_url, "tuners")
        version, tuners = epg.result(), mir.result()
    epg_ok = isinstance(version, dict) and "__failure__" not in version
    return {
        "epg": {"ok": epg_ok, "version": version.get("version") if epg_ok else None,
                "reason": None if epg_ok else failure_of(version)},
        "mirakurun": {"ok": isinstance(tuners, list),
                      "reason": None if isinstance(tuners, list) else failure_of(tuners)},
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
        if view in {"library", "recordings", "review", "dashboard"} and table_exists(db, "recording_history"):
            recordings = [dict(json.loads(meta), present=seen == run) for seen, meta in db.execute(
                "SELECT last_run, metadata FROM recording_history ORDER BY last_run DESC, recorded_id DESC"
            )]
        if view in {"library", "dashboard"} and table_exists(db, "file_inventory"):
            archives = (json.loads(meta) for meta, in db.execute(
                "SELECT metadata FROM file_inventory WHERE last_run=? "
                "AND json_extract(metadata, '$.archive_metadata_valid')=1", (run,)
            ))
            recordings.extend(row | {"status": "collected", "present": True} for row in archives)
        if table_exists(db, "admin_config"):
            _, policy = load(db)
            catalog = load_catalog(db)
            broadcasts = project_rows(broadcasts, policy, catalog)
            attempts = project_rows(attempts, policy, catalog)
            recordings = project_rows(recordings, policy, catalog)
            for episode in (approval or {}).get("plan", {}).get("episodes", []):
                episode["primary"] = project_rows([episode["primary"]], policy, catalog)[0]
                episode["alternatives"] = project_rows(episode["alternatives"], policy, catalog)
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
        "source": "archive" if row.get("archive_metadata_valid") else "epgstation",
        "link": epg_link(base, row.get("programId"), row.get("id")),
    }


def event_view(row):
    return {field: row[field] for field in ("time_ms", "state", "reason")}


def attempt_start(row):
    """ISO start time of a ledger row that may only carry start_ms."""
    if row.get("start_at"):
        return row["start_at"]
    return jst(row["start_ms"]).isoformat() if row.get("start_ms") else None


def slot_of(row, tabs=None):
    """The few fields needed to show 'when / which station / which reservation' for a slot."""
    program = row.get("program_id")
    return {"program_id": program, "name": row.get("name"), "channel": row.get("channel"),
            "start_at": attempt_start(row), "reserve_id": row.get("reserve_id"),
            "recorded_id": row.get("recorded_id"), "tab": (tabs or {}).get(program)}


def recording_lists(attempts, broadcasts, recordings, base, now, station_names):
    """Rows behind the three recording tabs (scheduled / history / alternatives)."""
    scheduled = [from_attempt(r, base) for r in attempts if r["state"] in PLANNED and (r["end_ms"] >= now.timestamp() * 1000)]
    known = {r["program_id"] for r in scheduled}
    scheduled.extend(r | {"state": r["decision"], "link": epg_link(base, r["program_id"])}
                     for r in broadcasts if r.get("decision") == "reserved" and not r.get("fallback") and r["program_id"] not in known)
    history = [from_attempt(r, base) for r in attempts if r["state"] != "reserved"]
    used = {r.get("recorded_id") for r in attempts}
    history.extend(from_recording(r, base, station_names) for r in recordings if r.get("id") not in used)
    alternatives = [r | {"link": epg_link(base, r["program_id"])} for r in broadcasts
                    if r["decision"] == "alternative" or r.get("fallback")]
    # Upcoming airings that are not reserved (yet): reachable from the library's "next airing".
    candidates = [r | {"link": epg_link(base, r["program_id"])} for r in broadcasts
                  if r["decision"] == "candidate" and not r.get("fallback")]
    return sorted(scheduled, key=lambda r: r["start_at"]), history, alternatives, candidates


def slot_tabs(scheduled, history, alternatives, candidates=()):
    """Which recording tab holds each program, so other screens can link to the exact row."""
    tabs = {}
    for name, rows in (("candidates", candidates), ("history", history), ("alternatives", alternatives), ("scheduled", scheduled)):
        for row in rows:
            if row.get("program_id") is not None:
                tabs[row["program_id"]] = name
    return tabs


def pair_state(primary_done, alternative_held):
    return "not_needed" if primary_done else "secured" if alternative_held else "waiting"


def alternative_pairs(alternatives, broadcasts, attempts, tabs):
    """Attach 'primary -> alternative' display data to each alternative slot."""
    by_program = {r["program_id"]: r for r in broadcasts}
    latest = {}
    for attempt in attempts:
        latest[attempt.get("program_id")] = attempt
    reserved_primary = {r["reserve_id"]: r for r in broadcasts
                        if r.get("reserve_id") and r.get("decision") == "reserved" and not r.get("fallback")}
    result = []
    for row in alternatives:
        primary = by_program.get(row.get("primary_id")) or reserved_primary.get(row.get("reserve_id"))
        if primary is None and row.get("reserve_id"):
            primary = next((a for a in attempts if a.get("reserve_id") == row["reserve_id"]), None)
        pair = None
        if primary is not None:
            attempt = latest.get(primary.get("program_id"))
            status = (attempt or {}).get("state") or primary.get("decision")
            done = status in RECORDED or (attempt is not None and axes(attempt)[0] == "success")
            own = latest.get(row["program_id"])
            held = bool(own and own.get("state") in PLANNED | RECORDED)
            pair = {"state": pair_state(done, held), "primary": slot_of(primary, tabs)
                    | {"status": status, "reserve_id": primary.get("reserve_id") or (attempt or {}).get("reserve_id")},
                    "alternative_reserved": held}
        result.append(row | {"pair": pair, "slot": slot_of(row, tabs)})
    return result


def related_slot(row, selected, attempts, recordings, tabs, station_names):
    """Where a duplicate-avoided slot points to: when, which station and which reservation."""
    primary = selected.get(row.get("primary_id"))
    if primary:
        attempt = next((a for a in attempts if a.get("program_id") == primary["program_id"]), None) or {}
        return slot_of(primary | {field: primary.get(field) or attempt.get(field) for field in ("reserve_id", "recorded_id")}, tabs)
    if row.get("reserve_id"):
        attempt = next((a for a in attempts if a.get("reserve_id") == row["reserve_id"]), None)
        if attempt:
            return slot_of(attempt, tabs)
        owner = next((b for b in selected.values() if b.get("reserve_id") == row["reserve_id"] and not b.get("fallback")), None)
        if owner:
            return slot_of(owner, tabs)
    if row.get("recorded_id"):
        attempt = next((a for a in attempts if a.get("recorded_id") == row["recorded_id"]), None)
        if attempt:
            return slot_of(attempt, tabs)
        record = next((r for r in recordings if r.get("id") == row["recorded_id"]), None)
        if record:
            return slot_of({"program_id": record.get("programId"), "name": record.get("name"),
                            "channel": station_names.get(record.get("channelId")), "recorded_id": record.get("id"),
                            "start_at": jst(record["startAt"]).isoformat() if record.get("startAt") else None}, tabs)
    return None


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
        completed_keys = {(r.get("work_id") or r.get("identity", {}).get("master_id") or r.get("identity", {}).get("tid") or r.get("identity", {}).get("normalized_title"),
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
        lists = recording_lists(attempts, broadcasts, recordings, base, now, {})
        return {"works": library(broadcasts, attempts, recordings, now.year, now, slot_tabs(*lists))}
    if view == "recordings":
        scheduled, history, alternatives, candidates = recording_lists(attempts, broadcasts, recordings, base, now, station_names)
        tabs = slot_tabs(scheduled, history, alternatives, candidates)
        return {"scheduled": scheduled, "history": history, "candidates": candidates,
                "alternatives": alternative_pairs(alternatives, broadcasts, attempts, tabs),
                "tuners": meta["connection"].get("tuners", []),
                "connection": {name: meta["connection"].get(name) for name in ("epg", "mirakurun")}}
    if view == "review":
        lists = recording_lists(attempts, broadcasts, recordings, base, now, station_names)
        tabs = slot_tabs(*lists)
        def duplicate(row):
            target = related_slot(row, selected, attempts, recordings, tabs, station_names)
            return row | {"link": epg_link(base, row["program_id"]), "related_slot": target,
                          "related_file": None if target else (Path(row["file_path"]).name if row.get("file_path") else None),
                          "related": (selected.get(row.get("primary_id")) or {}).get("name")
                                     or (f"録画ID {row['recorded_id']}" if row.get("recorded_id") else None)
                                     or (f"予約ID {row['reserve_id']}" if row.get("reserve_id") else None)
                                     or row.get("file_path")}

        filtered = [duplicate(r) for r in broadcasts
                    if r["decision"] in {"recorded", "collected", "alternative", "reserved", "encoding", "recording"}
                    and (r.get("fallback") or r["decision"] != "reserved")]
        uncertain = [r | {"link": epg_link(base, r["program_id"])} for r in broadcasts
                     if r.get("unresolved_reason") or (r.get("identity", {}).get("confidence") == "low" and r["decision"] != "started_or_past")]
        return {"duplicates": filtered, "unidentified": uncertain,
                "failed": [from_attempt(r, base) for r in attempts if r["state"] in FAILED and axes(r)[0] != "deleted"],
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


def library(broadcasts, attempts, recordings, year, now=None, tabs=None):
    works = {}
    facts = {}
    proofs = {}
    order = {"missing": 0, "reserved": 1, "recording": 2, "recorded": 3, "encoding": 4, "collected": 5, "completed": 6}
    for row in [*broadcasts, *attempts, *[r for r in recordings if r["present"]]]:
        identity = row.get("identity") or {}
        title = identity.get("title")
        if not title or row.get("classification") == "unknown":
            continue
        work_id = row.get("work_id") or identity.get("master_id") or (f"syoboi:{identity['tid']}" if identity.get("tid") else f"epg:{identity.get('normalized_title') or key(title)}")
        work = works.setdefault(work_id, {"id": work_id, "title": title, "year": identity.get("year") or None, "seasons": {}})
        season = str(identity.get("season") or "unknown")
        episodes = work["seasons"].setdefault(season, {})
        state = ("collected" if row.get("recording_state") == "success" else None) or row.get("state") or row.get("decision") or row.get("status")
        raw_state = state
        state = state if state in RECORDED | PLANNED else "missing"
        finished = raw_state in FINISHED
        if row.get("fallback"):
            state = "missing"
        for number in identity.get("episodes") or ([identity["episode"]] if identity.get("episode") else []):
            signature = (identity.get("variant") or "standard", str(number))
            value = {"number": str(number), "variant": signature[0], "subtitle": identity.get("subtitle"), "state": state}
            if signature not in episodes or order[state] > order[episodes[signature]["state"]]:
                episodes[signature] = value
            if finished:
                proofs.setdefault((work_id, season, signature), []).append(proof_of(row))
            if now is not None:
                note_slot(facts.setdefault((work_id, season, signature), {"slots": {}, "failed": False, "rerun": False, "past": False}),
                          row, raw_state, now)
    for work_id, work in works.items():
        for season, episodes in work["seasons"].items():
            for signature, episode in episodes.items():
                if episode["state"] in FINISHED:
                    episode["proof"] = best_proof(proofs.get((work_id, season, signature), []))
                if now is not None:
                    classify_episode(episode, facts.get((work_id, season, signature)), now, tabs or {})
        all_eps = [episode for season in work["seasons"].values() for episode in season.values()]
        work["observed"] = len(all_eps)
        work["collected"] = sum(episode["state"] in RECORDED for episode in all_eps)
        work["scheduled"] = sum(episode["state"] in PLANNED for episode in all_eps)
        work["missing"] = work["observed"] - work["collected"] - work["scheduled"]
        work["collected_unverified"] = sum(episode["state"] in FINISHED and not proof_verified(episode.get("proof") or {})
                                           for episode in all_eps)
        work["missing_kinds"] = {kind: sum(episode.get("kind") == kind for episode in all_eps) for kind in MISSING_KINDS}
        work["total"] = None
        first = work["year"]
        work["era"] = "new" if str(first) == str(year) else "old" if first and str(first).isdigit() and int(first) < year else "unknown"
        work["seasons"] = [{"season": k, "episodes": sorted(v.values(), key=lambda r: float(r["number"]) if r["number"].replace(".", "", 1).isdigit() else float("inf"))}
                           for k, v in sorted(work["seasons"].items())]
    return sorted(works.values(), key=lambda r: (-r["scheduled"], -r["collected"], key(r["title"])))


FINISHED = {"completed", "collected"}


def proof_of(row):
    """What the UI needs to say why a recording is called complete (see completionBasis in vocab.js)."""
    return {"integrity_verified": row.get("integrity_verified"), "ts_integrity_verified": row.get("ts_integrity_verified"),
            "evidence": row.get("evidence") or [], "source": "archive" if row.get("archive_metadata_valid") else row.get("source")}


def proof_verified(proof):
    return (proof.get("integrity_verified") is True or proof.get("ts_integrity_verified") is True
            or "ts_and_encoded_mp4_size_duration_streams_verified" in (proof.get("evidence") or []))


def best_proof(candidates):
    """The strongest evidence among the rows behind one episode: verified files, then NAS records, then EPGStation only."""
    def rank(proof):
        evidence = proof.get("evidence") or []
        archive = proof.get("source") == "archive" or "permanent_archive_metadata_and_size" in evidence or "nas_media_observed" in evidence
        return 2 if proof_verified(proof) else 1 if archive else 0
    return max(candidates, key=rank, default={})


MISSING_KINDS = ("before_air", "missed", "rerun_wait", "alt_reserved")


def note_slot(fact, row, raw_state, now):
    """Collect, per episode, the airings and failures needed to explain why it is not recorded."""
    if raw_state == "waiting_rerun":
        fact["rerun"] = True
    if raw_state == "failed":
        fact["failed"] = True
    start = attempt_start(row)
    if row.get("program_id") is None or not start or raw_state in RECORDED:
        return
    if raw_state in {"failed", "waiting_rerun", "review", "uncertain", "cancel_uncertain", "rejected", "cancelled"}:
        return
    if datetime.fromisoformat(start) < now:
        # An airing that already started only counts as missed if nothing was reserved for it.
        fact["past"] = fact["past"] or raw_state not in PLANNED
        return
    fact["slots"].setdefault(row["program_id"], {
        "program_id": row["program_id"], "start_at": start, "channel": row.get("channel"),
        "decision": "alternative" if row.get("fallback") else raw_state, "reserve_id": row.get("reserve_id")})


def classify_episode(episode, fact, now, tabs):
    """Split 'not recorded yet' into before-air / missed / waiting for a rerun / alternative reserved."""
    if episode["state"] in RECORDED or fact is None:
        return
    future = sorted(fact["slots"].values(), key=lambda slot: slot["start_at"])
    reserved = [slot for slot in future if slot["decision"] in PLANNED]
    actionable = [slot for slot in future if slot["decision"] in PLANNED | {"candidate", "alternative"}]
    if episode["state"] in PLANNED:
        kind = "alt_reserved" if fact["failed"] or fact["past"] or fact["rerun"] else None
    elif fact["rerun"]:
        kind = "rerun_wait"
    elif fact["failed"] or fact["past"]:
        kind = "missed"
    else:
        kind = "before_air" if future else "missed"
    if kind is None:
        return
    nxt = (reserved or actionable or future or [None])[0]
    others = [slot for slot in future if nxt and slot["program_id"] != nxt["program_id"]]
    episode["kind"] = kind
    episode["next_slot"] = nxt and nxt | {"tab": tabs.get(nxt["program_id"])}
    episode["alt_slot"] = others[0] | {"tab": tabs.get(others[0]["program_id"])} if others else None

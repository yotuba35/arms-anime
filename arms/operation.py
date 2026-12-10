"""Explicit runtime modes, fresh preflight checks, and emergency controls."""
import hashlib
import json
import sys
import time
from pathlib import Path

from .config import encode_profile, recording_root, setting
from .booking import BookingAPI, TRIAL_LIMIT, WriteError, blocked, entries, owns, related, save, submit
from .identity import key
from .planner import conflict, occupied_slots, overlap
from .recording_state import QUALITY_FAILURES, axes
from .safety import limits, observe, quota
from .simulation import simulate
from .sources import SourceError
from .storage import GIB, check, estimate, has_capacity
from .trial import MIN_LEAD, fingerprint, padded, slot_for, trial_allowed

MODES = ("dry-run", "trial", "auto")
CANCEL_LEAD = 30 * 60 * 1000


def utc_ms():
    return time.time_ns() // 1_000_000


def event(kind, **fields):
    print(json.dumps({"event": kind, "time_ms": utc_ms(), **fields}, ensure_ascii=False), file=sys.stderr, flush=True)


class Runtime:
    def __init__(self, root, mode="dry-run"):
        self.root = Path(root)
        self.mode = mode
        nas = setting("NAS")
        self.nas = Path(nas) if nas else None
        try:
            self.minimum = int(setting("MIN_FREE_GIB", "20")) * GIB
        except ValueError:
            raise SourceError("ARM_MIN_FREE_GIB must be an integer") from None
        if self.minimum < GIB:
            raise SourceError("ARM_MIN_FREE_GIB must be at least 1")
        self.export = setting("NAS_EXPORT")

    @property
    def stopped(self):
        return (self.root / "STOP_BOOKING").exists()

    def storage(self):
        if self.nas is None:
            return {"ok": False, "reason": "storage_not_configured", "minimum_free_bytes": self.minimum}
        if self.mode in {"auto", "manual"}:
            policy = limits()
            minimum = max(self.minimum, policy["AUTO_MIN_FREE_GB"] * 10**9)
            return check(self.nas, minimum, self.export, percent=policy["AUTO_MIN_FREE_PERCENT"])
        return check(self.nas, self.minimum, self.export)


def stop(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    (root / "STOP_BOOKING").touch(mode=0o600)


def get_approval(db):
    row = db.execute("SELECT trial FROM arm_control WHERE id=1").fetchone()
    return json.loads(row[0]) if row else None


def approve(db, run_id, digest):
    record = db.execute("SELECT report FROM dry_runs WHERE id=?", (run_id,)).fetchone()
    if record is None:
        raise SourceError("Dry Run snapshot not found")
    report = json.loads(record[0])
    plan = report.get("trial_plan")
    if (report.get("mode") != "dry_run" or not plan or not plan["episodes"]
            or len(plan["episodes"]) > TRIAL_LIMIT or fingerprint(plan) != digest):
        raise SourceError("trial plan or approval fingerprint does not match")
    approval = {"run_id": run_id, "digest": digest, "plan": plan}
    previous = get_approval(db)
    if previous and previous["digest"] != digest:
        raise SourceError("another trial manifest was already approved for this database")
    with db:
        db.execute("INSERT OR REPLACE INTO arm_control VALUES (1,?)", (json.dumps(approval, ensure_ascii=False),))
    return approval


def site(epg):
    return hashlib.sha256(epg.url.encode()).hexdigest()


def options_for(db, runtime, epg, rows, programs):
    if runtime.mode == "manual":
        if setting("ADMIN_ALLOW_BOOKING") != "1":
            return [], "manual_disabled"
        return [[slot] for slot in runtime.selected], None
    if runtime.mode == "trial":
        approval = get_approval(db)
        if not approval or approval["plan"].get("site") != site(epg):
            return [], "trial_approval_missing_or_wrong_site"
        plan = approval["plan"]
        if (("profile" in plan and plan["profile"] != encode_profile())
                or ("recording_root" in plan and plan["recording_root"] != recording_root())):
            return [], "trial_recording_configuration_changed"
        return [[entry["primary"], *entry["alternatives"]] for entry in approval["plan"]["episodes"]], None
    if setting("ENABLE_AUTO") != "1":
        return [], "auto_disabled"
    groups = {}
    for row in rows:
        if row["decision"] not in {"candidate", "alternative"} or row["classification"] != "anime":
            continue
        slot = slot_for(row, programs[row["program_id"]])
        identity = slot["identity"]
        if not identity["bundled"] and (identity["confidence"] in {"medium", "high"}
                                       or setting("UNKNOWN_EPISODES") == "allow"):
            groups.setdefault(row["episode_group"], []).append(slot)
    return sorted(groups.values(), key=lambda group: (len(group), group[0]["start_ms"])), None



def recording_plan(rows, programs, occupied, tuners, channels, now, attempts):
    policy = limits()

    def slot(row):
        program = programs[row["program_id"]]
        return {"start_ms": program["startAt"], "end_ms": program["endAt"]}

    def eligible(row):
        identity = row["identity"]
        if row["classification"] != "anime" or identity["bundled"] or (
                identity["confidence"] == "low" and setting("UNKNOWN_EPISODES") != "allow"):
            return "identity_requires_review"
        if row.get("access", {}).get("eligibility") != "eligible":
            return "channel_unavailable"
        if slot(row)["start_ms"] < now + MIN_LEAD:
            return "too_close_to_start"
        if blocked(slot_for(row, programs[row["program_id"]]), attempts):
            return "existing_episode"
        return quota(slot(row), now, attempts, policy)

    def within_budget(row, selected):
        return quota(slot(row), now, attempts + [slot(other) for other in selected], policy)

    return simulate(rows, {pid: padded(row) for pid, row in programs.items()},
                    [padded(row) for row in occupied], tuners, channels, eligible, within_budget)

def preflight(epg, mirakurun, runtime, slot, observed, rows, programs, channels, now, failed_ids=()):
    current = epg.read(f"schedules/detail/{slot['program_id']}", isHalfWidth="false")
    if (current["id"], current["channelId"], current["startAt"], current["endAt"], key(current["name"])) != (
        slot["program_id"], slot["channel_id"], slot["start_ms"], slot["end_ms"], key(slot["name"])
    ):
        return "slot_changed_since_approval_or_scan"
    if current.get("isFree") is not observed.get("isFree"):
        return "broadcast_access_changed"
    if any(key(current.get(field)) != key(observed.get(field)) for field in ("description", "extended")):
        return "broadcast_metadata_changed"
    reserves = epg.pages("reserves", "reserves", type="all")
    records = epg.pages("recorded", "records") + epg.pages("recording", "records")
    active = occupied_slots(records, reserves)
    for reserve in reserves:
        pid = reserve.get("programId")
        if pid == slot["program_id"] or (pid is None and reserve["channelId"] == slot["channel_id"]
                                         and overlap(current, reserve) and key(reserve.get("name")) == key(slot["name"])):
            return "broadcast_already_reserved"
        if pid in rows and related(slot, slot_for(rows[pid], programs[pid])):
            return "episode_already_reserved"
    for record in records:
        pid = record.get("programId")
        if pid == slot["program_id"] and record["channelId"] == slot["channel_id"] and overlap(current, record):
            return "broadcast_already_observed_in_library"
        drop = record.get("dropLogFile") or record.get("dropLog") or {}
        failed = record["id"] in failed_ids or any(drop.get(field, 0) for field in ("errorCnt", "dropCnt", "scramblingCnt"))
        if not failed and pid in rows and related(slot, slot_for(rows[pid], programs[pid])):
            return "episode_already_observed_in_library"
    hardware = [row for row in mirakurun.read("tuners") if row.get("isAvailable") and not row.get("isFault")]
    tuners = [row["types"] for row in hardware]
    if conflict(padded(current), [padded(row) for row in active], tuners, channels):
        return "tuner_conflict"
    if current["startAt"] < now + CANCEL_LEAD:
        free = [row["types"] for row in hardware if row.get("isFree")]
        if conflict(padded(current), [padded(row) for row in active], free, channels):
            return "near_start_tuner_occupied"
    futures = sum(estimate(max(now, row["startAt"]), row["endAt"])["required_bytes"]
                  for row in active if row["endAt"] > now)
    if not has_capacity(runtime.storage(), slot["estimate"]["required_bytes"] + futures):
        return "storage_unavailable_or_low"
    return None


def sync(db, epg, mirakurun, runtime, rows, programs, channels, version, plan=None):
    attempts = entries(db)
    result = {"mode": runtime.mode, "trial_used": sum(row["mode"] == "trial" for row in attempts),
              "trial_limit": TRIAL_LIMIT, "submitted": [], "skipped": {}}
    if runtime.mode == "dry-run" or runtime.stopped or version != "2.10.0":
        result["gate"] = "dry_run" if runtime.mode == "dry-run" else "emergency_stop" if runtime.stopped else "unsupported_epg_version"
        return result
    options, error = options_for(db, runtime, epg, rows, programs)
    if error:
        return result | {"gate": error}
    safety = limits() if runtime.mode in {"auto", "manual"} else None
    if runtime.mode == "auto" and setting("DISCORD_PAUSED") is True:
        return result | {"gate": "discord_paused"}
    if runtime.mode == "auto" and (reason := observe(safety, utc_ms())["reason"]):
        return result | {"gate": reason}
    if runtime.mode == "auto" and plan is not None:
        assessed = {row["program_id"]: row for row in rows}
        options = [[slot_for(assessed[pid], programs[pid]) for pid in (primary, *plan["fallback"][primary])]
                   for primary in plan["selected"]]
        result["skipped"].update(plan["held"])
    config = epg.read("config")
    profile = encode_profile()
    if recording_root() not in config.get("recorded", []) or (profile and profile not in config.get("encode", [])):
        return result | {"gate": "required_profile_or_recording_root_unavailable"}
    current_rows = {row["program_id"]: row for row in rows}
    failed_ids = {entry.get("recorded_id") for entry in attempts if axes(entry)[0] in QUALITY_FAILURES}
    api = BookingAPI(epg)
    for group in options:
        if runtime.stopped or runtime.mode == "trial" and result["trial_used"] >= TRIAL_LIMIT:
            break
        for approved in group:
            now = utc_ms()
            pid = approved["program_id"]
            source = current_rows.get(pid)
            if not source or source["decision"] not in {"candidate", "alternative"} or approved["start_ms"] < now + MIN_LEAD:
                result["skipped"][pid] = "no_longer_eligible_or_too_close"
                continue
            slot = slot_for(source, programs[pid])
            was = approved["identity"]
            current = slot["identity"]
            identity_changed = (any(was[field] != current[field] for field in ("episode", "season", "variant", "tid", "year"))
                                or key(was["subtitle"]) != key(current["subtitle"]))
            if (runtime.mode in {"trial", "manual"} and ((runtime.mode == "trial" and not trial_allowed(slot)) or identity_changed
                    or any(slot[k] != approved[k] for k in ("channel_id", "start_ms", "end_ms", "name"))
                    or slot["identity"].get("master_id", "") != approved["identity"].get("master_id", ""))):
                result["skipped"][pid] = "changed_since_approval"
                continue
            if source["access"]["eligibility"] != "eligible" or blocked(slot, attempts):
                result["skipped"][pid] = "access_or_existing_episode"
                continue
            if safety and (reason := quota(slot, now, attempts, safety)):
                result["skipped"][pid] = reason
                continue
            try:
                reason = preflight(epg, mirakurun, runtime, slot, programs[pid], current_rows, programs, channels, now, failed_ids)
            except SourceError as exc:
                event("preflight_read_failed", error=str(exc))
                return result | {"gate": "preflight_read_failed"}
            if reason:
                result["skipped"][pid] = reason
                if reason == "storage_unavailable_or_low":
                    return result | {"gate": reason}
                continue
            if runtime.stopped or slot["start_ms"] < utc_ms() + MIN_LEAD:
                return result | {"gate": "emergency_stop_or_lead_expired"}
            gate = None

            def can_submit():
                nonlocal gate
                current_time = utc_ms()
                if runtime.stopped or slot["start_ms"] < current_time + MIN_LEAD:
                    gate = "emergency_stop_or_lead_expired"
                elif runtime.mode == "auto":
                    gate = observe(safety, current_time)["reason"]
                return gate is None

            entry = submit(db, api, slot | {"site": site(epg)}, runtime.mode, now, can_submit=can_submit)
            if entry is None:
                return result | {"gate": "trial_limit"}
            attempts.append(entry)
            if runtime.mode == "trial":
                result["trial_used"] += 1
            result["submitted"].append({"program_id": pid, "state": entry["state"], "reserve_id": entry.get("reserve_id")})
            event("arm_reservation_attempt", program_id=pid, state=entry["state"], mode=runtime.mode)
            if entry["state"] == "uncertain":
                return result | {"gate": "uncertain_post"}
            if entry["state"] == "cancelled":
                return result | {"gate": gate or "emergency_stop_or_lead_expired"}
            break
    return result


def cancel_future(db, epg, runtime, reserve_id):
    if not runtime.stopped:
        raise SourceError("set emergency stop before cancelling a future ARMs reservation")
    matches = [row for row in entries(db) if row.get("reserve_id") == reserve_id and row["state"] == "reserved"]
    if len(matches) != 1:
        raise SourceError("reservation is not in ARMs's owned scheduled state")
    entry = matches[0]
    if entry.get("site") not in (None, site(epg)) or epg.read("version")["version"] != "2.10.0":
        raise SourceError("unsupported EPGStation version")
    reserve = epg.read(f"reserves/{reserve_id}", isHalfWidth="false")
    if reserve.get("id") != reserve_id or not owns(entry, reserve):
        raise SourceError("reservation ownership could not be verified")
    program = epg.read(f"schedules/detail/{entry['program_id']}", isHalfWidth="false")
    if (program["channelId"] != entry["channel_id"] or program["startAt"] != reserve["startAt"]
            or program["startAt"] < utc_ms() + CANCEL_LEAD):
        raise SourceError("reservation must be at least 30 minutes from start with unchanged EPG time")
    recording = epg.pages("recording", "records")
    if any(row.get("programId") == entry["program_id"] for row in recording) or program["startAt"] < utc_ms() + CANCEL_LEAD:
        raise SourceError("recording has begun or cancellation lead expired")
    save(db, entry, utc_ms(), "cancelling", "operator_requested_future_cancellation")
    try:
        BookingAPI(epg).cancel(reserve_id)
    except WriteError as exc:
        save(db, entry, utc_ms(), "cancel_uncertain", str(exc))
    else:
        save(db, entry, utc_ms(), "cancelled", "operator_cancelled_future_reservation")
    return entry

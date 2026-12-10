"""Shared recording budget and fail-closed Auto monitor checks."""
import json
from datetime import datetime, timedelta
from pathlib import Path

from .config import setting
from .sources import JST
from .storage import estimate

DEFAULTS = {
    "AUTO_HORIZON_HOURS": 24,
    "AUTO_DAILY_COUNT": 2,
    "AUTO_DAILY_MINUTES": 60,
    "AUTO_DAILY_TS_GB": 20,
    "AUTO_QUEUE_LIMIT": 2,
    "AUTO_MIN_FREE_GB": 500,
    "AUTO_MIN_FREE_PERCENT": 15,
}
MAX_MONITOR_AGE = timedelta(minutes=3)


def limits():
    return {name: int(setting(name, default)) for name, default in DEFAULTS.items()}


def storage_floor(policy, total):
    return max(policy["AUTO_MIN_FREE_GB"] * 10**9,
               (total * policy["AUTO_MIN_FREE_PERCENT"] + 99) // 100)


def jst_date(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, JST).date().isoformat()


def usage(attempts):
    days = {}
    for row in attempts:
        # Keep accepted and ambiguous intents in the budget even if later cancelled or failed.
        if (row.get("state") == "rejected" or row.get("reservation_post_skipped")
                or "start_ms" not in row or "end_ms" not in row):
            continue
        bucket = days.setdefault(jst_date(row["start_ms"]), dict(count=0, duration_ms=0, ts_bytes=0))
        bucket["count"] += 1
        bucket["duration_ms"] += row["end_ms"] - row["start_ms"]
        bucket["ts_bytes"] += estimate(row["start_ms"], row["end_ms"])["ts_bytes"]
    return days


def quota(slot, now, attempts, policy):
    if slot["start_ms"] > now + policy["AUTO_HORIZON_HOURS"] * 3_600_000:
        return "outside_booking_horizon"
    used = usage(attempts).get(jst_date(slot["start_ms"]), {})
    proposed = estimate(slot["start_ms"], slot["end_ms"])["ts_bytes"]
    if used.get("count", 0) + 1 > policy["AUTO_DAILY_COUNT"]:
        return "daily_recording_count"
    if used.get("duration_ms", 0) + slot["end_ms"] - slot["start_ms"] > policy["AUTO_DAILY_MINUTES"] * 60_000:
        return "daily_recording_duration"
    if used.get("ts_bytes", 0) + proposed > policy["AUTO_DAILY_TS_GB"] * 10**9:
        return "daily_ts_capacity"
    return None


def observe(policy, now):
    path = setting("WORKER_MONITOR_FILE")
    if not path:
        return {"reason": "worker_monitor_missing"}
    try:
        with Path(path).open("rb") as stream:
            report = json.loads(stream.read(65536))
        checked = datetime.fromisoformat(report["checked_at"])
        age = datetime.fromtimestamp(now / 1000, JST) - checked
        queue = report.get("queue", {})
        pending, working = queue.get("pending"), queue.get("working")
        free = report.get("free_bytes")
        errors = report["errors"]
        if not isinstance(errors, list) or any(not isinstance(x, str) for x in errors):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {"reason": "worker_monitor_invalid"}
    status = {"checked_at": checked.astimezone(JST).isoformat(), "worker": report.get("worker"), "pending": pending,
              "working": working, "free_bytes": free}
    if not -timedelta(seconds=15) <= age <= MAX_MONITOR_AGE:
        reason = "worker_monitor_stale"
    elif report.get("nfs") is not True:
        reason = "worker_nfs_unavailable"
    elif report.get("worker") != "running":
        reason = "worker_not_running"
    elif not report.get("vaapi_device") or any(x != "storage_low" for x in errors) or (
            report.get("ok") is not True and errors != ["storage_low"]):
        reason = next((x for x in errors if x in {"pending_not_picked_up", "working_not_progressing",
                                                "encode_failed"}), "worker_unhealthy")
    elif any(type(n) is not int or n < 0 for n in (pending, working, free)):
        reason = "worker_monitor_invalid"
    elif pending + working >= policy["AUTO_QUEUE_LIMIT"]:
        reason = "worker_queue_limit"
    else:
        reason = None
    return status | {"reason": reason}

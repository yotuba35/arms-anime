"""Phase K: usage-rate alert for EPGStation's recording storage.

Reads only `GET /api/storages`. This module never decides what to record and never changes anything in EPGStation;
a notice is just a row in the existing notification outbox, so every Discord delivery guard still applies.
"""
import json
from datetime import datetime

from .notices import NOTIFICATION_DEFAULTS, enqueue
from .sources import JST, SourceError

REPEAT_SECONDS = 24 * 3600
LEVELS = ("warning", "danger")
THRESHOLDS = {"CAPACITY_WARNING_PERCENT": 80, "CAPACITY_DANGER_PERCENT": 90}
TOGGLE = "DISCORD_NOTIFY_CAPACITY"


def fetch(epg, name, now):
    """Current usage of the storage ARMs records into. Failures are returned, never raised: a scan must go on."""
    observed = {"observed_at": datetime.fromtimestamp(now, JST).isoformat()}
    try:
        answer = epg.read("storages")
    except SourceError:
        return {"ok": False, "reason": "fetch_failed"} | observed
    items = answer.get("items") if isinstance(answer, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return {"ok": False, "reason": "invalid_response"} | observed
    matches = [item for item in items if item.get("name") == name]
    if not matches and len(items) == 1:
        matches = items
    if not matches:
        return {"ok": False, "reason": "storage_not_found"} | observed
    total, used, free = (matches[0].get(field) for field in ("total", "used", "available"))
    if any(type(value) is not int or value < 0 for value in (total, used, free)) or not total or not used + free:
        return {"ok": False, "reason": "invalid_response"} | observed
    # Same ratio as `df`: blocks reserved by the filesystem are not offered as free space.
    return {"ok": True, "reason": "ok", "name": str(matches[0].get("name")), "total_bytes": total,
            "used_bytes": used, "free_bytes": free, "used_percent": used * 1000 // (used + free) / 10} | observed


def thresholds(settings):
    return tuple(int(settings.get(field, default)) for field, default in THRESHOLDS.items())


def level_of(reading, settings):
    """"ok", "warning", "danger", or "unknown" when the usage could not be read."""
    if not reading or not reading.get("ok"):
        return "unknown"
    used, free = reading["used_bytes"], reading["free_bytes"]
    warning, danger = thresholds(settings)
    # Integer comparison, so that exactly 80% is a warning.
    if used * 100 >= danger * (used + free):
        return "danger"
    return "warning" if used * 100 >= warning * (used + free) else "ok"


def view(reading, settings):
    """Display model for the management UI."""
    warning, danger = thresholds(settings)
    return (reading or {"ok": False, "reason": "not_checked"}) | {
        "level": level_of(reading, settings), "warning_percent": warning, "danger_percent": danger,
        "notify": bool(settings.get(TOGGLE, NOTIFICATION_DEFAULTS[TOGGLE]))}


def _discard_pending(db):
    db.execute("UPDATE notification_outbox SET state='obsolete' WHERE kind='capacity' AND state='pending'")


def discard_superseded(db):
    """A send that is retried returns to 'pending', possibly after a reset or a newer notice. Revoke it then."""
    latest = db.execute("SELECT max(notified) FROM notification_signals WHERE id IN (?,?)",
                        tuple(f"capacity:{name}" for name in LEVELS)).fetchone()[0]
    pending = db.execute("SELECT id,payload FROM notification_outbox WHERE kind='capacity' AND state='pending'").fetchall()
    db.executemany("UPDATE notification_outbox SET state='obsolete' WHERE id=?",
                   [(identifier,) for identifier, raw in pending if json.loads(raw)["at"] != latest])


def evaluate(db, reading, settings, now):
    """Queue at most one notice; return its id or None. The caller owns the transaction.

    While usage stays at a level it is sent at most once per 24 hours, and a rise to a higher level is sent
    immediately: falling below a level's threshold forgets that it was sent. A failed read changes nothing.
    """
    level = level_of(reading, settings)
    if level == "unknown":
        return None
    above = LEVELS if level == "ok" else LEVELS[LEVELS.index(level) + 1:]
    db.executemany("DELETE FROM notification_signals WHERE id=?", [(f"capacity:{name}",) for name in above])
    if level == "ok":
        _discard_pending(db)
        return None
    if not settings.get(TOGGLE, NOTIFICATION_DEFAULTS[TOGGLE]):
        return None
    row = db.execute("SELECT notified FROM notification_signals WHERE id=?", (f"capacity:{level}",)).fetchone()
    if row and now - row[0] < REPEAT_SECONDS:
        return None
    # A notice also covers the levels under it: dropping from danger to warning is not news.
    for name in LEVELS[:LEVELS.index(level) + 1]:
        db.execute("INSERT INTO notification_signals VALUES (?,'notified',?,?,1) ON CONFLICT(id) DO UPDATE SET "
                   "changed=excluded.changed,notified=excluded.notified,generation=generation+1",
                   (f"capacity:{name}", now, now))
    _discard_pending(db)
    warning, danger = thresholds(settings)
    payload = {field: reading[field] for field in ("name", "total_bytes", "used_bytes", "free_bytes", "used_percent")}
    payload |= {"value": level, "at": now, "warning_percent": warning, "danger_percent": danger}
    # A Discord bot older than the engine (partial update or rollback) formats unknown kinds with these fields.
    payload |= {"target": "録画ストレージ使用率", "safety": None,
                "impact": f"使用率 {reading['used_percent']:.1f}% · 空き {reading['free_bytes'] / 10**9:.1f} GB",
                "check": f"閾値 警告{warning}% · 危険{danger}%"}
    return enqueue(db, f"capacity:{level}:{now}", "capacity", payload, now)

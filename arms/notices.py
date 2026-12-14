"""Durable delivery and seasonal policy state owned by the recorder."""
import hashlib
import json
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .identity import is_frame_title
from .sources import JST
from .program_content import notice_overview
from .safety import storage_floor
from .storage import GIB
from .preferences import work_preference

SCHEMA = """
CREATE TABLE IF NOT EXISTS premieres (
 id TEXT PRIMARY KEY, work TEXT NOT NULL REFERENCES catalog_works(id), payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notification_outbox (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
 due INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, receipt TEXT
);
CREATE TABLE IF NOT EXISTS notification_signals (
 id TEXT PRIMARY KEY, value TEXT NOT NULL, changed INTEGER NOT NULL, notified INTEGER NOT NULL,
 generation INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS premiere_deferrals (id TEXT PRIMARY KEY REFERENCES premieres(id), at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS discord_actions (id TEXT PRIMARY KEY, handled INTEGER NOT NULL);
"""

ACTIONS = {"series": ("record", "all"), "priority": ("priority", "all"),
           "first": ("record", "first"), "ignore": ("exclude", "all")}


NOTIFICATION_DEFAULTS = {
    "DISCORD_NOTIFY_PREMIERES": True,
    "DISCORD_NOTIFY_SUCCESS": False,
    "DISCORD_NOTIFY_FAILURE": True,
    "DISCORD_NOTIFY_STORAGE": True,
    "DISCORD_NOTIFY_CAPACITY": True,
    "DISCORD_NOTIFY_INCIDENT": True,
    "DISCORD_NOTIFY_RECOVERY": True,
    # Opt-in. A conflict question is only sent after the operator enables it on the Web settings screen.
    "DISCORD_NOTIFY_CONFLICT": False,
}


def notification_enabled(settings, kind, payload):
    owners = {name.strip() for name in settings.get("DISCORD_EXTERNAL_ALERTS", "").split(",")}
    if (kind == "incident" and payload.get("target") in owners) or (kind == "storage" and "storage" in owners):
        return False
    if kind in {"incident", "storage"} and payload.get("value") == "ok":
        field = "DISCORD_NOTIFY_RECOVERY"
    elif kind in {"premiere", "reminder", "continuation"}:
        field = "DISCORD_NOTIFY_PREMIERES"
    elif kind == "conflict":
        field = "DISCORD_NOTIFY_CONFLICT"
    elif kind == "capacity":
        field = "DISCORD_NOTIFY_CAPACITY"
    elif kind == "result":
        field = "DISCORD_NOTIFY_SUCCESS" if payload.get("value") == "success" else "DISCORD_NOTIFY_FAILURE"
    elif kind in {"storage", "incident"}:
        field = "DISCORD_NOTIFY_" + kind.upper()
    else:
        return True
    return settings.get(field, NOTIFICATION_DEFAULTS[field])


def discard_disabled_notices(db, settings):
    # Ambiguous deliveries must still be reconciled after a policy change. Only unsent work is revoked.
    pending = db.execute("SELECT id,kind,payload FROM notification_outbox WHERE state='pending'").fetchall()
    db.executemany("UPDATE notification_outbox SET state='obsolete' WHERE id=?", [
        (identifier,) for identifier, kind, raw in pending if not notification_enabled(settings, kind, json.loads(raw))
    ])


def dumps(data):
    return json.dumps(data, ensure_ascii=False)


def observe_premieres(db, assessments, source_data, now=None):
    now = now or datetime.now(JST)
    channels, airings, titles = source_data
    stations = {row["ChID"]: row["ChName"] for row in channels}
    # An exact calendar title ID can corroborate an EPG match. Provider-only rows cannot book.
    epg, epg_first = {}, {}
    for row in assessments:
        identity = row["identity"]
        tid = str(identity.get("tid") or "")
        if (not tid or row["classification"] != "anime" or identity["confidence"] == "low" or row["decision"] == "started_or_past"
                or "rerun_excluded" in row["evidence"] or "[再]" in row["name"] or "【再】" in row["name"]):
            continue
        epg.setdefault(tid, []).append(row)
        if identity["episode"] == "1":
            epg_first.setdefault(tid, []).append(row)
    first = {}
    for row in airings:
        tid = row.get("TID")
        title = titles.get(tid, {})
        if title.get("Cat") != "1" or row.get("Count") != "1":
            continue
        try:
            start = datetime.fromisoformat(row["StTime"]).replace(tzinfo=JST)
            if (start.year, start.month) != (int(title["FirstYear"]), int(title["FirstMonth"])):
                continue
        except (KeyError, ValueError, TypeError):
            continue
        if tid not in first or start < first[tid][0]:
            first[tid] = start, row
    for tid, meta in titles.items():
        if meta.get("Cat") != "1" or not meta.get("Title"):
            continue
        try:
            month = datetime(int(meta["FirstYear"]), int(meta["FirstMonth"]), 1, tzinfo=JST)
        except (KeyError, ValueError, TypeError):
            continue
        start, airing = first.get(tid, (None, {}))
        work = f"syoboi:{tid}"
        matches = epg.get(tid, [])
        ids = {row["work_id"] for row in matches}
        matched = min(matches, key=lambda row: (row["access"]["eligibility"] != "eligible", row["start_at"])) if len(ids) == 1 else None
        if matched:
            work = matched["work_id"]
        title = titles[tid]["Title"]
        db.execute("INSERT OR IGNORE INTO catalog_works(id,title) VALUES (?,?)", (work, title))
        pid = f"syoboi:{tid}"
        old = db.execute("SELECT work,payload FROM premieres WHERE id=?", (pid,)).fetchone()
        if not start and matched and tid in epg_first:
            first_epg = min(epg_first[tid], key=lambda row: row["start_at"])
            first_time = datetime.fromisoformat(first_epg["start_at"])
            if first_time.strftime("%Y-%m") == month.strftime("%Y-%m"):
                start = first_time
        observed = {"title": title, "season": (matched or {}).get("identity", {}).get("season") or "",
                    "source": "epg" if matched else "syoboi", "start": start.isoformat() if start else None,
                    "release_month": month.isoformat(), "first_detected": now.isoformat(),
                    "channel": stations.get(airing.get("ChID")), "reception": matched["access"]["eligibility"] if matched else "unknown",
                    "epg_start": matched["start_at"] if matched else None, "epg_channel": matched["channel"] if matched else None,
                    "epg_program_id": matched.get("program_id") if matched else None,
                    "confidence": matched["identity"]["confidence"] if matched else "external_only",
                    "evidence": matched.get("evidence", []) if matched else []}
        if old:
            prior = json.loads(old[1])
            if prior.get("start") and (not start or datetime.fromisoformat(prior["start"]) <= now):
                observed["start"] = prior["start"]
            observed["first_detected"] = prior.get("first_detected", observed["first_detected"])
            if not matched and old[0] == work:
                for field in ("epg_start", "epg_channel", "epg_program_id"):
                    observed[field] = prior.get(field)
        db.execute("INSERT INTO premieres VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET work=excluded.work,payload=excluded.payload",
                   (pid, work, dumps(observed)))

    linked = {row["work_id"] for group in epg.values() for row in group}
    for row in assessments:
        ident = row["identity"]
        # Block names are not registered as works (see observe_catalog), so they cannot be premieres either.
        if (row["work_id"] in linked or ident.get("tid") or row["classification"] != "anime" or is_frame_title(ident["title"]) or
                not row.get("explicit_premiere") or ident["episode"] != "1" or
                ident["confidence"] == "low" or "[再]" in row["name"] or "【再】" in row["name"]):
            continue
        start = datetime.fromisoformat(row["start_at"])
        token = hashlib.sha256(f'{row["work_id"]}:{ident["season"]}:{start.year}:{(start.month-1)//3}'.encode()).hexdigest()
        data = {"title": ident["title"], "season": ident["season"], "source": "epg", "start": row["start_at"],
                "release_month": start.replace(day=1).isoformat(), "first_detected": now.isoformat(),
                "channel": row["channel"], "epg_start": row["start_at"], "epg_channel": row["channel"],
                "epg_program_id": row.get("program_id"),
                "reception": row["access"]["eligibility"], "confidence": ident["confidence"],
                "evidence": row.get("evidence", [])}
        db.execute("""
            INSERT INTO premieres VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET payload=json_set(
                premieres.payload,'$.epg_program_id',json_extract(excluded.payload,'$.epg_program_id'))
            WHERE json_extract(premieres.payload,'$.epg_start')=json_extract(excluded.payload,'$.epg_start')
                AND json_extract(premieres.payload,'$.epg_program_id') IS NULL
        """, ("epg:" + token, row["work_id"], dumps(data)))


def airing_timestamp(row):
    return int(datetime.fromisoformat(row["start"]).timestamp()) if row.get("start") else None


def season_rows(db, now, catalog, legacy, *, current=True):
    start = datetime.fromtimestamp(now, JST)
    quarter = (start.month - 1) // 3
    rows = []
    for pid, work, raw in db.execute("SELECT id,work,payload FROM premieres ORDER BY id"):
        row = json.loads(raw)
        airing = datetime.fromisoformat(row["start"] or row["release_month"])
        if current and (airing.year, (airing.month - 1) // 3) != (start.year, quarter):
            continue
        work = legacy["aliases"].get(work, work)
        entry = catalog["works"].get(work, {})
        policy, reason = work_preference(legacy | {"catalog": catalog}, work)
        source = {"series_preference": "series", "attribute_preference": "attribute"}.get(reason, "work")
        state = "excluded" if policy == "exclude" else "selected" if policy and source != "attribute" and policy != "automatic" else "unanswered"
        providers = catalog["observations"].get(work, {})
        observed = providers.get("operator", {}).get("facts", [])
        genre = "・".join(fact["value"] for fact in observed if fact["kind"] == "genre")
        age = next((fact["value"] for fact in observed if fact["kind"] == "age"), None)
        overview = notice_overview(db, row.get("epg_program_id"), row.get("epg_start"), work, legacy["aliases"])
        rows.append(row | {"title": legacy["works"].get(work, {}).get("title") or entry.get("title") or row["title"], "genre": genre, "age": age, "summary": providers.get("wikidata", {}).get("summary"), "id": pid, "work": work, "state": state, "policy": policy, "policy_source": source,
                           "generation": entry.get("generation", 0), "scope": entry.get("scope")} | overview)
    # An EPG-only entry that later gains an exact provider link shares one notification identity.
    published = set()
    canonical = []
    for row in sorted(rows, key=lambda item: (item["work"], item["id"].startswith("syoboi:"))):
        bucket = (row["work"], row["season"], row["release_month"][:7])
        if bucket in published:
            continue
        published.add(bucket)
        canonical.append(row)
    return sorted(canonical, key=lambda row: (row["start"] or row["release_month"], row["id"]))


def enqueue(db, key, kind, payload, now):
    identifier = hashlib.sha256(key.encode()).hexdigest()[:24]
    db.execute("INSERT OR IGNORE INTO notification_outbox(id,kind,payload,state,due) VALUES (?,?,?,'pending',?)",
               (identifier, kind, dumps(payload), now))
    return identifier


def materialize_premieres(db, rows, now, settings, revision):
    if not notification_enabled(settings, "premiere", {}):
        return
    for row in rows:
        first = airing_timestamp(row)
        detected = int(datetime.fromisoformat(row["first_detected"]).timestamp())
        if (first is not None and first <= now) or (first is None and now - detected >= 14 * 86400) or row["state"] == "excluded":
            continue
        kind = "continuation" if (row["policy"], row["policy_source"]) == ("favorite", "series") else "premiere"
        if row["state"] == "selected" and kind != "continuation":
            continue
        message = row | {"revision": revision, "expires": (first or detected + 7 * 86400) + 7 * 86400}
        original = enqueue(db, row["id"] + ":initial", kind, message, now)
        delivered = db.execute("SELECT state,due FROM notification_outbox WHERE id=?", (original,)).fetchone()
        if (settings.get("SEASON_REMINDER", True) and kind == "premiere" and first is not None and
                first - 24 * 3600 <= now < first and delivered[0] == "sent" and now - delivered[1] >= 4 * 3600):
            enqueue(db, row["id"] + ":reminder", "reminder", message, now)


def lease(db, now):
    # A crashed sender may already have delivered. Reconcile this item with Discord history.
    db.execute("UPDATE notification_outbox SET state='check',lease=NULL WHERE state='leased' AND due<=?", (now,))
    item = db.execute("SELECT id,kind,payload,state FROM notification_outbox "
                      "WHERE state IN ('pending','check') AND due<=? ORDER BY due,id LIMIT 1", (now,)).fetchone()
    if not item:
        return None
    identifier, kind, raw, state = item
    token = uuid.uuid4().hex
    db.execute("UPDATE notification_outbox SET state='leased',due=?,lease=?,attempts=attempts+1 WHERE id=?",
               (now + 180, token, identifier))
    return {"id": identifier, "kind": kind, "payload": json.loads(raw), "reconcile": state == "check", "lease": token}


def acknowledge(db, identifier, token, state, now, receipt=None):
    row = db.execute("SELECT attempts FROM notification_outbox WHERE id=? AND state='leased' AND lease=?",
                     (identifier, token)).fetchone()
    if not row:
        return False
    due = now if state == "sent" else now + min(3600, 30 * 2 ** min(row[0], 7))
    if state == "retry":
        state = "pending"
    db.execute("UPDATE notification_outbox SET state=?,due=?,lease=NULL,receipt=? WHERE id=?",
               (state, due, receipt, identifier))
    return True


def storage_status(report, monitor, limits, settings):
    storage = report.get("storage", {})
    capacity = storage.get("total_bytes")
    free = monitor.get("free_bytes")
    floor = max(int(settings.get("MIN_FREE_GIB", 20)) * GIB, storage_floor(limits, capacity)) if (
        type(capacity) is int and capacity > 0) else None
    if floor is None or type(free) is not int:
        return {"status": "unknown", "free": free, "capacity": capacity, "floor": floor}
    estimate = report.get("storage_projection", {})
    projected = free - estimate.get("additional_bytes", 0)
    warning = max(floor, capacity * settings.get("STORAGE_WARNING_PERCENT", 20) // 100)
    caution = max(warning, capacity * settings.get("STORAGE_CAUTION_PERCENT", 30) // 100)
    level = "danger" if projected <= floor else "warning" if projected <= warning else "caution" if projected <= caution else "ok"
    return {"status": level, "free": free, "capacity": capacity, "projected_free": projected, "floor": floor,
            "forecast_days": report.get("storage_forecast_days")}


def signal(db, key, value, now, payload, repeat_after=None, *, settings=None):
    row = db.execute("SELECT value,changed,notified,generation FROM notification_signals WHERE id=?", (key,)).fetchone()
    if row and row[0] == value and (not repeat_after or value == "ok" or now - row[2] < repeat_after):
        return
    generation = row[3] + 1 if row else 1
    changed = now if not row or row[0] != value else row[1]
    db.execute("INSERT INTO notification_signals VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
               "value=excluded.value,changed=excluded.changed,notified=excluded.notified,generation=excluded.generation",
               (key, value, changed, now, generation))
    if (row or payload.get("notify_initial", False)) and not (row is None and value == "ok"):
        notice = payload | {"value": value, "at": now}
        if settings is None or notification_enabled(settings, payload["kind"], notice):
            enqueue(db, f"{key}:{generation}", payload["kind"], notice, now)


def report_due(settings, now, prefix="DISCORD_DAILY", default="20:00"):
    if not settings.get(prefix + "_ENABLED"):
        return None
    time = datetime.fromtimestamp(now, ZoneInfo(settings.get("DISCORD_TIMEZONE", "Asia/Tokyo")))
    hour, minute = map(int, settings.get(prefix + "_TIME", default).split(":"))
    gap = (time.hour * 60 + time.minute) - (hour * 60 + minute)
    return time if 0 <= gap < 60 else None


def materialize_status(db, report, summary, bookings, now, settings):
    safety = summary["safety"]
    incidents = {
        "epg": "ok" if summary["fresh"] else "epg_stale",
        "tuner": "ok" if report.get("tuners") else "tuner_unavailable",
        "worker": safety.get("monitor", {}).get("reason") or "ok",
        "reservation": safety["reason"] or "ok",
    }
    # One worker/storage fault can also pause bookings. Keep it under its original owner.
    if incidents["reservation"] in {incidents["worker"], "storage_low"}:
        del incidents["reservation"]
    owned_external = {name.strip() for name in settings.get("DISCORD_EXTERNAL_ALERTS", "").split(",")}
    for name, value in incidents.items():
        if name in owned_external:
            continue
        if value in {"auto_disabled", "emergency_stop"}:
            value = "ok"
        signal(db, f"incident:{name}", value, now, {"kind": "incident", "target": name, "notify_initial": True,
               "impact": "新規予約の可否に影響", "safety": safety["reason"], "check": "設定画面と外部監視を確認"},
               repeat_after=6 * 3600, settings=settings)
    storage = summary["storage"]
    if storage["status"] != "unknown" and "storage" not in owned_external:
        signal(db, "storage", storage["status"], now, {"kind": "storage", "target": "NAS",
               "notify_initial": True, "storage": storage, "safety": safety["reason"],
               "impact": "録画と変換の作業領域", "check": "空き容量と今後の予約を確認"}, repeat_after=24 * 3600, settings=settings)
    for row in bookings:
        if not row.get("start_ms") or row["start_ms"] < (now - 2 * 86400) * 1000:
            continue
        state = row["recording_state"], row["encoding_state"]
        for index, terminal in enumerate(({"success", "failed", "corrupt"}, {"success", "failed", "cancelled"})):
            if state[index] in terminal:
                signal(db, f"result:{row['token']}:{index}", state[index], now,
                       {"kind": "result", "target": "録画" if index == 0 else "変換", "name": row["name"],
                        "notify_initial": True}, settings=settings)


# --- Phase C2: morning summary and conflict confirmation ------------------------------------------

MORNING_LIMIT = 10  # Discord allows 25 buttons; keep the message short and link to the Web UI beyond this.
CANCELLABLE = "reserved"


def broadcast_day_end(day):
    """Late-night programmes belong to the previous broadcast day: it ends at 05:00 the next morning."""
    return (day + timedelta(days=1)).replace(hour=5, minute=0, second=0, microsecond=0)


def morning_items(ledger, now_ms, until_ms, external=()):
    """Reserved recordings in [now, until), earliest first. Only ARMs-owned entries can be cancelled here."""
    owned = {row["reserve_id"] for row in ledger if row.get("reserve_id")}
    items = []
    for row in ledger:
        if row["state"] != CANCELLABLE or not now_ms <= row.get("start_ms", 0) < until_ms:
            continue
        identity = row.get("identity") or {}
        items.append({"name": row["name"], "title": identity.get("title") or row["name"],
                      "episode": identity.get("episode"), "channel": row.get("channel"),
                      "start": row["start_ms"], "reserve_id": row.get("reserve_id"), "token": row["token"],
                      "cancellable": row.get("reserve_id") is not None})
    for row in external:
        if row["reserve_id"] not in owned and now_ms <= row["start"] < until_ms:
            items.append({"name": row.get("name"), "title": row.get("name"), "episode": None,
                          "channel": row.get("channel"), "start": row["start"], "reserve_id": row["reserve_id"],
                          "token": None, "cancellable": False})
    return sorted(items, key=lambda item: (item["start"], item["name"] or ""))


def materialize_morning(db, due, items, status, now, settings, web_url=None):
    """Queue at most one summary per date. Re-running (or changing the time) the same day sends nothing new."""
    if not items and not settings.get("DISCORD_MORNING_EMPTY"):
        return None
    stamp = status.get("sync")
    payload = {"date": due.date().isoformat(), "total": len(items), "shown": min(len(items), MORNING_LIMIT),
               "items": items[:MORNING_LIMIT], "web_url": web_url, "fresh": bool(status.get("fresh")),
               "sync": stamp, "until": broadcast_day_end(due.replace(hour=0, minute=0, second=0, microsecond=0)).isoformat()}
    return enqueue(db, f"morning:{due.date()}", "morning", payload, now)


def conflict_key(first, second):
    return f"{min(first, second)}:{max(first, second)}"


def start_ms(row):
    return int(datetime.fromisoformat(row["start_at"]).timestamp() * 1000)


def conflict_side(row, program_id, role, alternatives, fallback=None, fallback_id=None):
    identity = row.get("identity") or {}
    side = {"program_id": program_id, "title": identity.get("title") or row.get("name"),
            "episode": identity.get("episode"), "channel": row.get("channel"),
            "start": start_ms(row), "role": role, "alternatives": alternatives}
    if fallback:
        side["fallback"] = {"program_id": fallback_id, "start": start_ms(fallback), "channel": fallback.get("channel")}
    return side


def materialize_conflicts(db, report, rows, policy, now, settings):
    """Queue one question per conflicting pair, never again for the same pair.

    ``rows`` maps program id -> latest assessment. Pairs with an answer, a started broadcast, or a
    reservation already made are skipped. Nothing here alters the automatic judgement.
    """
    if not notification_enabled(settings, "conflict", {}):
        return []
    answered = set(policy.get("conflicts") or {})  # per pair: an answer to A-B says nothing about A-C
    horizon = (now + int(settings.get("AUTO_HORIZON_HOURS", 24)) * 3600) * 1000
    queued = []
    for pair in (report.get("simulation") or {}).get("contentions", ()):
        displaced, keeper = rows.get(pair["displaced"]), rows.get(pair["keeper"])
        key = conflict_key(pair["displaced"], pair["keeper"])
        if not displaced or not keeper or key in answered:
            continue
        sides = [conflict_side(displaced, pair["displaced"], "displaced", pair["displaced_alternatives"],
                               rows.get(pair.get("fallback")), pair.get("fallback")),
                 conflict_side(keeper, pair["keeper"], "keeper", pair["keeper_alternatives"])]
        sides.sort(key=lambda side: (side["start"], side["program_id"]))
        if sides[0]["start"] <= now * 1000 or min(side["start"] for side in sides) > horizon:
            continue
        payload = {"key": key, "outcome": pair["outcome"], "a": sides[0], "b": sides[1],
                   "expires": max(side["start"] for side in sides) // 1000}
        queued.append(enqueue(db, f"conflict:{key}", "conflict", payload, now))
    return queued

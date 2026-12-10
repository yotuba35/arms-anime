"""Opt-in internal management routes used by the Discord service."""
import hashlib
import json
import secrets
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .admin_api import response
from .admin_engine import Command, Engine, Input, audit, config_view
from .booking import entries
from .config import OVERRIDES, setting
from .discord_routes import configured_routes
from .discord_vocab import policy_text
from .notices import (ACTIONS, acknowledge, airing_timestamp, discard_disabled_notices, enqueue, lease, materialize_premieres, materialize_status, report_due,
                      season_rows, storage_status)
from .operation import utc_ms
from .policy import load
from .preferences import load_catalog
from .recording_state import axes
from .safety import limits, observe
from .sources import JST, SourceError
from .service import scan_lock
from .store import connect, encode

router = APIRouter(prefix="/internal/discord", include_in_schema=False)
Snowflake = Annotated[str, Field(pattern=r"^[0-9]{1,22}$")]
COMMANDS = {
    "today": "本日の録画", "season": "今期の新作", "schedule": "録画予定", "status": "システム状態",
    "storage": "NAS容量", "new": "未回答の新作", "favorite": "お気に入り", "queue": "エンコードキュー",
    "help": "操作一覧", "pause": "自動録画の一時停止", "resume": "自動録画の再開",
}


class Destination(Input):
    guild: Snowflake
    channel: Snowflake


class Actor(Destination):
    user: Snowflake


class Query(Actor):
    command: Literal["today", "season", "schedule", "status", "storage", "new", "favorite", "queue", "help"]
    page: int = Field(ge=0, le=1000, default=0)
    snapshot: str | None = Field(default=None, max_length=64)


class Choice(Actor):
    action: Literal["series", "priority", "first", "ignore", "later"]
    interaction: Snowflake
    notice: str = Field(pattern=r"^[a-f0-9]{24}$")


class AutoControl(Actor):
    action: Literal["pause", "resume"]
    interaction: Snowflake
    revision: int = Field(ge=0)


class Receipt(Destination):
    id: str = Field(pattern=r"^[a-f0-9]{24}$")
    lease: str = Field(pattern=r"^[a-f0-9]{32}$")
    state: Literal["sent", "retry", "check", "manual"]
    message: Snowflake | None = None


class TestNotice(Actor):
    interaction: Snowflake
    variant: Literal["ping", "daily"]


def permitted(request, target, role="command"):
    management = getattr(request.app.state, "management", None)
    path = setting("DISCORD_API_SECRET_FILE")
    if not management or not path:
        raise HTTPException(404)
    try:
        secret = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        raise HTTPException(503) from None
    header = request.headers.get("authorization", "").removeprefix("Bearer ")
    if (not request.headers.get("authorization", "").startswith("Bearer ") or len(secret) < 32 or
            not secrets.compare_digest(header.encode(), secret.encode())):
        raise HTTPException(403)
    try:
        routes = configured_routes()
    except ValueError:
        raise HTTPException(503) from None
    channels = {"command": routes.command_channels, "choice": routes.choice_channels,
                "poll": {routes.poll_channel}, "receipt": routes.delivery_channels, "test": {routes.test}}[role]
    if not routes.permits(target.guild, target.channel, getattr(target, "user", None), channels):
        raise HTTPException(403)
    return management[0], routes


def report_from(db):
    run, raw = db.execute("SELECT id,report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone() or (None, "{}")
    return run, json.loads(raw)


def current_status(engine, policy, report, now):
    settings = config_view(policy)
    override = OVERRIDES.set(policy["settings"])
    try:
        budget = limits()
        monitor = observe(budget, now * 1000)
    finally:
        OVERRIDES.reset(override)
    auto = settings["MODE"] == "auto" and setting("ENABLE_AUTO") == "1"
    stopped = (engine.root / "STOP_BOOKING").exists()
    storage = storage_status(report, monitor, budget, settings)
    reason = ("emergency_stop" if stopped else "auto_disabled" if not auto else monitor["reason"]
              or ("storage_low" if storage["status"] == "danger" else None)
              or ("discord_paused" if settings["DISCORD_PAUSED"] else None))
    sync = report.get("generated_at")
    fresh = bool(sync and 0 <= now - datetime.fromisoformat(sync).timestamp() <= int(settings["SCAN_INTERVAL"]) * 2 + 120)
    return {"storage": storage, "fresh": fresh, "safety": {"auto": auto and not stopped and not settings["DISCORD_PAUSED"], "reason": reason, "monitor": monitor},
            "sync": sync}


def booked(db):
    return [row | dict(zip(("recording_state", "encoding_state"), axes(row))) for row in entries(db)]


def history(db, day, next_day, *, by_end=False):
    anchor = "COALESCE(json_extract(metadata,'$.endAt'),json_extract(metadata,'$.startAt'))" if by_end else "json_extract(metadata,'$.startAt')"
    # Use current EPGStation inventory including recordings not created by ARMs.
    return [row for (raw,) in db.execute(
        f"SELECT metadata FROM recording_history WHERE {anchor}>=? AND {anchor}<? ORDER BY {anchor}",
        (day, next_day))
            if (row := json.loads(raw))]


def ended_history(db, day, next_day, ledger, *, by_end=False):
    states = {row.get("recorded_id"): row for row in ledger if row.get("recorded_id")}
    records = history(db, day, next_day, by_end=by_end)
    seen = {row["id"] for row in records}
    items = []
    for row in records:
        state = states.get(row["id"], {})
        items.append({"name": row.get("name"), "channel": row.get("channel"), "start": row["startAt"],
                      "record": state.get("recording_state") or row.get("recording_state") or row.get("status"),
                      "encode": state.get("encoding_state") or row.get("encoding_state"),
                      "episode": row.get("identity", {}).get("episode")})
    for row in ledger:
        anchor = (row.get("end_ms") if by_end else None) or row.get("start_ms", 0)
        if (row.get("recorded_id") not in seen and day <= anchor < next_day and
                row["recording_state"] in {"success", "failed", "corrupt", "recording", "review"}):
            items.append({"name": row["name"], "channel": row.get("channel"), "start": row["start_ms"],
                          "record": row["recording_state"], "encode": row["encoding_state"],
                          "episode": row.get("identity", {}).get("episode")})
    return sorted(items, key=lambda row: row["start"])


def schedule(ledger, now, until=None, external=()):
    owned = {row["reserve_id"] for row in ledger if row.get("reserve_id")}
    rows = [row for row in external if row["reserve_id"] not in owned and now <= row["start"] and
            (until is None or row["start"] < until)]
    return sorted(rows + owned_schedule(ledger, now, until), key=lambda row: row["start"])


def owned_schedule(ledger, now, until=None):
    return [{"name": row["name"], "channel": row.get("channel"), "start": row["start_ms"]}
            for row in sorted(ledger, key=lambda item: item.get("start_ms", 0)) if row["state"] == "reserved"
            and now <= row.get("start_ms", 0) and (until is None or row["start_ms"] < until)]


@router.post("/query")
def query(request: Request, cmd: Query):
    engine, _ = permitted(request, cmd)
    now = utc_ms() // 1000
    with connect(engine.path, readonly=True) as db, db:
        db.execute("BEGIN")
        revision, policy = load(db)
        run, report = report_from(db)
        catalog = load_catalog(db)
        status = current_status(engine, policy, report, now)
        if cmd.command in {"season", "new"}:
            rows = season_rows(db, now, catalog, policy, current=cmd.command == "season")
            if cmd.command == "new":
                rows = [row for row in rows if row["state"] == "unanswered" and
                        (airing_timestamp(row) or int(datetime.fromisoformat(row["release_month"]).timestamp()) + 31 * 86400)
                        >= now - 7 * 86400]
        elif cmd.command == "today":
            day = datetime.fromtimestamp(now, JST).replace(hour=0, minute=0, second=0, microsecond=0)
            rows = ended_history(db, int(day.timestamp() * 1000), int((day + timedelta(days=1)).timestamp() * 1000), booked(db))
        elif cmd.command == "schedule":
            rows = schedule(booked(db), now * 1000, external=report.get("upcoming_reservations", ()))
        elif cmd.command == "favorite":
            rows = [{"title": row["title"]} for row in catalog["works"].values() if row["policy"] == "favorite"]
        else:
            rows = []
    # Detect list changes instead of silently skipping or repeating items between pages.
    snapshot = hashlib.sha256(json.dumps([run, revision, rows], sort_keys=True).encode()).hexdigest()
    if cmd.snapshot and not secrets.compare_digest(cmd.snapshot.encode(), snapshot.encode()):
        raise HTTPException(409, "一覧が更新されました。最初のページを開き直してください。")
    size = 6
    return response({"label": COMMANDS[cmd.command], "page": cmd.page, "more": len(rows) > (cmd.page + 1) * size,
                     "snapshot": snapshot, "revision": revision, "rows": rows[cmd.page * size:(cmd.page + 1) * size],
                     "status": status, "help": COMMANDS if cmd.command == "help" else {}})


@router.post("/autocontrol")
def autocontrol(request: Request, cmd: AutoControl):
    engine, _ = permitted(request, cmd)
    now = utc_ms() // 1000
    try:
        with scan_lock(engine.root), connect(engine.path) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM discord_actions WHERE id=?", (cmd.interaction,)).fetchone():
                return response({"status": "already_applied"})
            revision, policy = load(db)
            if revision != cmd.revision:
                raise HTTPException(409, "運用設定が更新されています。")
            _, report = report_from(db)
            status = current_status(engine, policy, report, now)
            reason = status["safety"]["reason"]
            if (reason in {"emergency_stop", "auto_disabled"} or
                    (cmd.action == "resume" and (not status["fresh"] or reason not in {None, "discord_paused"}))):
                raise HTTPException(409, "現在の安全状態ではこの操作を実行できません。")
            policy["settings"]["DISCORD_PAUSED"] = cmd.action == "pause"
            db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
            audit(db, "discord_" + cmd.action, {"revision": revision + 1, "actor": cmd.user})
            db.execute("INSERT INTO discord_actions VALUES (?,?)", (cmd.interaction, now))
    except SourceError:
        raise HTTPException(409, "同期中です。少し待って再試行してください。") from None
    return response({"status": "applied"})


@router.post("/choice")
def choice(request: Request, cmd: Choice):
    engine, _ = permitted(request, cmd, "choice")
    now = utc_ms() // 1000
    try:
        with scan_lock(engine.root), connect(engine.path) as db, db:
            db.execute("BEGIN IMMEDIATE")
            revision, policy = load(db)
            row = db.execute("SELECT payload FROM notification_outbox WHERE id=? AND state='sent' "
                             "AND kind IN ('premiere','reminder','continuation')", (cmd.notice,)).fetchone()
            destination = db.execute("SELECT guild,channel FROM notification_destinations WHERE id=?",
                                     (cmd.notice,)).fetchone()
            if destination and destination != (cmd.guild, cmd.channel):
                raise HTTPException(403)
            data = json.loads(row[0]) if row else {}
            if not row:
                raise HTTPException(409, "送信済みの新作通知が見つかりません。Webの作品ライブラリで方針を設定してください。")
            if db.execute("SELECT 1 FROM discord_actions WHERE id=?", (cmd.interaction,)).fetchone():
                return response({"status": "already_applied", "title": data["title"], "action": cmd.action})
            if data.get("expires", 0) <= now:
                raise HTTPException(409, "通知の有効期限が過ぎたため保存できません。Webの作品ライブラリで方針を設定してください。")
            catalog = load_catalog(db)
            fresh = next((row for row in season_rows(db, now, catalog, policy, current=False) if row["id"] == data["id"]), None)
            if not fresh or fresh["work"] != data["work"]:
                raise HTTPException(409, "作品の識別情報が変わったため保存できません。Webの作品ライブラリで作品を確認してください。")
            entry = catalog["works"].get(fresh["work"], {})
            desired = ACTIONS.get(cmd.action)
            same = desired is not None and (entry.get("policy"), entry.get("scope")) == desired
            if cmd.action == "series":
                series = entry.get("series")
                same = same and (not series or catalog["series"][series]["policy"] in {"favorite", "priority", "record"})
            if same:
                db.execute("INSERT INTO discord_actions VALUES (?,?)", (cmd.interaction, now))
                return response({"status": "already_applied", "title": fresh["title"], "action": cmd.action})
            # Compare only this work, including inherited preferences. Unrelated settings
            # revisions must not invalidate every already-delivered notification.
            if (fresh["generation"] != data["generation"] or any(
                    fresh.get(key) != data.get(key) for key in ("policy", "scope", "policy_source"))):
                raise HTTPException(409, f"現在の方針は「{policy_text(fresh)}」です。通知後に変更されたため上書きしません。Webの作品ライブラリで確認・変更してください。")
            if cmd.action == "later":
                inserted = db.execute("INSERT OR IGNORE INTO premiere_deferrals VALUES (?,?)", (data["id"], now))
                if inserted.rowcount:
                    audit(db, "discord_later", {"work": fresh["work"], "actor": cmd.user})
            else:
                preference, scope = ACTIONS[cmd.action]
                edit = Command(operation="preference", revision=revision, work=data["work"], preference=preference, scope=scope)
                engine.apply(db, policy, edit)
                if cmd.action == "series":
                    series = catalog["works"].get(fresh["work"], {}).get("series")
                    if series and catalog["series"][series]["policy"] not in {"favorite", "priority", "record"}:
                        series_edit = Command(operation="series", revision=revision, work=fresh["work"],
                                              target=series, preference="record")
                        engine.apply(db, policy, series_edit)
                Engine.persist(db, edit, revision, policy)
                audit(db, "discord_preference", {"work": fresh["work"], "actor": cmd.user, "preference": preference})
            db.execute("INSERT INTO discord_actions VALUES (?,?)", (cmd.interaction, now))
    except SourceError:
        raise HTTPException(409, "同期中です。少し待って再試行してください。") from None
    return response({"status": "applied", "title": fresh["title"], "action": cmd.action})


@router.post("/lease")
def next_item(request: Request, cmd: Destination):
    engine, routes = permitted(request, cmd, "poll")
    now = utc_ms() // 1000
    with connect(engine.path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        revision, policy = load(db)
        settings = config_view(policy)
        _, report = report_from(db)
        status = current_status(engine, policy, report, now)
        # Unsent work notices are refreshed or revoked if preferences changed since detection.
        recent = season_rows(db, now, load_catalog(db), policy, current=False)
        current = {row["id"]: row for row in recent}
        for identifier, kind, raw in db.execute("SELECT id,kind,payload FROM notification_outbox "
                                         "WHERE kind IN ('premiere','reminder') AND state='pending'").fetchall():
            notice = json.loads(raw)
            candidate = current.get(notice["id"])
            if (not candidate or candidate["state"] != "unanswered" or
                    (kind == "reminder" and not settings["SEASON_REMINDER"]) or
                    (airing_timestamp(candidate) or now + 1) <= now):
                db.execute("UPDATE notification_outbox SET state='obsolete' WHERE id=?", (identifier,))
            else:
                updated = candidate | {"revision": revision, "expires": notice["expires"]}
                db.execute("UPDATE notification_outbox SET payload=? WHERE id=?", (json.dumps(updated), identifier))
        if status["fresh"]:
            materialize_premieres(db, recent, now, settings, revision)
        ledger = booked(db)
        materialize_status(db, report, status, ledger, now, settings)
        daily_allowed = settings["DISCORD_DAILY_ENABLED"] and setting("DISCORD_ALLOW_DAILY") == "1"
        if not daily_allowed:
            db.execute("UPDATE notification_outbox SET state='obsolete' WHERE kind='daily' AND state='pending'")
        daily = report_due(settings, now) if daily_allowed else None
        if daily:
            day = daily.replace(hour=0, minute=0, second=0, microsecond=0)
            tomorrow = day + timedelta(days=1)
            following = tomorrow + timedelta(days=1)
            hour, minute = map(int, settings["DISCORD_DAILY_TIME"].split(":"))
            cutoff = day.replace(hour=hour, minute=minute)
            previous = cutoff - timedelta(days=1)
            items = ended_history(db, int(previous.timestamp() * 1000), int(cutoff.timestamp() * 1000),
                                  ledger, by_end=True)
            upcoming = schedule(ledger, int(tomorrow.timestamp() * 1000), int(following.timestamp() * 1000), report.get("upcoming_reservations", ()))
            enqueue(db, f"daily:{daily.date()}", "daily", {"date": daily.date().isoformat(),
                    "recordings": items, "upcoming": upcoming, "health": status, "duplicate": report.get("duplicate_avoidance"),
                    "storage_growth": report.get("storage_daily_growth_bytes"),
                    "record_counts": dict(Counter(row["record"] or "unknown" for row in items)),
                    "encode_counts": dict(Counter(row["encode"] or "unknown" for row in items))}, now)
        discard_disabled_notices(db, settings)
        item = lease(db, now)
        if item:
            destination = db.execute("SELECT guild,channel FROM notification_destinations WHERE id=?",
                                     (item["id"],)).fetchone()
            if destination is None:
                destination = routes.guild, routes.channel_for(item["kind"])
                if destination[1]:
                    db.execute("INSERT INTO notification_destinations VALUES (?,?,?)", (item["id"], *destination))
            if not routes.permits(*destination, None, routes.delivery_channels):
                acknowledge(db, item["id"], item["lease"], "manual", now)
                item = None
            else:
                item["destination"] = dict(zip(("guild", "channel"), destination))
        return response({"item": item})



@router.post("/receipt")
def receipt(request: Request, cmd: Receipt):
    engine, _ = permitted(request, cmd, "receipt")
    if cmd.state == "sent" and not cmd.message:
        raise HTTPException(422)
    with connect(engine.path) as db, db:
        destination = db.execute("SELECT guild,channel FROM notification_destinations WHERE id=?", (cmd.id,)).fetchone()
        if destination != (cmd.guild, cmd.channel):
            raise HTTPException(403)
        if not acknowledge(db, cmd.id, cmd.lease, cmd.state, utc_ms() // 1000, cmd.message):
            raise HTTPException(409)
    return response({"status": "accepted"})


@router.post("/test-notice")
def test_notice(request: Request, cmd: TestNotice):
    engine, routes = permitted(request, cmd, "test")
    if not routes.test_only or setting("DISCORD_ALLOW_TEST") != "1":
        raise HTTPException(403)
    now = utc_ms() // 1000
    with connect(engine.path) as db, db:
        event = enqueue(db, f"test:{cmd.interaction}", "test_daily" if cmd.variant == "daily" else "test", {
            "date": datetime.fromtimestamp(now, JST).date().isoformat(),
            "recordings": [{"name": "月灯り郵便航路", "channel": "架空放送", "episode": "1"}],
            "upcoming": [], "health": {"storage": {"free": 800 * 10**9}, "safety": {"reason": None}},
            "duplicate": 1, "storage_growth": 3 * 10**9, "record_counts": {"success": 1},
            "encode_counts": {"success": 1}}, now)
        audit(db, "discord_test_notice", {"actor": cmd.user, "kind": cmd.variant})
    return response({"id": event}, status=202)

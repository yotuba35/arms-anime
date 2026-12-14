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
from .booking import entries, update_entry
from .capacity import discard_superseded
from .config import OVERRIDES, setting
from .discord_routes import configured_routes
from .discord_vocab import policy_text
from .notices import (ACTIONS, acknowledge, airing_timestamp, broadcast_day_end, conflict_key, discard_disabled_notices, enqueue, lease,
                      materialize_conflicts, materialize_morning, materialize_premieres, materialize_status, morning_items,
                      report_due, season_rows, storage_status)
from .operation import utc_ms
from .identity import serialized_work_id
from .policy import episode_key, load
from .preferences import load_catalog
from .merge import project_rows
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


class Cancel(Actor):
    interaction: Snowflake
    notice: str = Field(pattern=r"^[a-f0-9]{24}$")
    index: int = Field(ge=0, lt=25)


class ConflictAnswer(Actor):
    interaction: Snowflake
    notice: str = Field(pattern=r"^[a-f0-9]{24}$")
    answer: Literal["a", "b", "both"]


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
    channels = {"command": routes.command_channels, "choice": routes.choice_channels, "cancel": routes.cancel_channels,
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
    _, policy = load(db)
    rows = [row | dict(zip(("recording_state", "encoding_state"), axes(row))) for row in entries(db)]
    return project_rows(rows, policy, load_catalog(db))


def history(db, day, next_day, *, by_end=False):
    anchor = "COALESCE(json_extract(metadata,'$.endAt'),json_extract(metadata,'$.startAt'))" if by_end else "json_extract(metadata,'$.startAt')"
    # Use current EPGStation inventory including recordings not created by ARMs.
    return [row for (raw,) in db.execute(
        f"SELECT metadata FROM recording_history WHERE {anchor}>=? AND {anchor}<? ORDER BY {anchor}",
        (day, next_day))
            if (row := json.loads(raw))]


def ended_history(db, day, next_day, ledger, *, by_end=False):
    states = {row.get("recorded_id"): row for row in ledger if row.get("recorded_id")}
    _, policy = load(db)
    records = project_rows(history(db, day, next_day, by_end=by_end), policy, load_catalog(db))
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


def daily_allowed_morning(settings):
    return bool(settings["DISCORD_MORNING_ENABLED"]) and setting("DISCORD_ALLOW_DAILY") == "1"


def refresh_conflicts(db, run, report, policy, settings, status, now):
    """Queue new conflict questions, and withdraw unsent ones that are answered, stale or switched off."""
    pairs = (report.get("simulation") or {}).get("contentions", ())
    wanted = sorted({pid for pair in pairs for pid in (pair["displaced"], pair["keeper"], pair.get("fallback")) if pid})
    # Read only the broadcasts being asked about; this runs on every 20 s poll.
    rows = {pid: json.loads(raw) for pid, raw in db.execute(
        f"SELECT program_id,assessment FROM broadcasts WHERE run_id=? AND program_id IN ({','.join('?' * len(wanted))})",
        (run, *wanted))} if run and wanted else {}
    projected = project_rows(list(rows.values()), policy, load_catalog(db))
    rows = {row["program_id"]: row for row in projected}
    live = {conflict_key(pair["displaced"], pair["keeper"]) for pair in pairs}
    answered = set(policy.get("conflicts") or {})
    for identifier, raw in db.execute("SELECT id,payload FROM notification_outbox "
                                      "WHERE kind='conflict' AND state='pending'").fetchall():
        notice = json.loads(raw)
        gone = status["fresh"] and notice["key"] not in live
        if (notice["key"] in answered or notice["a"]["start"] <= now * 1000 or gone
                or not settings["DISCORD_NOTIFY_CONFLICT"]):
            db.execute("UPDATE notification_outbox SET state='obsolete' WHERE id=?", (identifier,))
    if status["fresh"]:
        materialize_conflicts(db, report, rows, policy, now, settings)


CANCEL_REASONS = (
    ("emergency stop", "新規予約が停止されていないため"),
    ("owned scheduled state", "ARMsの予約済み状態ではないため"),
    ("unsupported EPGStation", "EPGStationのバージョンが未対応のため"),
    ("ownership", "EPGStation上で予約の所有を確認できないため"),
    ("30 minutes", "放送開始まで30分未満、または放送時刻が変わったため"),
    ("recording has begun", "録画が始まっているか、取消可能な時間を過ぎたため"),
)


def cancel_reason(error):
    text = str(error)
    if any("\u3040" <= char <= "\u9fff" for char in text):
        return text[:200]
    return next((label for key, label in CANCEL_REASONS if key in text), "EPGStationに接続できないか、取消の条件を満たさないため")


def sent_notice(db, cmd, kind):
    row = db.execute("SELECT payload FROM notification_outbox WHERE id=? AND state='sent' AND kind=?",
                     (cmd.notice, kind)).fetchone()
    destination = db.execute("SELECT guild,channel FROM notification_destinations WHERE id=?", (cmd.notice,)).fetchone()
    if destination and destination != (cmd.guild, cmd.channel):
        raise HTTPException(403)
    if not row:
        raise HTTPException(409, "送信済みの通知が見つかりません。Webの録画管理で確認してください。")
    return json.loads(row[0])


def ledger_entry(db, token):
    return next((row for row in entries(db) if row["token"] == token), None)


@router.post("/cancel")
def cancel(request: Request, cmd: Cancel):
    """Exclude the episode, then cancel through the existing guarded path. Never writes a reservation."""
    engine, _ = permitted(request, cmd, "cancel")
    now = utc_ms() // 1000
    reason = None
    try:
        with scan_lock(engine.root):
            with connect(engine.path) as db, db:
                db.execute("BEGIN IMMEDIATE")
                revision, policy = load(db)
                data = sent_notice(db, cmd, "morning")
                if cmd.index >= len(data["items"]):
                    raise HTTPException(409, "この予定は通知に含まれていません。Webの録画管理で確認してください。")
                item = data["items"][cmd.index]
                entry = ledger_entry(db, item["token"]) if item.get("token") else None
                if not item.get("cancellable") or not entry or entry.get("reserve_id") != item["reserve_id"]:
                    raise HTTPException(409, "ARMsが作成した予約ではないため、Discordからは取り消せません。EPGStationまたはWebの録画管理で確認してください。")
                if entry["state"] not in {"reserved", "cancelling", "cancelled", "cancel_uncertain"}:
                    raise HTTPException(409, "この予約はすでに録画が始まっているか、状態が変わっています。Webの録画管理で確認してください。")
                if entry["state"] == "reserved" and entry.get("start_ms", 0) <= now * 1000:
                    raise HTTPException(409, "放送開始時刻を過ぎているため取り消せません。")
                identity = entry.get("identity") or {}
                work = serialized_work_id(identity)
                work = policy["aliases"].get(work, work)
                excluded = bool(work and identity.get("episode") and identity.get("confidence") != "low" and not identity.get("bundled"))
                signature = episode_key(work, identity.get("season") or "", identity.get("episode")) if excluded else None
                recorded = db.execute("SELECT 1 FROM discord_actions WHERE id=?", (cmd.interaction,)).fetchone()
                changed = False
                if not recorded and excluded and policy["episodes"].get(signature) is not False:
                    policy["episodes"][signature] = False
                    db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
                    audit(db, "discord_cancel_policy", {"revision": revision + 1, "actor": cmd.user, "work": work,
                                                        "episode": identity.get("episode")})
                    changed = True
                if not recorded:
                    db.execute("INSERT INTO discord_actions VALUES (?,?)", (cmd.interaction, now))
            if entry["state"] == "reserved":
                with connect(engine.path) as db:
                    _, policy = load(db)
                    try:
                        engine.cancel_reservation(db, policy, entry["reserve_id"])
                    except SourceError as error:
                        reason = cancel_reason(error)
            with connect(engine.path) as db, db:
                state = (ledger_entry(db, entry["token"]) or {}).get("state")
                changed = changed or (entry["state"] == "reserved" and state in {"cancelled", "cancelling"})
                if reason is not None and state == "reserved":
                    audit(db, "discord_cancel_refused", {"actor": cmd.user, "reserve_id": entry["reserve_id"], "reason": reason})
    except SourceError:
        raise HTTPException(409, "同期中です。少し待って再試行してください。") from None
    return response({"status": "applied" if changed else "already_applied", "title": item["title"],
                     "episode": item.get("episode"), "policy": "excluded" if excluded else "unchanged",
                     "reservation": {"cancelled": "cancelled", "cancelling": "cancelled",
                                     "cancel_uncertain": "uncertain"}.get(state, "remaining"), "reason": reason})


STARTED = {"submitting", "uncertain", "recording", "recorded", "encoding", "completed", "review"}
REBOOK_MARGIN_MS = 3_600_000  # keep a fallback booking unless its first airing is at least an hour away


def reserved_at(ledger, program_id):
    return next((row for row in ledger if program_id and row.get("program_id") == program_id
                 and row["state"] == "reserved" and row.get("reserve_id") is not None), None)


def give_up_reservation(engine, entry, reason):
    """Cancel through the one guarded path. Marks the entry so that other airings of the episode stay open."""
    hold = {"title": entry["name"], "role": reason, "result": "remaining", "reason": None}
    with connect(engine.path) as db:
        _, policy = load(db)
        try:
            done = engine.cancel_reservation(db, policy, entry["reserve_id"])
        except SourceError as error:
            hold["reason"] = cancel_reason(error)
            return hold, False
        with db:
            if done["state"] == "cancelled":
                update_entry(db, done, utc_ms(), reason="conflict_choice_yielded", conflict_yielded=True)
    hold["result"] = "cancelled" if done["state"] == "cancelled" else "uncertain"
    return hold, done["state"] == "cancelled"


@router.post("/conflict")
def conflict_answer(request: Request, cmd: ConflictAnswer):
    """Save the answer as a policy; the next judgement reads it.

    Automatic booking normally reserves the winning side before this question is even delivered, so an
    answer is accepted while reservations exist. A reservation is only given up through the guarded
    cancellation path (new bookings stopped, host allows it, at least 30 minutes ahead, ARMs-owned).
    """
    engine, _ = permitted(request, cmd, "choice")
    now = utc_ms() // 1000
    try:
        with scan_lock(engine.root):
            with connect(engine.path) as db, db:
                db.execute("BEGIN IMMEDIATE")
                revision, policy = load(db)
                data = sent_notice(db, cmd, "conflict")
                sides = data["a"], data["b"]
                title = {"a": sides[0]["title"], "b": sides[1]["title"]}
                if now * 1000 >= sides[0]["start"]:
                    raise HTTPException(409, "どちらかの放送が始まっているため、この確認には回答できません。")
                if cmd.answer == "both" and not all(side["alternatives"] for side in sides):
                    raise HTTPException(409, "代替の放送枠がない作品があるため「両方代替枠で」は選べません。AまたはBを優先してください。")
                yielding = [side for key, side in zip("ab", sides) if cmd.answer == "both" or cmd.answer != key]
                ledger = entries(db)
                if any(row.get("program_id") == side["program_id"] and row["state"] in STARTED
                       for side in yielding for row in ledger):
                    raise HTTPException(409, "譲る側の録画はすでに始まっているか完了しているため、回答を反映できません。Webの録画管理で確認してください。")
                known = db.execute("SELECT 1 FROM discord_actions WHERE id=?", (cmd.interaction,)).fetchone()
                current = (policy.get("conflicts") or {}).get(data["key"])
                changed = not current or current["choice"] != cmd.answer
                if changed:
                    conflicts = {key: value for key, value in (policy.get("conflicts") or {}).items() if value.get("until", 0) > now}
                    conflicts[data["key"]] = {"a": sides[0]["program_id"], "b": sides[1]["program_id"], "choice": cmd.answer,
                                              "until": max(side["start"] for side in sides) // 1000 + 86400, "at": now}
                    policy["conflicts"] = conflicts
                    db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
                    audit(db, "discord_conflict", {"revision": revision + 1, "actor": cmd.user, "key": data["key"], "answer": cmd.answer})
                if not known:
                    db.execute("INSERT INTO discord_actions VALUES (?,?)", (cmd.interaction, now))
            # Existing reservations that stand in the way of the answer.
            plan = [(reserved_at(ledger, side["program_id"]), "contested") for side in yielding]
            if cmd.answer != "both":
                favored = next(side for key, side in zip("ab", sides) if key == cmd.answer)
                fallback = favored.get("fallback") or {}
                if (favored.get("role") == "displaced" and fallback.get("program_id")
                        and favored["start"] - now * 1000 >= REBOOK_MARGIN_MS):
                    plan.append((reserved_at(ledger, fallback["program_id"]), "fallback"))
            holds, ok = [], True
            for entry, reason in plan:
                if not entry:
                    continue
                if not ok:
                    holds.append({"title": entry["name"], "role": reason, "result": "remaining", "reason": "先に取り消す予約が取り消せなかったため"})
                    continue
                hold, ok = give_up_reservation(engine, entry, reason)
                holds.append(hold)
                changed = changed or ok
            if any(hold["result"] != "cancelled" for hold in holds):
                with connect(engine.path) as db, db:
                    audit(db, "discord_conflict_reservation_kept", {"actor": cmd.user, "key": data["key"], "holds": holds})
    except SourceError:
        raise HTTPException(409, "同期中です。少し待って再試行してください。") from None
    return response({"status": "applied" if changed else "already_applied", "answer": cmd.answer, "titles": title, "holds": holds})


@router.post("/lease")
def next_item(request: Request, cmd: Destination):
    engine, routes = permitted(request, cmd, "poll")
    now = utc_ms() // 1000
    with connect(engine.path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        revision, policy = load(db)
        settings = config_view(policy)
        run, report = report_from(db)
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
        morning_due = report_due(settings, now, "DISCORD_MORNING", "07:00") if daily_allowed_morning(settings) else None
        if not daily_allowed_morning(settings):
            db.execute("UPDATE notification_outbox SET state='obsolete' WHERE kind='morning' AND state='pending'")
        if morning_due:
            day = morning_due.replace(hour=0, minute=0, second=0, microsecond=0)
            items = morning_items(ledger, int(morning_due.timestamp() * 1000), int(broadcast_day_end(day).timestamp() * 1000),
                                  report.get("upcoming_reservations", ()))
            materialize_morning(db, morning_due, items, status, now, settings, setting("WEB_URL"))
        refresh_conflicts(db, run, report, policy, settings, status, now)
        discard_disabled_notices(db, settings)
        discard_superseded(db)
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

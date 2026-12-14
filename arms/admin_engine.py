"""Management operations on the authoritative recorder database."""
import json
import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .booking import entries, update_entry
from .capacity import THRESHOLDS as CAPACITY_THRESHOLDS, view as capacity_view
from .config import OVERRIDES, VERSION, setting
from .identity import canonical_number, is_frame_title, key, serialized_work_id
from .notices import NOTIFICATION_DEFAULTS, season_rows, storage_status
from .operation import Runtime, cancel_future, stop, utc_ms
from .recording_state import axes, retry_allowed
from .safety import DEFAULTS as SAFETY_DEFAULTS, jst_date, limits, observe, usage
from .policy import episode_key, load
from .merge import project_rows, effective_policy, duplicate_candidates
from .preferences import load_catalog
from .program_content import summaries as program_summaries
from .recorded_library import OutcomeUnknown, delete_recorded, library as recorded_library
from .service import DEFAULT_EPG, DEFAULT_MIRAKURUN, scan_engine, scan_lock
from .sources import Epg, JST, SourceError
from .store import channel_policies, connect, encode
from .trial import slot_for

LOGGER = logging.getLogger(__name__)
FIELDS = {
    "EPG_URL": DEFAULT_EPG, "MIRAKURUN_URL": DEFAULT_MIRAKURUN, "SCAN_INTERVAL": 900,
    "ENCODE_PROFILE": "", "NAS": "", "NAS_EXPORT": "", "MIN_FREE_GIB": 20, "RETAIN_TS": True,
    "DUPLICATES": "balanced", "UNKNOWN_EPISODES": "review-auto", "RERUNS": "include",
    "DISCORD_PAUSED": False, "DISCORD_DAILY_ENABLED": False, "DISCORD_DAILY_TIME": "20:00",
    "DISCORD_MORNING_ENABLED": False, "DISCORD_MORNING_TIME": "07:00", "DISCORD_MORNING_EMPTY": False,
    "DISCORD_TIMEZONE": "Asia/Tokyo", "DISCORD_EXTERNAL_ALERTS": "",
    "SEASON_REMINDER": True, "STORAGE_WARNING_PERCENT": 20, "STORAGE_CAUTION_PERCENT": 30,
    **NOTIFICATION_DEFAULTS, **CAPACITY_THRESHOLDS,
    "NEW_ONLY": False, "CHANNEL_TYPES": ["GR", "BS", "CS"], "MODE": "dry-run", **SAFETY_DEFAULTS,
}
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
ProgramIDs = Annotated[list[Annotated[int, Field(gt=0)]], Field(min_length=1, max_length=100)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Settings(Input):
    EPG_URL: Text | None = None
    MIRAKURUN_URL: Text | None = None
    NAS: Annotated[str, Field(max_length=300)] | None = None
    NAS_EXPORT: Annotated[str, Field(max_length=300)] | None = None
    ENCODE_PROFILE: Annotated[str, Field(max_length=160)] | None = None
    SCAN_INTERVAL: Annotated[int, Field(ge=60, le=86400)] | None = None
    MIN_FREE_GIB: Annotated[int, Field(ge=1, le=100000)] | None = None
    AUTO_HORIZON_HOURS: Annotated[int, Field(ge=1, le=168)] | None = None
    AUTO_DAILY_COUNT: Annotated[int, Field(ge=1, le=1000)] | None = None
    AUTO_DAILY_MINUTES: Annotated[int, Field(ge=1, le=1440)] | None = None
    AUTO_DAILY_TS_GB: Annotated[int, Field(ge=1, le=100000)] | None = None
    AUTO_QUEUE_LIMIT: Annotated[int, Field(ge=1, le=1000)] | None = None
    AUTO_MIN_FREE_GB: Annotated[int, Field(ge=1, le=100000)] | None = None
    AUTO_MIN_FREE_PERCENT: Annotated[int, Field(ge=1, le=99)] | None = None
    DISCORD_NOTIFY_PREMIERES: bool | None = None
    DISCORD_NOTIFY_SUCCESS: bool | None = None
    DISCORD_NOTIFY_FAILURE: bool | None = None
    DISCORD_NOTIFY_STORAGE: bool | None = None
    DISCORD_NOTIFY_INCIDENT: bool | None = None
    DISCORD_NOTIFY_RECOVERY: bool | None = None
    DISCORD_NOTIFY_CONFLICT: bool | None = None
    DISCORD_NOTIFY_CAPACITY: bool | None = None
    CAPACITY_WARNING_PERCENT: Annotated[int, Field(ge=1, le=99)] | None = None
    CAPACITY_DANGER_PERCENT: Annotated[int, Field(ge=1, le=99)] | None = None
    DISCORD_DAILY_ENABLED: bool | None = None
    DISCORD_DAILY_TIME: Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")] | None = None
    DISCORD_MORNING_ENABLED: bool | None = None
    DISCORD_MORNING_TIME: Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")] | None = None
    DISCORD_MORNING_EMPTY: bool | None = None
    DISCORD_TIMEZONE: Text | None = None
    SEASON_REMINDER: bool | None = None
    STORAGE_WARNING_PERCENT: Annotated[int, Field(ge=1, le=99)] | None = None
    STORAGE_CAUTION_PERCENT: Annotated[int, Field(ge=1, le=99)] | None = None
    RETAIN_TS: bool | None = None
    DUPLICATES: Literal["balanced", "strict"] | None = None
    UNKNOWN_EPISODES: Literal["review-auto", "review", "allow"] | None = None
    RERUNS: Literal["include", "exclude"] | None = None
    NEW_ONLY: bool | None = None
    CHANNEL_TYPES: list[Literal["GR", "BS", "CS"]] | None = Field(default=None, min_length=1, max_length=3)


class Command(Input):
    operation: Literal["dry-run", "sync", "mode", "start", "stop", "settings", "channels",
                       "work", "episode", "correct", "merge", "unmerge", "split", "approve", "cancel", "retry", "mark-deleted",
                       "preference", "preferences", "series", "attribute", "classify"]
    revision: int = Field(ge=0)
    run: int | None = Field(default=None, gt=0)
    ids: ProgramIDs | None = None
    mode: Literal["dry-run", "trial", "auto"] | None = None
    settings: Settings | None = None
    reception: Literal["auto", "available", "unavailable", "unknown"] | None = None
    subscription: Literal["unknown", "subscribed", "unsubscribed"] | None = None
    viewing: Literal["unknown", "confirmed", "failed"] | None = None
    included: bool | None = None
    work: Text | None = None
    works: Annotated[list[Text], Field(min_length=1, max_length=100)] | None = None
    target: Text | None = None
    title: Text | None = None
    season: Text | None = None
    episode: Text | None = None
    subtitle: Text | None = None
    reuse: bool = False
    preference: Literal["favorite", "priority", "record", "automatic", "low", "exclude"] | None = None
    scope: Literal["all", "first"] | None = None
    kind: Literal["genre", "age"] | None = None
    evidence: Text | None = None
    interest: Literal["priority", "normal", "exclude"] | None = None


class Conflict(SourceError):
    pass


def require(value, message):
    if not value:
        raise SourceError(message)


def rows_for(db, run):
    if run != db.execute("SELECT max(id) FROM dry_runs").fetchone()[0]:
        raise Conflict("最新の同期結果を読み直してください")
    return {pid: json.loads(raw) for pid, raw in db.execute(
        "SELECT program_id, assessment FROM broadcasts WHERE run_id=?", (run,))}


def config_view(policy):
    values = {}
    for name, default in FIELDS.items():
        fallback = setting(name, default) if name not in {"MODE", "CHANNEL_TYPES", "STORAGE_WARNING_PERCENT", "STORAGE_CAUTION_PERCENT", *CAPACITY_THRESHOLDS} and not isinstance(default, bool) else default
        values[name] = fallback if name == "DISCORD_EXTERNAL_ALERTS" else policy["settings"].get(name, fallback)
    return values


def audit(db, action, detail):
    db.execute("INSERT INTO admin_audit(created,action,detail) VALUES (?,?,?)",
               (datetime.now(JST).isoformat(), action, encode(detail)))


def library_history(db, policy, records, known_works):
    by_recorded_id = {row["recorded_id"]: row for row in records if row.get("recorded_id") is not None}
    aliases = policy["aliases"]
    out = []
    for raw, in db.execute("SELECT metadata FROM recording_history"):
        row = json.loads(raw)
        identity = row.get("identity") or {}
        work = serialized_work_id(identity)
        work = aliases.get(work, work)
        owned = by_recorded_id.get(row.get("id"))
        if work not in known_works:
            if owned and row.get("programId") is not None and owned.get("program_id") == row["programId"]:
                booked = owned.get("identity") or {}
                booked_work = serialized_work_id(booked)
                if booked_work:
                    work = aliases.get(booked_work, booked_work)
                    identity = booked
            elif not (identity.get("title") and identity.get("confidence") in {"high", "medium"}):
                continue
        if not work:
            continue
        episode = identity.get("episode") if identity.get("confidence") in {"high", "medium"} and not (
            identity.get("episode_conflict") or identity.get("bundled")) else None
        out.append({"work": work, "title": identity.get("title") or row.get("name"),
                    "name": row.get("name"), "channel": row.get("channel"), "start": row.get("startAt"),
                    "episode": episode, "season": identity.get("season"), "subtitle": identity.get("subtitle"),
                    "status": row.get("recording_state") or row.get("status"), "encoding": row.get("encoding_state"),
                    "editable": work in known_works or owned is not None or identity.get("confidence") in {"high", "medium"}})
    return out


def require_catalog_works(db, policy, ids):
    catalog = {work for work, in db.execute(
        f"SELECT id FROM catalog_works WHERE id IN ({','.join('?' for _ in ids)})", ids)}
    missing = set(ids) - catalog
    if not missing:
        return
    sources = {work: policy["works"][work].get("title") for work in missing & policy["works"].keys()}
    if missing - sources.keys():
        sources.update({row["work"]: row["title"] for row in library_history(db, policy, entries(db), set())
                        if row["work"] in missing and row["editable"] and row["work"] not in sources})
    require(missing <= sources.keys(), "一覧を読み直して対象の作品を選び直してください")
    db.executemany("INSERT INTO catalog_works(id,title) VALUES (?,?)",
                   [(work, title or work) for work, title in sources.items()])


def validate_settings(values):
    for field in ("EPG_URL", "MIRAKURUN_URL", "NAS", "NAS_EXPORT"):
        if field not in values:
            continue
        base = setting(field, FIELDS[field])
        configured = setting(f"ADMIN_{field}_OPTIONS", "")
        allowed = {part.strip() for part in configured.split(",") if part.strip()} | {base}
        if field.startswith("NAS"):
            allowed.add("")
        require(values[field] in allowed, f"{field} はホストの許可リストから選択してください")
        if field.endswith("_URL"):
            url = httpx.URL(values[field])
            require(url.scheme in {"http", "https"} and url.host and not url.userinfo
                    and not url.query and not url.fragment, "接続先URLが無効です")


def upcoming_view(records, known, now, limit=60, days=14):
    """Display-only list of coming and running reservations (ARMs ledger plus the EPGStation reservations seen at the last sync)."""
    rows, seen = [], set()
    for row in sorted(records, key=lambda item: item.get("start_ms", 0)):
        if row["state"] != "reserved" or not row.get("start_ms") or row.get("end_ms", row["start_ms"]) < now:
            continue
        seen.add(row.get("reserve_id"))
        rows.append({"name": row.get("name"), "channel": row.get("channel"), "start_ms": row["start_ms"], "end_ms": row.get("end_ms"),
                     "episode": (row.get("identity") or {}).get("episode"), "reserve_id": row.get("reserve_id"), "source": "arms"})
    rows.extend({"name": row.get("name"), "channel": row.get("channel"), "start_ms": row["start"], "end_ms": None,
                 "episode": None, "reserve_id": row.get("reserve_id"), "source": "epgstation"}
                for row in known if row.get("reserve_id") not in seen)
    rows = sorted((row for row in rows if row["start_ms"] <= now + days * 86_400_000), key=lambda row: row["start_ms"])[:limit]
    return [row | {"start_at": datetime.fromtimestamp(row["start_ms"] / 1000, JST).isoformat(),
                   "end_at": datetime.fromtimestamp(row["end_ms"] / 1000, JST).isoformat() if row["end_ms"] else None}
            for row in rows]


class Engine:
    def __init__(self, root):
        self.root = root
        self.path = root / "arm.sqlite"
        self.guard = threading.Lock()
        self.job = {"status": "idle"}
        self.deadline = 0
        self.shutdown = threading.Event()
        self.worker = None

    def initialize(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with scan_lock(self.root), connect(self.path):
            pass

    def snapshot(self):
        with connect(self.path, readonly=True) as db:
            db.execute("BEGIN")
            revision, policy = load(db)
            run, raw = db.execute("SELECT id,report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone() or (None, "{}")
            reports = json.loads(raw)
            broadcasts = list(rows_for(db, run).values()) if run else []
            channels = [json.loads(raw) for (raw,) in db.execute(
                "SELECT assessment FROM channel_assessments WHERE run_id=? ORDER BY channel_id", (run,))]
            policies = channel_policies(db)
            catalog = load_catalog(db)
            raw_catalog = load_catalog(db, raw=True)
            broadcasts = project_rows(broadcasts, policy, catalog)
            library_episodes = [{"work": policy["aliases"].get(work, work), "season": season,
                                 "number": episode, "subtitle": subtitle}
                                for work, season, episode, subtitle in db.execute(
                                    "SELECT work_id,season,episode,subtitle FROM catalog_episodes")]
            season = season_rows(db, utc_ms() // 1000, catalog, policy)
            records = project_rows(entries(db), policy, catalog)
            known_works = catalog["works"].keys() | policy["works"].keys() | {
                row["work_id"] for row in broadcasts if row["classification"] == "anime"}
            history = library_history(db, policy, records, known_works)
            for row in history:
                row["title"] = policy["works"].get(row["work"], {}).get("title") or catalog["works"].get(row["work"], {}).get("title") or row["title"]
            candidates = duplicate_candidates(catalog, broadcasts, history, library_episodes)
            frames = sorted({work for work, entry in catalog["works"].items() if is_frame_title(entry["title"])}
                            | {row["work_id"] for row in broadcasts if row["classification"] == "anime"
                               and not row["identity"].get("tid") and is_frame_title(row["identity"].get("title"))}
                            | {row["work"] for row in history if is_frame_title(row["title"])})
            projected = effective_policy(policy)
            overviews = {}
            for work, overview in program_summaries(db, datetime.now(JST).isoformat()).items():
                canonical = policy["aliases"].get(work, work)
                if canonical in known_works:
                    overviews[canonical] = {"ambiguous": True} if canonical in overviews else overview
            events = [{"at": date, "action": action, "detail": json.loads(detail)} for date, action, detail in db.execute(
                "SELECT created,action,detail FROM admin_audit ORDER BY id DESC LIMIT 30")]
        with self.guard:
            job = dict(self.job)
        upcoming = sorted((row for row in records
                           if row["state"] == "reserved" and row.get("start_ms", 0) >= utc_ms()),
                          key=lambda row: row["start_ms"])
        next_recording = {field: upcoming[0].get(field) for field in ("name", "channel", "start_at")} if upcoming else None
        known = [row for row in reports.get("upcoming_reservations", ()) if row["start"] >= utc_ms()]
        if known:
            first = min(known, key=lambda row: row["start"])
            if not upcoming or first["start"] < upcoming[0]["start_ms"]:
                next_recording = first | {"start_at": datetime.fromtimestamp(first["start"] / 1000, JST).isoformat()}
        now = utc_ms()
        settings = config_view(policy)
        server = {"epg_version": reports.get("epg_version"), "tuners": reports.get("tuners"),
                  "storage": {field: reports.get("storage", {}).get(field) for field in ("ok", "reason")},
                  "existing_reservations": reports.get("existing_reservations"),
                  "reservation_conflicts": reports.get("reported_reservation_conflicts")}
        preview = {"run": run, "generated_at": reports.get("generated_at"), "mode": reports.get("mode"),
                   "status": reports.get("simulation", {}).get("status"),
                   "demand": reports.get("simulation", {}).get("demand")}
        stopped = (self.root / "STOP_BOOKING").exists()
        auto = settings["MODE"] == "auto" and setting("ENABLE_AUTO") == "1"
        context = OVERRIDES.set(policy["settings"])
        try:
            thresholds = limits()
            monitor = observe(thresholds, now)
        finally:
            OVERRIDES.reset(context)
        time_used = usage(records)
        date = jst_date(now)
        days = {day: time_used.get(day, {"count": 0, "duration_ms": 0, "ts_bytes": 0})
                for day in sorted(set(time_used) | {date}) if day >= date}
        reason = ("emergency_stop" if stopped else "auto_disabled" if not auto else
                  "discord_paused" if settings["DISCORD_PAUSED"] else monitor["reason"])
        health = storage_status(reports, monitor, thresholds, settings)
        if not reason:
            if not health.get("floor") or not reports.get("storage", {}).get("ok"):
                reason = "storage_unavailable_or_low"
            elif health["free"] < health["floor"]:
                reason = "storage_low"
        return {"version": VERSION, "revision": revision, "run": run, "last_sync": reports.get("generated_at"),
                "next_recording": next_recording, "upcoming": upcoming_view(records, known, now),
                "server": server, "preview": preview,
                "season": season, "storage_health": health,
                "capacity": capacity_view(reports.get("recording_storage"), settings),
                "synced_revision": reports.get("policy_revision", 0), "settings": settings, "stopped": stopped,
                "auto_safety": {"enabled": auto, "reason": reason, "limits": thresholds, "days": days,
                                "monitor": monitor, "last_booking": reports.get("booking", {})},
                "can_book": setting("ADMIN_ALLOW_BOOKING") == "1", "can_auto": setting("ENABLE_AUTO") == "1",
                "channels": [row | {"policy": policies.get(row["id"], {})} for row in channels],
                "broadcasts": [row for row in broadcasts if row["classification"] in {"anime", "unknown"}
                               and row["decision"] != "started_or_past"],
                "works": projected["works"], "aliases": policy["aliases"], "episodes": projected["episodes"], "catalog": catalog,
                "frame_works": frames, "duplicate_candidates": candidates, "merge_history": policy.get("merge_history", []),
                "original_titles": {work: entry["title"] for work, entry in raw_catalog["works"].items()},
                "library_history": history, "library_episodes": library_episodes, "program_overviews": overviews,
                "bookings": [{field: row.get(field) for field in
                              ("program_id", "work_id", "identity", "reserve_id", "name", "state", "integrity_verified", "ts_integrity_verified", "ts_bytes", "mp4_bytes", "qnap_worker", "start_ms", "end_ms")} | {"recording_state": axes(row)[0], "encoding_state": axes(row)[1]}
                             for row in records],
                "job": job, "audit": events}

    def queue(self, action, cmd=None):
        with self.guard:
            if self.job["status"] == "running":
                raise Conflict("同期または予約処理が実行中です")
            self.job = {"status": "running", "operation": action}
            self.worker = threading.Thread(target=self.run_job, args=(action, cmd), daemon=True)
            self.worker.start()
            return dict(self.job)

    def tick(self):
        while not self.shutdown.is_set():
            try:
                if time.monotonic() >= self.deadline:
                    self.queue("periodic")
            except Conflict:
                pass
            self.shutdown.wait(2)

    def run_job(self, action, cmd):
        try:
            with scan_lock(self.root), connect(self.path) as db:
                revision, policy = load(db)
                if cmd and cmd.revision != revision:
                    raise Conflict("設定が更新されました。再読み込みしてください")
                self.deadline = time.monotonic() + int(config_view(policy)["SCAN_INTERVAL"])
                result = self.execute(db, policy, action, cmd)
                with db:
                    audit(db, action, {"run": result.get("run_id"), "booking": result.get("booking")})
            status = {"status": "done", "operation": action, "result": result}
        except SourceError as exc:
            status = {"status": "error", "operation": action, "error": str(exc)}
            try:
                with connect(self.path) as audit_db, audit_db:
                    audit(audit_db, action, {"status": "rejected", "error": type(exc).__name__})
            except sqlite3.Error:
                LOGGER.warning("Could not persist a rejected command")
        except Exception:
            LOGGER.exception("ARMs management job failed")
            status = {"status": "error", "operation": action, "error": "処理に失敗しました。サーバーログを確認してください"}
        with self.guard:
            self.job = status
            if self.deadline <= time.monotonic():
                self.deadline = time.monotonic() + 15

    def execute(self, db, policy, action, cmd):
        selected = []
        mode = config_view(policy)["MODE"] if action == "periodic" else "dry-run"
        if action in {"approve", "cancel"}:
            require(setting("ADMIN_ALLOW_BOOKING") == "1", "ホストで予約操作が無効です")
            require(cmd.ids, "対象を選択してください")
        if action == "cancel":
            require(len(cmd.ids) == 1, "予約を1件選択してください")
            row = self.cancel_reservation(db, policy, cmd.ids[0])
            return {"booking": {"reserve_id": row["reserve_id"], "state": row["state"]}}
        if action == "approve":
            latest = db.execute("SELECT report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone()
            if not latest or json.loads(latest[0]).get("policy_revision", 0) != cmd.revision:
                raise Conflict("設定変更後に最新EPGと同期してください")
            require(not (self.root / "STOP_BOOKING").exists(), "予約停止中です。運用画面で解除してください")
            rows = rows_for(db, cmd.run)
            for pid in dict.fromkeys(cmd.ids):
                row = rows.get(pid)
                require(row and row["decision"] in {"candidate", "alternative"}, "現在の録画候補を選んでください")
                start = int(datetime.fromisoformat(row["start_at"]).timestamp() * 1000)
                end = int(datetime.fromisoformat(row["end_at"]).timestamp() * 1000)
                selected.append(slot_for(row, {"id": pid, "channelId": row["channel_id"], "startAt": start,
                                               "endAt": end, "name": row["name"]}))
            mode = "manual"
        result = scan_engine(self.root, db, mode, no_calendar=setting("CALENDAR_ENABLED", "1") == "0", selected=selected)
        return {field: result[field] for field in ("run_id", "generated_at", "booking")}

    def cancel_reservation(self, db, policy, reserve_id):
        """The one cancellation path (Web and Discord). Its safety gates are enforced by cancel_future."""
        require(setting("ADMIN_ALLOW_BOOKING") == "1", "ホストで予約操作が無効です")
        context = OVERRIDES.set(policy["settings"])
        try:
            with self.http() as client:
                return cancel_future(db, Epg(client, setting("EPG_URL", DEFAULT_EPG)), Runtime(self.root), reserve_id)
        finally:
            OVERRIDES.reset(context)

    def recordings(self):
        """Read-only recording library for the management UI (Phase J)."""
        with connect(self.path, readonly=True) as db:
            db.execute("BEGIN")
            revision, policy = load(db)
            records = project_rows(entries(db), policy, load_catalog(db))
        context = OVERRIDES.set(policy["settings"])
        try:
            return recorded_library(records, setting("ADMIN_ALLOW_BOOKING") == "1") | {"revision": revision}
        finally:
            OVERRIDES.reset(context)

    def delete_recording(self, token, recorded_id):
        """Delete one ARMs-owned recording via EPGStation. The host gate is checked before anything else."""
        require(setting("ADMIN_ALLOW_BOOKING") == "1", "ホストで録画の削除が無効です（検証環境では実行できません）")
        try:
            with scan_lock(self.root), connect(self.path) as db:
                _, policy = load(db)
                context = OVERRIDES.set(policy["settings"])
                detail = {"recorded_id": recorded_id, "token": token}
                try:
                    with self.http() as client:
                        entry = delete_recorded(db, Epg(client, setting("EPG_URL", DEFAULT_EPG)), token, recorded_id, utc_ms())
                except SourceError as exc:
                    with db:
                        audit(db, "recorded_delete", detail | {"status": "unknown" if isinstance(exc, OutcomeUnknown) else "rejected",
                                                              "error": str(exc)[:200]})
                    raise
                finally:
                    OVERRIDES.reset(context)
                with db:
                    audit(db, "recorded_delete", detail | {"name": entry.get("name")})
        except SourceError as exc:
            if "already running" in str(exc):
                raise Conflict("同期または予約処理が実行中です。終わってからもう一度お試しください") from None
            raise

    @staticmethod
    def http():
        return httpx.Client(timeout=12, trust_env=False)

    def mutate(self, cmd):
        if cmd.operation == "stop":
            with connect(self.path) as db, db:
                db.execute("BEGIN IMMEDIATE")
                revision, policy = load(db)
                self.check_revision(cmd, revision)
                stop(self.root)
                policy["settings"]["MODE"] = "dry-run"
                self.persist(db, cmd, revision, policy)
                return revision + 1
        with scan_lock(self.root), connect(self.path) as db, db:
            db.execute("BEGIN IMMEDIATE")
            revision, policy = load(db)
            self.check_revision(cmd, revision)
            self.apply(db, policy, cmd)
            self.persist(db, cmd, revision, policy)
            return revision + 1

    @staticmethod
    def check_revision(cmd, revision):
        if revision != cmd.revision:
            raise Conflict("設定が更新されました。再読み込みしてください")

    @staticmethod
    def persist(db, cmd, revision, policy):
        db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
        audit(db, cmd.operation, {"revision": revision + 1, "ids": cmd.ids,
                                  "work": cmd.work, "works": cmd.works, "target": cmd.target, "preference": cmd.preference,
                                  "scope": cmd.scope, "attribute": cmd.title if cmd.kind else None,
                                  "interest": cmd.interest, "evidence": cmd.evidence,
                                  "fields": list(cmd.settings.model_dump(exclude_none=True)) if cmd.settings else []})

    def apply(self, db, policy, cmd):
        action = cmd.operation
        if action in {"start", "mode"}:
            mode = (cmd.mode or "auto") if action == "start" else cmd.mode
            require(mode, "運用モードを選択してください")
            if mode in {"auto", "trial"}:
                require(setting("ADMIN_ALLOW_BOOKING") == "1", "ホストで予約操作が無効です")
            if mode == "auto":
                require(setting("ENABLE_AUTO") == "1", "ホストでAutoが無効です")
            policy["settings"]["MODE"] = mode
            if action == "start":
                policy["settings"]["DISCORD_PAUSED"] = False
                require(setting("ADMIN_ALLOW_BOOKING") == "1", "ホストで予約操作が無効です")
                (self.root / "STOP_BOOKING").unlink(missing_ok=True)
            return
        if action == "settings":
            values = cmd.settings.model_dump(exclude_none=True) if cmd.settings else {}
            require(values, "変更する設定を入力してください")
            validate_settings(values)
            effective = config_view(policy) | values
            require(effective["STORAGE_CAUTION_PERCENT"] >= effective["STORAGE_WARNING_PERCENT"], "容量の注意・警告・安全停止の順序を確認してください")
            require(effective["CAPACITY_WARNING_PERCENT"] < effective["CAPACITY_DANGER_PERCENT"],
                    "使用率の危険は警告より大きい値にしてください")
            if "DISCORD_TIMEZONE" in values:
                try:
                    ZoneInfo(values["DISCORD_TIMEZONE"])
                except (ValueError, ZoneInfoNotFoundError):
                    raise SourceError("IANAタイムゾーンを指定してください") from None
            if values.get("DISCORD_DAILY_ENABLED") or values.get("DISCORD_MORNING_ENABLED"):
                require(setting("DISCORD_ALLOW_DAILY") == "1", "ホストで定期通知が無効です")
            policy["settings"].update(values)
            return
        if action == "channels":
            fields = {key: value for key, value in {"reception": cmd.reception,
                                                    "subscription": cmd.subscription, "viewing": cmd.viewing,
                                                    "excluded": None if cmd.included is None else not cmd.included}.items()
                      if value is not None}
            available = {item[0] for item in db.execute(
                "SELECT channel_id FROM channel_assessments WHERE run_id=(SELECT max(id) FROM dry_runs)")}
            require(cmd.ids and fields and set(cmd.ids) <= available, "チャンネルと変更項目を選択してください")
            current = channel_policies(db)
            for cid in set(cmd.ids):
                row = current.get(cid, {}) | fields
                db.execute("INSERT INTO channel_policy VALUES (?,?) ON CONFLICT(channel_id) DO UPDATE SET settings=excluded.settings",
                           (cid, encode(row)))
            return
        if action in {"retry", "mark-deleted"}:
            require(cmd.ids and len(cmd.ids) == 1, "録画結果を1件選択してください")
            entry = next((row for row in reversed(entries(db)) if row.get("reserve_id") == cmd.ids[0]), None)
            if action == "mark-deleted":
                require(entry and axes(entry)[0] == "review" and entry.get("recorded_id")
                        and not entry.get("ts_bytes") and not entry.get("mp4_bytes"),
                        "意図的削除として記録できる対象がありません")
                update_entry(db, entry, utc_ms(), "review", "operator_marked_deleted", recording_state="deleted")
            else:
                require(entry and retry_allowed(entry), "録画品質に問題のある結果だけ再収集できます")
                update_entry(db, entry, utc_ms(), "failed", "operator_requested_recollection")
            return
        if action in {"preference", "preferences"}:
            ids = list(dict.fromkeys(cmd.works or ())) if action == "preferences" else ([cmd.work] if cmd.work else [])
            require(ids and cmd.preference, "作品と録画方針を指定してください")
            require_catalog_works(db, policy, ids)
            scope = cmd.scope if action == "preferences" else cmd.scope or "all"
            db.executemany("UPDATE catalog_works SET policy=?, scope=COALESCE(?,scope,'all'), generation=generation+1 WHERE id=?",
                           [(cmd.preference, scope, work) for work in ids])
            return
        if action in {"series", "attribute", "classify"}:
            if action == "attribute":
                require(cmd.kind and cmd.title and cmd.interest, "属性と方針を指定してください")
                db.execute("INSERT INTO attribute_preferences VALUES (?,?,?) ON CONFLICT(kind,value) "
                           "DO UPDATE SET policy=excluded.policy", (cmd.kind, cmd.title, cmd.interest))
                return
            require(cmd.work, "作品を指定してください")
            require_catalog_works(db, policy, [cmd.work])
            if action == "classify":
                require(cmd.kind and cmd.title and cmd.evidence, "分類と確認根拠を指定してください")
                row = db.execute("SELECT payload FROM catalog_observations WHERE work_id=? AND source='operator'",
                                 (cmd.work,)).fetchone()
                facts = json.loads(row[0])["facts"] if row else []
                facts = [fact for fact in facts if not (fact["kind"] == cmd.kind and
                         (cmd.kind == "age" or fact["value"] == cmd.title))]
                facts.append({"kind": cmd.kind, "value": cmd.title, "confidence": "high", "evidence": cmd.evidence})
                db.execute("INSERT INTO catalog_observations VALUES (?,'operator',?,?) ON CONFLICT(work_id,source) "
                           "DO UPDATE SET payload=excluded.payload,updated=excluded.updated",
                           (cmd.work, encode({"facts": facts}), datetime.now(JST).isoformat()))
                return
            require((cmd.title or cmd.target) and cmd.preference, "シリーズ名と方針を指定してください")
            series = cmd.target or f"series:{uuid.uuid4().hex}"
            if cmd.target:
                require(db.execute("SELECT 1 FROM catalog_series WHERE id=?", (series,)).fetchone(),
                        "シリーズを選択してください")
            db.execute("INSERT OR IGNORE INTO catalog_series VALUES (?,?)", (series, cmd.title or series))
            db.execute("INSERT INTO series_preferences VALUES (?,?) ON CONFLICT(series_id) "
                       "DO UPDATE SET policy=excluded.policy", (series, cmd.preference))
            db.execute("UPDATE catalog_works SET series_id=?,generation=generation+1 WHERE id=?", (series, cmd.work))
            return
        self.edit_catalog(db, policy, cmd)

    @staticmethod
    def edit_catalog(db, policy, cmd):
        action = cmd.operation
        known = policy["works"].keys() | {work for work, in db.execute("SELECT id FROM catalog_works")}
        # Reading every broadcast row costs about a second; it is only needed to resolve works that
        # exist solely in the latest scan, so merges between catalog works skip it.
        scan_only = action in {"work", "episode", "merge"} and not {cmd.work, cmd.target} - {None, ""} <= known
        rows = rows_for(db, cmd.run) if (cmd.run is not None and action != "unmerge" and (
            scan_only or action not in {"work", "episode", "merge"})) or action in {"correct", "split"} else {}
        known = known | {row["work_id"] for row in rows.values()}
        if action in {"work", "episode", "merge"} and cmd.work and cmd.work not in known:
            require_catalog_works(db, policy, [cmd.work])
            known.add(cmd.work)
        if action in {"work", "episode", "merge"}:
            require(cmd.work in known, "現在の作品を選択してください")
        if action == "work":
            require(cmd.included is not None or cmd.title, "作品名または録画対象を指定してください")
            work = policy["works"].setdefault(cmd.work, {})
            if cmd.included is not None:
                work["included"] = cmd.included
                db.execute("UPDATE catalog_works SET policy=?,scope='all',generation=generation+1 WHERE id=?",
                           ("record" if cmd.included else "exclude", cmd.work))
            if cmd.title:
                work["title"] = cmd.title
        elif action == "episode":
            ep = canonical_number(cmd.episode or "")
            require(ep and cmd.included is not None, "話数と録画対象を指定してください")
            policy["episodes"][episode_key(cmd.work, cmd.season or "", ep)] = cmd.included
        elif action == "merge":
            if cmd.target and cmd.target not in known:
                require_catalog_works(db, policy, [cmd.target])
                known.add(cmd.target)
            require(cmd.target in known and cmd.work != cmd.target and cmd.target not in policy["aliases"],
                    "統合先の作品を選択してください")
            require(cmd.work not in policy["aliases"], "統合済みです。一覧を読み直してください")
            require_catalog_works(db, policy, [cmd.work, cmd.target])
            previous = dict(policy["aliases"])
            for alias, target in list(policy["aliases"].items()):
                if target == cmd.work:
                    policy["aliases"][alias] = cmd.target
            policy["aliases"][cmd.work] = cmd.target
            policy.setdefault("merge_history", []).append({
                "source": cmd.work, "target": cmd.target, "at": datetime.now(JST).isoformat(),
                "source_title": load_catalog(db, raw=True)["works"][cmd.work]["title"],
                "target_title": load_catalog(db, raw=True)["works"][cmd.target]["title"],
                "before": previous, "after": dict(policy["aliases"]), "active": True})
            db.execute("UPDATE catalog_works SET generation=generation+1 WHERE id IN (?,?)", (cmd.work, cmd.target))
        elif action == "unmerge":
            history = policy.get("merge_history", [])
            entry = next((row for row in reversed(history) if row["active"] and row["source"] == cmd.work), None)
            require(entry, "取り消せる統合履歴がありません（旧版の統合は対象外）")
            changed = {work for work in entry["after"] if entry["before"].get(work) != entry["after"][work]}
            require(all(policy["aliases"].get(work) == entry["after"][work] for work in changed),
                    "後から行った統合を先に取り消してください")
            require(not any(row["active"] and row["at"] > entry["at"] and
                            (row["source"] in {entry["source"], entry["target"]} or
                             row["target"] in {entry["source"], entry["target"]}) for row in history),
                    "関連する後の統合を先に取り消してください")
            for work in changed:
                if work in entry["before"]:
                    policy["aliases"][work] = entry["before"][work]
                else:
                    policy["aliases"].pop(work, None)
            entry["active"] = False
            entry["undone_at"] = datetime.now(JST).isoformat()
            db.execute("UPDATE catalog_works SET generation=generation+1 WHERE id IN (?,?)", (entry["source"], entry["target"]))
        elif action in {"correct", "split"}:
            require(cmd.ids and set(cmd.ids) <= rows.keys(), "最新の番組を選択してください")
            correction = cmd.model_dump(include={"title", "season", "episode", "subtitle"}, exclude_none=True)
            if cmd.episode:
                require(canonical_number(cmd.episode), "話数が無効です")
            if action == "split":
                require(cmd.title, "分離先の作品名が必要です")
                target = f"manual:{uuid.uuid4().hex}"
                policy["works"][target] = {"title": cmd.title}
                correction["work_id"] = target
            if action == "correct" and cmd.target:
                require(cmd.target in known, "関連付ける作品を選択してください")
                correction["work_id"] = cmd.target
            require(correction, "修正内容を指定してください")
            for pid in cmd.ids:
                field, selector = ("titles", key(rows[pid]["name"])) if cmd.reuse else ("programs", str(pid))
                policy[field][selector] = policy[field].get(selector, {}) | correction

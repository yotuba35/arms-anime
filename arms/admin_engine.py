"""Management operations on the authoritative recorder database."""
import json
import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .booking import entries, update_entry
from .config import OVERRIDES, setting
from .identity import canonical_number, key
from .operation import Runtime, cancel_future, stop, utc_ms
from .recording_state import axes, retry_allowed
from .policy import episode_key, load
from .service import DEFAULT_EPG, DEFAULT_MIRAKURUN, scan_engine, scan_lock
from .sources import Epg, JST, SourceError
from .store import channel_policies, connect, encode
from .trial import slot_for

LOGGER = logging.getLogger(__name__)
FIELDS = {
    "EPG_URL": DEFAULT_EPG, "MIRAKURUN_URL": DEFAULT_MIRAKURUN, "SCAN_INTERVAL": 900,
    "ENCODE_PROFILE": "", "NAS": "", "NAS_EXPORT": "", "MIN_FREE_GIB": 20, "RETAIN_TS": True,
    "DUPLICATES": "balanced", "UNKNOWN_EPISODES": "review-auto", "RERUNS": "include",
    "NEW_ONLY": False, "CHANNEL_TYPES": ["GR", "BS", "CS"], "MODE": "dry-run",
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
    RETAIN_TS: bool | None = None
    DUPLICATES: Literal["balanced", "strict"] | None = None
    UNKNOWN_EPISODES: Literal["review-auto", "review", "allow"] | None = None
    RERUNS: Literal["include", "exclude"] | None = None
    NEW_ONLY: bool | None = None
    CHANNEL_TYPES: list[Literal["GR", "BS", "CS"]] | None = Field(default=None, min_length=1, max_length=3)


class Command(Input):
    operation: Literal["dry-run", "sync", "mode", "start", "stop", "settings", "channels",
                       "work", "episode", "correct", "merge", "split", "approve", "cancel", "retry", "mark-deleted"]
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
    target: Text | None = None
    title: Text | None = None
    season: Text | None = None
    episode: Text | None = None
    subtitle: Text | None = None
    reuse: bool = False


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
        fallback = setting(name, default) if name not in {"MODE", "RETAIN_TS", "NEW_ONLY", "CHANNEL_TYPES"} else default
        values[name] = policy["settings"].get(name, fallback)
    return values


def audit(db, action, detail):
    db.execute("INSERT INTO admin_audit(created,action,detail) VALUES (?,?,?)",
               (datetime.now(JST).isoformat(), action, encode(detail)))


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
            records = entries(db)
            events = [{"at": date, "action": action, "detail": json.loads(detail)} for date, action, detail in db.execute(
                "SELECT created,action,detail FROM admin_audit ORDER BY id DESC LIMIT 30")]
        with self.guard:
            job = dict(self.job)
        upcoming = sorted((row for row in records
                           if row["state"] == "reserved" and row.get("start_ms", 0) >= utc_ms()),
                          key=lambda row: row["start_ms"])
        next_recording = {field: upcoming[0].get(field) for field in ("name", "channel", "start_at")} if upcoming else None
        return {"revision": revision, "run": run, "last_sync": reports.get("generated_at"),
                "next_recording": next_recording,
                "synced_revision": reports.get("policy_revision", 0), "settings": config_view(policy), "stopped": (self.root / "STOP_BOOKING").exists(),
                "can_book": setting("ADMIN_ALLOW_BOOKING") == "1", "can_auto": setting("ENABLE_AUTO") == "1",
                "channels": [row | {"policy": policies.get(row["id"], {})} for row in channels],
                "broadcasts": [row for row in broadcasts if row["classification"] in {"anime", "unknown"}
                               and row["decision"] != "started_or_past"],
                "works": policy["works"], "aliases": policy["aliases"], "episodes": policy["episodes"],
                "bookings": [{field: row.get(field) for field in
                              ("program_id", "reserve_id", "name", "state", "integrity_verified", "ts_integrity_verified", "ts_bytes", "mp4_bytes", "qnap_worker")} | {"recording_state": axes(row)[0], "encoding_state": axes(row)[1]}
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
            context = OVERRIDES.set(policy["settings"])
            try:
                with httpx.Client(timeout=12, trust_env=False) as client:
                    epg = Epg(client, setting("EPG_URL", DEFAULT_EPG))
                    row = cancel_future(db, epg, Runtime(self.root), cmd.ids[0])
                return {"booking": {"reserve_id": row["reserve_id"], "state": row["state"]}}
            finally:
                OVERRIDES.reset(context)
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
                require(setting("ADMIN_ALLOW_BOOKING") == "1", "ホストで予約操作が無効です")
                (self.root / "STOP_BOOKING").unlink(missing_ok=True)
            return
        if action == "settings":
            values = cmd.settings.model_dump(exclude_none=True) if cmd.settings else {}
            require(values, "変更する設定を入力してください")
            validate_settings(values)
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
        self.edit_catalog(db, policy, cmd)

    @staticmethod
    def edit_catalog(db, policy, cmd):
        rows = rows_for(db, cmd.run)
        known = {row["work_id"] for row in rows.values()} | policy["works"].keys()
        action = cmd.operation
        if action in {"work", "episode", "merge"}:
            require(cmd.work in known, "現在の作品を選択してください")
        if action == "work":
            require(cmd.included is not None or cmd.title, "作品名または録画対象を指定してください")
            work = policy["works"].setdefault(cmd.work, {})
            if cmd.included is not None:
                work["included"] = cmd.included
            if cmd.title:
                work["title"] = cmd.title
        elif action == "episode":
            ep = canonical_number(cmd.episode or "")
            require(ep and cmd.included is not None, "話数と録画対象を指定してください")
            policy["episodes"][episode_key(cmd.work, cmd.season or "", ep)] = cmd.included
        elif action == "merge":
            require(cmd.target in known and cmd.work != cmd.target and cmd.target not in policy["aliases"],
                    "統合先の作品を選択してください")
            for alias, target in list(policy["aliases"].items()):
                if target == cmd.work:
                    policy["aliases"][alias] = cmd.target
            policy["aliases"][cmd.work] = cmd.target
            if policy["works"].get(cmd.work, {}).get("included") is False:
                policy["works"].setdefault(cmd.target, {})["included"] = False
            for signature, included in list(policy["episodes"].items()):
                work, season, episode = json.loads(signature)
                if work == cmd.work:
                    policy["episodes"].setdefault(episode_key(cmd.target, season, episode), included)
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

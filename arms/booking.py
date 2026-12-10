"""EPGStation v2.10 reservation boundary and durable intent storage."""
import json
import uuid

import httpx

from .config import encode_profile, recording_root, setting
from .identity import Identity, key, same_episode, work_id
from .recording_state import QUALITY_FAILURES, axes
from .sources import SourceError
from .store import encode

ACTIVE = {"submitting", "uncertain", "reserved", "recording", "recorded", "encoding",
          "completed", "review", "cancelling", "cancel_uncertain", "cancelled"}
RETRYABLE = {"rejected", "failed", "waiting_rerun"}
TRIAL_LIMIT = 5


class WriteError(SourceError):
    def __init__(self, message, definitive=False):
        super().__init__(message)
        self.definitive = definitive


class BookingAPI:
    def __init__(self, epg):
        self.epg = epg

    def write(self, method, path, expected, **kwargs):
        try:
            response = self.epg.client.request(method, self.epg.url + path, follow_redirects=False, **kwargs)
        except httpx.RequestError as exc:
            raise WriteError(type(exc).__name__) from None
        if response.status_code != expected:
            raise WriteError(f"HTTP {response.status_code}", response.status_code in (400, 422))
        return response

    def create(self, row):
        parent = recording_root()
        profile = row.get("encode_profile", encode_profile())
        directive = {
            "programId": row["program_id"], "allowEndLack": False,
            "saveOption": {"parentDirectoryName": parent, "directory": row["directory"]},
        }
        if profile:
            directive["encodeOption"] = {
                "mode1": profile, "encodeParentDirectoryName1": parent,
                "directory1": row["directory"], "isDeleteOriginalAfterEncode": not row.get("retain_ts", True),
            }
        response = self.write("POST", "reserves", 201, json=directive)
        try:
            reserve = response.json()["reserveId"]
            if type(reserve) is not int or reserve <= 0:
                raise ValueError
            return reserve
        except (KeyError, ValueError, TypeError):
            raise WriteError("invalid reservation response") from None

    def cancel(self, reserve_id):
        self.write("DELETE", f"reserves/{reserve_id}", 200)


def entries(db):
    return [json.loads(payload) for payload, in db.execute("SELECT payload FROM arm_attempts ORDER BY rowid")]


def save(db, entry, updated, state=None, reason=None, **fields):
    with db:
        update_entry(db, entry, updated, state, reason, **fields)


def update_entry(db, entry, updated, state=None, reason=None, **fields):
    changes = {name: value for name, value in fields.items() if entry.get(name) != value}
    if state and state != entry["state"]:
        changes["state"] = state
    if not changes:
        return
    entry.update(changes, updated_at=updated)
    db.execute("UPDATE arm_attempts SET payload=? WHERE token=?", (encode(entry), entry["token"]))
    db.execute("INSERT INTO arm_events(token, created, state, reason, detail) VALUES (?,?,?,?,?)",
                   (entry["token"], updated, entry["state"], reason or "observation_updated", encode(changes)))


def insert(db, slot, mode, now):
    token = uuid.uuid4().hex
    entry = {**slot, "token": token, "directory": f"ARMs/{token}", "encode_profile": encode_profile(),
             "retain_ts": setting("RETAIN_TS", True), "state": "submitting",
             "mode": mode, "created_at": now, "updated_at": now}
    with db:
        if mode == "trial":
            counted = db.execute("SELECT COUNT(*) FROM arm_attempts WHERE mode='trial'").fetchone()[0]
            if counted >= TRIAL_LIMIT:
                return None
        db.execute("INSERT INTO arm_attempts(token, mode, payload) VALUES (?,?,?)",
                   (token, mode, encode(entry)))
        db.execute("INSERT INTO arm_events(token,created,state,reason,detail) VALUES (?,?,?,?,?)",
                   (token, now, "submitting", "durable_intent_before_post", "{}"))
    return entry


def submit(db, api, slot, mode, now, can_submit=lambda: True):
    entry = insert(db, slot, mode, now)
    if entry is None:
        return None
    if not can_submit():
        save(db, entry, now, "cancelled", "stop_observed_before_post", reservation_post_skipped=True)
        return entry
    try:
        reserve = api.create(entry)
    except WriteError as exc:
        save(db, entry, now, "rejected" if exc.definitive else "uncertain", str(exc))
    else:
        save(db, entry, now, "reserved", "received_reserve_id", reserve_id=reserve)
    return entry


def owns(entry, reserve):
    return (reserve.get("directory") == entry["directory"] and reserve.get("ruleId") is None
            and reserve.get("programId") == entry["program_id"] and reserve.get("channelId") == entry["channel_id"])


def related(a, b):
    if a["program_id"] == b["program_id"] and a["channel_id"] == b["channel_id"] and abs(a["start_ms"] - b["start_ms"]) < 86400000:
        return True
    x, y = Identity(**a["identity"]), Identity(**b["identity"])
    if same_episode(x, y, a["end_ms"] - a["start_ms"], b["end_ms"] - b["start_ms"]):
        return True
    if setting("DUPLICATES") == "strict" or x.confidence == "low" or y.confidence == "low":
        return False
    if (x.master_id or y.master_id) and work_id(x) != work_id(y):
        return False
    if not (x.master_id or y.master_id) and x.tid and y.tid and x.tid != y.tid:
        return False
    return (((x.master_id or y.master_id) and work_id(x) == work_id(y) or x.tid and x.tid == y.tid or x.normalized_title == y.normalized_title)
            and x.episode and x.episode == y.episode and x.season == y.season and x.variant == y.variant
            and (not x.year or not y.year or x.year == y.year)
            and (not x.subtitle or not y.subtitle or key(x.subtitle) == key(y.subtitle)))


def blocked(slot, attempts):
    return any(related(slot, row) and protects(slot, row) for row in attempts)


def protects(slot, entry):
    quality, _ = axes(entry)
    if quality in {"success", "deleted"}:
        return True
    if entry["state"] == "cancelled" and entry.get("conflict_yielded"):
        # Cancelled after a Discord conflict answer: only this broadcast is spent, other airings stay available.
        return slot["program_id"] == entry["program_id"]
    return (slot["program_id"] == entry["program_id"]
            or (entry["state"] in ACTIVE | {"failed", "waiting_rerun"} and quality not in QUALITY_FAILURES))


def events(db):
    return [{"token": token, "time_ms": created, "state": state, "reason": reason, "detail": json.loads(detail)}
            for token, created, state, reason, detail in
            db.execute("SELECT token, created, state, reason, detail FROM arm_events ORDER BY id")]

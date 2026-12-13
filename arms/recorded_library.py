"""Recording library (Phase J): ARMs-owned recordings linked to EPGStation, and a guarded delete.

This module never decides what to record. Reads come from the ARMs ledger; the only write to EPGStation is
`DELETE /api/recorded/{id}` (EPGStation 2.10.0: 200 `{"code":200}`), and only after every gate below has passed.
"""
import sqlite3

from .booking import WriteError, BookingAPI, entries, save
from .config import recording_root, setting
from .identity import key
from .operation import site
from .recording_state import axes
from .sources import SourceError, jst
from .webdata import url_base

SUPPORTED_EPG = "2.10.0"
# Ledger states that mean "a recording exists or existed" rather than "a reservation is pending or was refused".
HELD = {"recording", "recorded", "encoding", "completed"}
SHOWN_QUALITY = {"success", "recording", "failed", "corrupt", "deleted"}
BUSY_STATES = {"recording", "encoding", "submitting"}
BUSY_ENCODING = {"running", "queued"}


def public_base():
    """(base URL, source). ARMS_EPG_PUBLIC_URL wins; otherwise the URL ARMs itself uses to reach EPGStation."""
    from .service import DEFAULT_EPG
    configured = url_base(setting("EPG_PUBLIC_URL") or "")
    if configured:
        return configured, "public"
    derived = url_base(setting("EPG_URL", DEFAULT_EPG) or "")
    return (derived, "derived") if derived else (None, None)


def recorded_link(base, recorded_id):
    """EPGStation 2.10 routes with vue-router's default hash mode: `/#/recorded/detail/:id` (the page has the player)."""
    if not base or type(recorded_id) is not int or recorded_id <= 0:
        return None
    return f"{base}/#/recorded/detail/{recorded_id}"


def lists_recording(entry):
    quality, _ = axes(entry)
    return bool(entry.get("recorded_id") or quality in SHOWN_QUALITY or entry.get("state") in HELD)


def status_of(entry):
    quality, encoding = axes(entry)
    if quality == "deleted":
        return "deleted"
    if entry.get("state") in BUSY_STATES or quality == "recording" or encoding in BUSY_ENCODING:
        return "in_progress"
    if quality == "success":
        return "complete"
    if quality in {"failed", "corrupt"}:
        return "failed"
    return "review"


def delete_block(entry, allowed):
    """Why this recording cannot be deleted right now, or None. The UI and the server share this one rule."""
    if not allowed:
        return "host_disabled"
    if axes(entry)[0] == "deleted":
        return "already_deleted"
    if type(entry.get("recorded_id")) is not int or entry["recorded_id"] <= 0:
        return "no_recorded_id"
    if status_of(entry) == "in_progress":
        return "in_progress"
    return None


def row_of(entry, base, allowed):
    quality, encoding = axes(entry)
    identity = entry.get("identity") or {}
    status = status_of(entry)
    link = None if status == "deleted" else recorded_link(base, entry.get("recorded_id"))
    reason = (None if link else "deleted" if status == "deleted" else "no_recorded_id"
              if not entry.get("recorded_id") else "no_url")
    sizes = [entry.get(field) for field in ("ts_bytes", "mp4_bytes")]
    known = [size for size in sizes if type(size) is int]
    return {
        "token": entry["token"], "name": entry.get("name"), "work": identity.get("title") or entry.get("name"),
        "episode": identity.get("episode"), "subtitle": identity.get("subtitle"), "channel": entry.get("channel"),
        "start_at": jst(entry["start_ms"]).isoformat() if entry.get("start_ms") else None,
        "status": status, "recording_state": quality, "encoding_state": encoding,
        "recorded_id": entry.get("recorded_id"), "ts_bytes": entry.get("ts_bytes"), "mp4_bytes": entry.get("mp4_bytes"),
        "total_bytes": sum(known) if known else None,
        "save_path": f"{recording_root()}/{entry['directory']}" if entry.get("directory") else None,
        "link": link, "link_reason": reason,
        "deleted_at": jst(entry["deleted_at"]).isoformat() if entry.get("deleted_at") else None,
        "delete_block": delete_block(entry, allowed),
    }


def library(records, allowed):
    """Newest first. `records` are ledger entries (optionally projected for merged work titles)."""
    base, source = public_base()
    rows = [row_of(entry, base, allowed) for entry in records if lists_recording(entry)]
    rows.sort(key=lambda row: (row["start_at"] or "", row["token"]), reverse=True)
    counts = {name: sum(row["status"] == name for row in rows)
              for name in ("complete", "in_progress", "failed", "review", "deleted")}
    return {"rows": rows, "counts": counts, "can_delete": allowed, "link_source": source,
            "public_url": base}


class OutcomeUnknown(SourceError):
    """EPGStation may or may not have deleted the recording. Callers must not claim either."""


def is_absent(error):
    return str(error).endswith("HTTP 404")


def delete_recorded(db, epg, token, recorded_id, now):
    """Delete one ARMs-owned recording through EPGStation. Anything unproven leaves the ledger unchanged."""
    entry = next((row for row in entries(db) if row["token"] == token), None)
    if entry is None:
        raise SourceError("対象の録画がARMsの履歴にありません")
    block = delete_block(entry, True)
    if block:
        raise SourceError({"already_deleted": "すでに削除済みです", "no_recorded_id": "EPGStationの録画IDが未確認のため削除できません",
                           "in_progress": "録画中または変換中のため削除できません"}[block])
    if entry["recorded_id"] != recorded_id:
        raise SourceError("録画IDが履歴と一致しません。画面を再読み込みしてください")
    if entry.get("site") not in (None, site(epg)):
        raise SourceError("別のEPGStationで記録された履歴のため削除できません")
    if epg.read("version")["version"] != SUPPORTED_EPG:
        raise SourceError("未対応のEPGStationバージョンのため削除できません")
    try:
        record = epg.read(f"recorded/{recorded_id}", isHalfWidth="false")
    except SourceError as exc:
        if not is_absent(exc):
            raise SourceError(f"EPGStationの録画を確認できませんでした（{exc}）。何も変更していません") from None
        record = None
    if record is not None:
        if (record.get("id") != recorded_id or record.get("programId") != entry["program_id"]
                or record.get("channelId") != entry["channel_id"] or key(record.get("name")) != key(entry["name"])):
            raise SourceError("EPGStation上の録画がARMsの履歴と一致しないため削除しません")
        if record.get("isRecording") or record.get("isEncoding"):
            raise SourceError("録画中または変換中のため削除できません")
        try:
            BookingAPI(epg).write("DELETE", f"recorded/{recorded_id}", 200)
        except WriteError as exc:
            # The outcome of a failed request is unproven: only a confirmed absence counts as deleted.
            try:
                epg.read(f"recorded/{recorded_id}", isHalfWidth="false")
            except SourceError as probe:
                if not is_absent(probe):
                    raise OutcomeUnknown(f"削除要求は {exc} で終わり、その後の再確認もできませんでした") from None
            else:
                raise SourceError(f"EPGStationが削除を受け付けませんでした（{exc}）。状態は変わっていません") from None
    try:
        save(db, entry, now, "review", "operator_deleted_recording" if record is not None else "epgstation_record_already_absent",
             recording_state="deleted", deleted_at=now)
    except sqlite3.Error:
        raise OutcomeUnknown("EPGStationでは削除済みですが、ARMsの履歴を更新できませんでした") from None
    return entry

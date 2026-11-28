"""Persistent, scoped observations and the final report for the approved Trial."""
import json
import time
from pathlib import Path

import httpx

from .config import setting
from .booking import blocked, entries, events, owns
from .identity import key
from .inventory import link_recordings, scan_nas
from .operation import Runtime, event, get_approval, site, utc_ms
from .results import ENCODE_GRACE, reconcile
from .service import DEFAULT_EPG, data_dir, scan, scan_lock
from .sources import Epg, SourceError, jst
from .store import connect, encode

PENDING = {"submitting", "reserved", "recording", "recorded", "encoding", "cancelling"}
FINAL_NAME = "PHASE-2-TRIAL.md"


def approved_slots(approval):
    return [slot for group in approval["plan"]["episodes"] for slot in (group["primary"], *group["alternatives"])]


def episodes_view(approval, attempts, reserves, now):
    view = []
    for group in approval["plan"]["episodes"]:
        primary = group["primary"]
        approved = {p["program_id"] for p in [primary, *group["alternatives"]]}
        history = [row for row in attempts if row["program_id"] in approved]
        remote = [row for row in reserves if row.get("programId") in approved]
        completed = next((row for row in history if row["state"] == "completed"), None)
        checks = []
        for alt in group["alternatives"]:
            present = any(row["programId"] == alt["program_id"] for row in remote)
            checks.append({"program_id": alt["program_id"], "live_reservation": present,
                           "suppressed_after_completion": bool(
                               completed and completed["program_id"] != alt["program_id"]
                               and now < alt["start_ms"] and not present and blocked(alt, history)
                           )})
        view.append({"primary_id": primary["program_id"], "state": history[-1]["state"] if history else "not_booked",
                     "active_reservation_ids": [row["id"] for row in remote],
                     "duplicate_reservations": len(remote) > 1, "alternatives": checks})
    return view


def observation(root, approval):
    runtime = Runtime(root, "trial")
    with scan_lock(root), connect(root / "arm.sqlite") as db, httpx.Client(timeout=12) as client:
        epg = Epg(client, setting("EPG_URL", DEFAULT_EPG), retries=2)
        if approval["plan"]["site"] != site(epg):
            raise SourceError("Trial approval belongs to another EPGStation")
        reserves = epg.pages("reserves", "reserves", type="all")
        records = {record["id"]: record for record in epg.pages("recorded", "records")}
        for record in epg.pages("recording", "records"):
            records[record["id"]] = record | {"isRecording": True}
        storage = runtime.storage()
        assets, warnings, _ = scan_nas(runtime.nas) if "free_bytes" in storage else ([], [storage["reason"]], [])
        link_recordings(assets, records.values())
        now = utc_ms()
        attempts = [r for r in reconcile(db, reserves, records.values(), assets, runtime.nas, storage, now, site(epg))
                    if r["mode"] == "trial"]
        known = {slot["program_id"] for slot in approved_slots(approval)}
        if any(entry["program_id"] not in known for entry in attempts):
            raise SourceError("Trial ledger contains a program outside the approved manifest")
        view = episodes_view(approval, attempts, reserves, now)
        verify_rebroadcast(root, approval, epg, view, now)
        sample = {"time_ms": now, "episodes": view, "storage": storage, "warnings": warnings,
                  "owned_reservation_ids": [res["id"] for res in reserves if any(owns(item, res) for item in attempts)]}
        with (root / "phase2-trial-observations.jsonl").open("a") as log:
            log.write(encode(sample) + "\n")
        atomic_write(root / "phase2-trial-progress.json", encode(sample) + "\n")
        deadline = max(slot["end_ms"] for slot in approved_slots(approval)) + ENCODE_GRACE
        if now >= deadline and not any(entry["state"] in PENDING for entry in attempts):
            atomic_write(root / FINAL_NAME, final_report(root, approval, attempts, events(db), now))
            return True
    return False



def verify_rebroadcast(root, approval, epg, view, now):
    proof_path = root / "phase2-trial-rebroadcast-proof.json"
    proofs = json.loads(proof_path.read_text()) if proof_path.exists() else {}
    slots = {slot["program_id"]: slot for slot in approved_slots(approval)}
    updated = False
    for row in view:
        for check in row["alternatives"]:
            if not check["suppressed_after_completion"]:
                continue
            program_id = check["program_id"]
            if str(program_id) in proofs:
                check["epg_verified"] = True
                continue
            try:
                programme = epg.read(f"schedules/detail/{program_id}", isHalfWidth="false")
            except SourceError:
                continue
            slot = slots[program_id]
            if (programme["channelId"] != slot["channel_id"] or programme["startAt"] != slot["start_ms"]
                    or key(programme["name"]) != key(slot["name"])):
                continue
            check["epg_verified"] = True
            proofs[str(program_id)] = {"time_ms": now, "primary_id": row["primary_id"],
                                       "program_id": program_id, "start_at": slot["start_at"],
                                       "blocked_by_completed": True, "live_reservation": False}
            updated = True
    if updated:
        atomic_write(proof_path, encode(proofs) + "\n")

def atomic_write(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def final_report(root, approval, attempts, transitions, now):
    samples = []
    source = root / "phase2-trial-observations.jsonl"
    if source.exists():
        for line in source.read_text().splitlines():
            try:
                samples.append(json.loads(line))
            except ValueError:
                continue
    lines = ["# ARMs Phase 2 Trial 結果", "",
             f"Dry Run #{approval['run_id']} · {jst(now):%Y-%m-%d %H:%M JST}", "",
             "| 番組 | 予約ID | 台帳状態 | TS実尺（秒） | ドロップ | TS / MP4（バイト） | QNAP変換（秒） | 整合性 |",
             "| --- | ---: | --- | ---: | ---: | --- | ---: | --- |"]
    for group in approval["plan"]["episodes"]:
        primary = group["primary"]
        ids = {slot["program_id"] for slot in [primary, *group["alternatives"]]}
        matching = [entry for entry in attempts if entry["program_id"] in ids] or [{}]
        for entry in matching:
            job = entry.get("qnap_worker", {})
            detail = (entry.get("media_details") or {}).get("ts") or {}
            drops = entry.get("epg_drop_counts", {})
            value = lambda v: "未確認" if v is None else str(v)
            files = f"{value(entry.get('ts_bytes'))} / {value(entry.get('mp4_bytes'))}"
            title = entry.get("name", primary["name"]).replace("|", "\\|").replace("\n", " ")
            integrity = "確認済み" if entry.get("state") == "completed" else "未確認"
            lines.append(f"| {title} | {value(entry.get('reserve_id'))} | {entry.get('state','未予約')} | "
                         f"{value(detail.get('seconds', job.get('source_seconds')))} | {value(drops.get('dropCnt'))} | "
                         f"{files} | {value(job.get('elapsed_seconds'))} | {integrity} |")
    lines += ["", "## 重複予約の照合", ""]
    for group in approval["plan"]["episodes"]:
        if not group["alternatives"]:
            continue
        primary = group["primary"]
        checks = [ep for sample in samples for ep in sample["episodes"] if ep["primary_id"] == primary["program_id"]]
        duplicate = any(item["duplicate_reservations"] for item in checks)
        suppressed = any(alt["suppressed_after_completion"] and alt.get("epg_verified")
                         for item in checks for alt in item["alternatives"])
        status = "重複を観測" if duplicate else "観測時に重複なし" if checks else "観測なし"
        lines.append(f"- {primary['name']}。{status}。収録完了後の代替抑止は{'確認済み' if suppressed else '未確認'}です。")
    lines += ["", "## 台帳の状態遷移", ""]
    for entry in attempts:
        timeline = [f"{jst(row['time_ms']):%m/%d %H:%M} {row['state']}"
                    for row in transitions if row["token"] == entry["token"] and (
                        "state" in row["detail"] or row["state"] == "submitting"
                    )]
        lines.append(f"- 予約ID {entry.get('reserve_id', 'なし')}　{' → '.join(timeline)}")
    lines += ["", "未確認項目は取得できたデータで検証できませんでした。", "",
              "[監視記録](phase2-trial-observations.jsonl)", ""]
    return "\n".join(lines)


def watch(interval):
    root = data_dir()
    with connect(root / "arm.sqlite", readonly=True) as db:
        approval = get_approval(db)
    if not approval:
        raise SourceError("approved Trial is required")
    next_sync = 0
    while True:
        if (root / FINAL_NAME).exists():
            time.sleep(3600)
            continue
        try:
            if time.monotonic() >= next_sync:
                result = scan(mode="trial")
                event("trial_sync", run_id=result["run_id"], booking=result["booking"])
                next_sync = time.monotonic() + interval
            if observation(root, approval):
                event("trial_report_written", run_id=approval["run_id"])
        except (SourceError, OSError) as exc:
            event("trial_observation_retry", error=type(exc).__name__, reason=str(exc))
        time.sleep(60)

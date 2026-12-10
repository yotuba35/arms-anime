"""Generate ephemeral, fictional metadata for the read-only UI."""
from datetime import datetime, timedelta

from .config import VERSION
from .identity import key
from .sources import JST
from .preferences import observe_catalog
from .store import connect, encode, publish


def seed(directory):
    now = datetime.now(JST).replace(second=0, microsecond=0)
    moon = "月灯り郵便航路"
    comet = "ミント彗星観測部"
    lighthouse = "雲上灯台の手紙"
    channel_names = {1: "架空・翠波テレビ", 2: "架空・星見 BS", 3: "架空・風見チャンネル"}

    def broadcast(pid, title, episode, decision, delta, station=1):
        start = now + delta
        end = start + timedelta(minutes=30)
        return {
            "program_id": pid, "work_id": "epg:" + key(title), "name": f"{title} #{episode}" if episode else title,
            "channel": channel_names[station], "channel_id": station, "channel_type": "GR" if station == 1 else "BS",
            "start_at": start.isoformat(), "end_at": end.isoformat(),
            "classification": "anime", "decision": decision,
            "identity": {
                "title": title, "normalized_title": key(title), "season": "1", "year": str(now.year),
                "episode": episode, "episodes": [episode] if episode else [], "variant": "standard",
                "confidence": "high" if episode else "low", "subtitle": "",
            },
            "evidence": ["episode_source:epg_title"] if episode else [],
            "access": {"type": "free" if station != 3 else "unknown"},
        }

    rows = [
        broadcast(1001, moon, "1", "recorded", timedelta(days=-7)),
        broadcast(1002, moon, "2", "reserved", timedelta(hours=4)),
        broadcast(1003, moon, "2", "alternative", timedelta(days=2), 2) | {"primary_id": 1002},
        broadcast(1004, moon, "3", "candidate", timedelta(days=7)),
        broadcast(1005, comet, "1", "reserved", timedelta(days=1), 2),
        broadcast(1006, comet, "2", "candidate", timedelta(days=8), 2),
        broadcast(1007, lighthouse, "", "access_review", timedelta(days=1), 3)
        | {"unresolved_reason": "episode_number_missing"},
        # Alternative of an episode that is already recorded: no longer needed.
        broadcast(1008, moon, "1", "alternative", timedelta(days=1), 2) | {"primary_id": 1001},
        # Alternative that is actually reserved (held), next to its reserved primary.
        broadcast(1009, comet, "1", "alternative", timedelta(days=3), 1) | {"primary_id": 1005},
        # Missed airing (started without a recording) with a later airing already known.
        broadcast(1010, moon, "5", "started_or_past", timedelta(hours=-3)),
        broadcast(1011, moon, "5", "candidate", timedelta(days=5), 2),
        # Primary failed earlier, alternative reserved.
        broadcast(1013, comet, "4", "reserved", timedelta(days=2), 1) | {"reserve_id": 704},
    ]
    recordings = [{
        "id": 501, "name": rows[0]["name"], "programId": 1001, "channelId": 1,
        "startAt": int((now - timedelta(days=7)).timestamp() * 1000),
        "endAt": int((now - timedelta(days=7) + timedelta(minutes=30)).timestamp() * 1000),
        "status": "collected", "identity": rows[0]["identity"], "videoFiles": [{"size": 2180451387}],
        "dropLog": {"dropCnt": 0, "errorCnt": 0, "scramblingCnt": 0},
    }]
    channels = [
        {"id": cid, "name": name, "reception": "unknown" if cid == 3 else "available",
         "subscription": "unknown" if cid == 3 else "free", "type": "GR" if cid == 1 else "BS", "channel_type": "GR" if cid == 1 else "BS",
         "evidence": ["架空デモ用のチャンネル"]}
        for cid, name in channel_names.items()
    ]
    report = {
        "phase": "2", "version": VERSION, "mode": "dry_run", "generated_at": now.isoformat(),
        "works": 3, "duplicate_avoidance": 2, "unresolved": 1,
        "calendar": {"disabled": True}, "warnings": ["架空データを表示しています。"],
        "storage": {"reason": "demo", "free_bytes": 840 * 1024**3, "minimum_free_bytes": 20 * 1024**3, "total_bytes": 4 * 10**12},
    }
    def slot(row):
        return row | {
            "start_ms": int(datetime.fromisoformat(row["start_at"]).timestamp() * 1000),
            "end_ms": int(datetime.fromisoformat(row["end_at"]).timestamp() * 1000),
        }

    with connect(directory / "arm.sqlite") as db:
        run = publish(db, report, rows, recordings, [], channels)
        primary, alternative = slot(rows[1]), slot(rows[2])
        plan = {"run_id": run, "plan": {"episodes": [
            {"primary": primary, "alternatives": [alternative]},
        ]}}
        completed = slot(rows[0]) | {"token": "demo-past", "state": "completed", "recorded_id": 501}
        scheduled = primary | {"token": "demo-future", "state": "reserved", "reserve_id": 701}
        held = slot(rows[8]) | {"token": "demo-alt-held", "state": "reserved", "reserve_id": 702}
        verified = slot(broadcast(1014, moon, "0", "recorded", timedelta(days=-14))) | {
            "token": "demo-verified", "state": "completed", "recorded_id": 502, "reserve_id": 705,
            "integrity_verified": True, "ts_integrity_verified": True, "ts_bytes": 2180451387, "mp4_bytes": 612345678}
        rerun = slot(broadcast(1015, comet, "2", "started_or_past", timedelta(days=-2), 2)) | {
            "token": "demo-rerun", "state": "waiting_rerun", "reserve_id": 703}
        failed = slot(broadcast(1016, comet, "4", "started_or_past", timedelta(days=-1))) | {
            "token": "demo-failed", "state": "failed", "reserve_id": 706}
        alternative_reserved = slot(rows[-1]) | {"token": "demo-alt-reserved", "state": "reserved"}
        with db:
            observe_catalog(db, rows, {}, now.isoformat())
            db.execute("INSERT INTO arm_control VALUES (1, ?)", (encode(plan),))
            db.executemany("INSERT INTO arm_attempts VALUES (?, 'trial', ?)", [
                (attempt["token"], encode(attempt)) for attempt in (
                    completed, scheduled, held, verified, rerun, failed, alternative_reserved)
            ])

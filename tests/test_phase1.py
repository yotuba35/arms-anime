import asyncio
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import httpx

from arms.api import app
from arms.identity import CalendarMatcher
from arms.inventory import link_recordings, scan_nas
from arms.planner import assess, conflict, enrich_inventory
from arms.service import collect
from arms.sources import Calendar, Epg, JST
from arms.store import connect, copy_database, latest, publish

NOW = int(datetime.now(JST).timestamp() * 1000)
START = NOW + 60_000
END = START + 1_800_000
CHANNELS = {1: {"channelType": "GR", "name": "例示局"}, 2: {"channelType": "BS", "name": "局2"},
            3: {"channelType": "CS", "name": "局3"}}
EMPTY = CalendarMatcher([], [], {})


def program(id=1, channel=1, **changes):
    return {"name": "宇宙旅(2026) #3「星」", "genre1": 7, "subGenre1": 0,
            "id": id, "channelId": channel, "startAt": START, "endAt": END, **changes}


def test_calendar_cache_rate_limit_and_degraded_fallback(tmp_path):
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == "GET"
        if len(requests) > 1:
            return httpx.Response(429)
        return httpx.Response(200, text="<ChLookupResponse><Result><Code>200</Code></Result>"
                                        "<ChItems><ChItem><ChID>3</ChID></ChItem></ChItems></ChLookupResponse>")

    with connect(tmp_path / "test.sqlite") as db, httpx.Client(transport=httpx.MockTransport(handle)) as client:
        cal = Calendar(client, db)
        answer = [{"ChID": "3"}]
        assert cal.lookup("ChLookup", "ChItem", 100) == answer
        assert cal.lookup("ChLookup", "ChItem", 100) == answer
        with db:
            db.execute("UPDATE calendar_cache SET fetched=fetched-1000")
            db.execute("UPDATE calendar_access SET attempted=0")
        assert cal.lookup("ChLookup", "ChItem", 100) == answer
        assert cal.lookup("ProgLookup", "ProgItem", 100) == []
        assert len(requests) == 2
        assert (cal.sources["network"], cal.sources["cache"], cal.sources["stale"]) == (1, 1, 1)
        assert cal.sources["errors"][0]["message"] == "HTTP 429"


def test_pagination_uses_total_and_get_only():
    def handle(request):
        assert request.method == "GET"
        offset = int(request.url.params["offset"])
        return httpx.Response(200, json={"total": 3, "records": [{"id": i} for i in range(offset, min(offset + 2, 3))]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        epg = Epg(client, "http://epg.test")
        assert epg.pages("recorded", "records") == [{"id": 0}, {"id": 1}, {"id": 2}]


def test_nas_inventory_links_api_and_keeps_unclassified(tmp_path):
    name = "2026年11月27日22時00分00秒-宇宙旅#3.m2ts"
    (tmp_path / name).write_bytes(b"dummy")
    (tmp_path / "obscure.mp4").write_bytes(b"other")
    (tmp_path / ".qnap-encode-queue").mkdir()
    (tmp_path / ".qnap-encode-queue" / "private.mp4").write_bytes(b"staging")
    (tmp_path / "symlink.mp4").symlink_to(tmp_path / name)
    archive = tmp_path / ".permanent-tv" / "bundle"
    archive.mkdir(parents=True)
    (archive / "video.mp4").write_bytes(b"archive")
    (archive / "metadata.json").write_text(json.dumps({
        "programme": {"title": "宇宙旅 #3", "startAt": START, "endAt": END},
        "bytes": 7, "outputSha256": "test", "recordedId": 16,
    }))
    assets, warnings, ignored = scan_nas(tmp_path)
    assert not warnings and len(assets) == 3 and ignored == [".qnap-encode-queue"]
    assert assets[0]["archive_metadata_valid"]
    recordings = [program(16, videoFiles=[{"filename": name, "size": 5}])]
    link_recordings(assets, recordings)
    enrich_inventory(recordings, assets, EMPTY, CHANNELS)
    assert recordings[0]["status"] == "recorded"
    assert recordings[0]["file_paths"] == [name]
    assert [asset["classification"] for asset in assets if asset["path"] == "obscure.mp4"] == ["unclassified"]


def test_existing_record_or_missing_or_dropped_recording():
    candidate = program()
    for assets, drops, expected in (([{"path": "ok.ts", "recorded_ids": [10]}], 0, "recorded"),
                                    ([], 0, "candidate"),
                                    ([{"path": "bad.ts", "recorded_ids": [10]}], 10, "candidate")):
        recording = program(10, programId=1, dropLogFile={"dropCnt": drops},
                            startAt=int((datetime.now(JST) - timedelta(days=2)).timestamp() * 1000))
        recording["endAt"] = recording["startAt"] + END - START
        enrich_inventory([recording], assets, EMPTY, CHANNELS)
        result = assess([candidate], [recording], assets, [], EMPTY, CHANNELS, [["GR"]], NOW)
        assert result[0]["decision"] == expected


def test_reserved_broadcast_and_skipped_reservation():
    candidate = program()
    reserve = program(10, programId=1)
    for skipped, expected in ((False, "reserved"), (True, "candidate")):
        rows = assess([candidate], [], [], [reserve | {"isSkip": skipped}], EMPTY, CHANNELS, [["GR"]], NOW)
        assert rows[0]["decision"] == expected


def test_tuner_conflicts_use_shared_satellite_pool_and_independent_gr():
    tuners = [["GR"], ["GR"], ["BS", "CS"], ["BS", "CS"]]
    others = [program(2, 2), program(3, 3)]
    assert conflict(program(1, 2), others, tuners, CHANNELS)["kind"] == "tuner_capacity"
    assert conflict(program(1, 1), others + [program(9, 3)], tuners, CHANNELS) is None
    assert conflict(program(1, 2), [program(2, 2, endAt=START)], [["BS"]], CHANNELS) is None


def test_duplicate_broadcast_kept_as_alternative():
    rows = assess([program(), program(2, 2)], [], [], [], EMPTY, CHANNELS, [["GR"], ["BS"]], NOW)
    assert [row["decision"] for row in rows] == ["candidate", "alternative"]
    assert rows[0]["alternatives"] == [2]


def test_snapshot_publish_retains_history_and_backup(tmp_path, monkeypatch):
    monkeypatch.setenv("ARMS_DATA", str(tmp_path))
    database = tmp_path / "arm.sqlite"
    with connect(database) as db:
        publish(db, {"generated_at": "first"}, [{"program_id": 1}], [{"id": 22}], [{"path": "x"}])
        publish(db, {"generated_at": "second"}, [{"program_id": 2}], [], [])
    async def verify_api():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://arm.test") as client:
            assert (await client.get("/health")).json()["mode"] == "dry_run"
            result = (await client.get("/dry-run?details=true")).json()
            assert result["recordings"] == [{"seen_in_latest_run": False, "id": 22}]
            assert result["files"] == [{"seen_in_latest_run": False, "path": "x"}]
            assert result["broadcasts"] == [{"program_id": 2}]
            assert (await client.post("/dry-run")).status_code == 405

    asyncio.run(verify_api())
    backup = tmp_path / "backup.sqlite"
    copy_database(database, backup)
    assert latest(backup) == latest(database)
    assert os.stat(backup).st_size > 0


def test_end_to_end_with_unavailable_calendar(tmp_path, monkeypatch):
    monkeypatch.setenv("ARM_NAS", str(tmp_path))
    channels = [{"id": id, "serviceId": id, "networkId": 40, "channel": str(id), **row}
                for id, row in CHANNELS.items()]
    calls = []

    def handle(request):
        calls.append(request)
        assert request.method == "GET"
        if request.url.host == "cal.syoboi.jp":
            return httpx.Response(429)
        answers = {
            "/api/channels": channels, "/api/schedules": [{"channel": channels[0], "programs": [program(isFree=True)]}],
            "/api/services": [
                {"id": 1, "serviceId": 1, "networkId": 40, "epgReady": True, "channel": {"type": "GR", "channel": "1"}}
            ],
            "/api/recorded": {"records": [], "total": 0}, "/api/recording": {"records": [], "total": 0},
            "/api/reserves": {"reserves": [], "total": 0}, "/api/tuners": [{"types": ["GR"], "isAvailable": True}],
            "/api/version": {"version": "2.10.0"},
        }
        return httpx.Response(200, json=answers[request.url.path])

    database = tmp_path / "test.sqlite"
    with connect(database) as db, httpx.Client(transport=httpx.MockTransport(handle)) as client:
        report = collect(db, client)
    assert report["candidates"] == 1 and len(report["calendar"]["errors"]) == 1
    assert report["epg_programs"] == 1 and report["epg_version"] == "2.10.0"
    assert sum(request.url.host == "cal.syoboi.jp" for request in calls) == 1
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_reservation_in_another_slot_retains_fallback():
    scheduled = program(2, 2)
    reserve = scheduled | {"id": 10, "programId": 2}
    rows = assess([program(), scheduled], [], [], [reserve], EMPTY, CHANNELS, [["GR"], ["BS"]], NOW)
    assert rows[0]["fallback"] and rows[0]["decision"] == "reserved"
    assert rows[1]["decision"] == "reserved" and "fallback" not in rows[1]

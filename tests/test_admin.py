import asyncio
import json
from datetime import datetime, timedelta

import httpx
import pytest

from arms.admin_api import Access
from arms.admin_engine import Command, Conflict, Engine
from arms.api import app
from arms.identity import CalendarMatcher, identify
from arms.policy import WorkCatalog, load
from arms.results import worker_states
from arms.sources import JST, SourceError
from arms.store import connect, publish

ORIGIN = "https://manager.test"
PASSWORD = "fictional-manage-credential"


def sample(engine):
    moment = datetime.now(JST) + timedelta(hours=4)
    item = {"program_id": 8, "name": "星雲観測【ANiMAZiNG!!!】 #3「雨」", "work_id": "epg:星雲観測",
            "channel_id": 1, "channel": "架空放送", "channel_type": "GR",
            "start_at": moment.isoformat(), "end_at": (moment + timedelta(minutes=30)).isoformat(),
            "classification": "anime", "decision": "candidate"}
    ident, _, _ = identify({"name": item["name"], "genre1": 7, "subGenre1": 0},
                           "架空放送", CalendarMatcher([], [], {}))
    from dataclasses import asdict

    item.update(identity=asdict(ident), access={"eligibility": "eligible", "type": "free"}, evidence=[])
    with connect(engine.path) as db:
        run = publish(db, {"generated_at": moment.isoformat()}, [item], [], [],
                      [{"id": 1, "name": "架空放送", "type": "GR"}, {"id": 2, "name": "架空BS", "type": "BS"}])
    return run, item


def test_admin_sessions_are_opt_in_and_origin_csrf_protected(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    access = Access(ORIGIN, PASSWORD)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
            assert (await client.get("/manage")).status_code == 404
            assert (await client.get("/admin/state")).status_code == 404
            monkeypatch.setattr(app.state, "management", (engine, access), raising=False)
            assert (await client.get("/manage")).status_code == 200
            assert (await client.get("/admin/state")).status_code == 401
            assert (await client.post("/admin/login", json={"password": PASSWORD},
                                      headers={"Origin": "https://other.test"})).status_code == 403
            assert (await client.post("/admin/login", json={"password": PASSWORD},
                                      headers={"Host": "other.test", "Origin": ORIGIN})).status_code == 403
            login = await client.post("/admin/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
            assert login.status_code == 200
            assert "__Host-arms-admin=" in login.headers["set-cookie"]
            for flag in ("Secure", "HttpOnly", "SameSite=strict"):
                assert flag in login.headers["set-cookie"]
            payload = {"operation": "stop", "revision": 0}
            assert (await client.post("/admin/command", json=payload, headers={"Origin": ORIGIN})).status_code == 403
            headers = {"Origin": ORIGIN, "X-ARMs-CSRF": login.json()["csrf"]}
            denied = await client.post("/admin/command", json=payload | {"operation": "start"}, headers=headers)
            assert denied.status_code == 422
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 200
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 409
            assert (await client.get("/admin/state")).json()["stopped"] is True
            assert (await client.post("/admin/logout", headers=headers)).status_code == 200
            assert (await client.get("/admin/state")).status_code == 401

    asyncio.run(check())


def test_policies_persist_and_split_survives_epg_id_change(tmp_path):
    engine = Engine(tmp_path)
    engine.initialize()
    run, item = sample(engine)
    assert engine.mutate(Command(operation="channels", revision=0, ids=[1, 2],
                                 included=False, reception="available", viewing="confirmed")) == 1
    engine.mutate(Command(operation="split", revision=1, run=run, ids=[8], title="星雲観測 外伝",
                          episode="4", reuse=True))
    with pytest.raises(Conflict):
        engine.mutate(Command(operation="work", revision=1, run=run, work=item["work_id"], included=False))
    engine.mutate(Command(operation="settings", revision=2, settings={"SCAN_INTERVAL": 180, "MIN_FREE_GIB": 2}))
    engine = Engine(tmp_path)
    view = engine.snapshot()
    assert view["settings"]["SCAN_INTERVAL"] == 180
    assert all(row["policy"]["viewing"] == "confirmed" and row["policy"]["excluded"] for row in view["channels"])
    with connect(engine.path, readonly=True) as db:
        _, policy = load(db)
    catalog = WorkCatalog(CalendarMatcher([], [], {}), policy)
    correction, classification, _ = identify({"id": 999, "name": item["name"], "genre1": 7, "subGenre1": 0}, "", catalog)
    assert classification == "anime"
    assert (correction.title, correction.episode) == ("星雲観測 外伝", "4")
    assert correction.master_id.startswith("manual:")


def test_settings_reject_unapproved_connection_and_manual_booking_on_stale_settings(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    run, _ = sample(engine)
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    with pytest.raises(SourceError, match="許可リスト"):
        engine.mutate(Command(operation="settings", revision=0, settings={"EPG_URL": "http://unconfigured.test"}))
    engine.mutate(Command(operation="settings", revision=0, settings={"SCAN_INTERVAL": 120}))
    with connect(engine.path) as db:
        _, policy = load(db)
        with pytest.raises(Conflict, match="同期"):
            engine.execute(db, policy, "approve", Command(operation="approve", revision=1, run=run, ids=[8]))


def test_manual_preflight_and_owned_booking_dedupe(tmp_path, monkeypatch):
    from arms.operation import Runtime, sync
    from arms.sources import Epg
    from arms.trial import slot_for

    engine = Engine(tmp_path)
    engine.initialize()
    _, row = sample(engine)
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    import datetime as dt
    start = int(dt.datetime.fromisoformat(row["start_at"]).timestamp()*1000)
    end = int(dt.datetime.fromisoformat(row["end_at"]).timestamp()*1000)
    program = {"id": 8, "name": row["name"], "channelId": 1, "startAt": start, "endAt": end, "isFree": True}
    posts = []

    def handle(request):
        if request.method == "POST":
            posts.append(json.loads(request.content))
            return httpx.Response(201, json={"reserveId": 77})
        responses = {"/api/config":{"recorded":["recorded"],"encode":[]}, "/api/schedules/detail/8":program,
                     "/api/reserves":{"reserves":[],"total":0}, "/api/recorded":{"records":[],"total":0},
                     "/api/recording":{"records":[],"total":0},
                     "/api/tuners":[{"types":["GR"],"isAvailable":True,"isFree":True}]}
        return httpx.Response(200, json=responses[request.url.path])

    runtime = Runtime(tmp_path, "manual")
    runtime.selected = [slot_for(row, program), slot_for(row, program)]
    monkeypatch.setattr(runtime, "storage", lambda: {"ok":True,"free_bytes":200*1024**3,"minimum_free_bytes":1024**3})
    with httpx.Client(transport=httpx.MockTransport(handle)) as client, connect(engine.path) as db:
        epg = Epg(client, "http://recorder.test")
        args = (db, epg, epg, runtime, [row], {8:program}, {1:{"channelType":"GR"}}, "2.10.0")
        assert sync(*args)["submitted"][0]["reserve_id"] == 77
        assert sync(*args)["submitted"] == []
    assert len(posts) == 1
    assert posts[0]["saveOption"]["directory"].startswith("ARMs/")


def test_worker_cancel_marker_without_status_is_reported(tmp_path):
    job = tmp_path / ".qnap-encode-queue" / ("c" * 64)
    job.mkdir(parents=True)
    asset = "ARM/fictional/episode.m2ts"
    (job / "request.json").write_text(json.dumps({"input": asset, "profile": "h265-hq", "size": 99, "mtime": 1}))
    (job / "cancel").touch()
    assert worker_states(tmp_path, {asset: {"size": 99, "mtime_ns": 10**9}})[asset]["state"] == "cancelled"


def test_auto_mode_requires_both_host_opt_ins_and_stop_persists(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    start = Command(operation="start", revision=0, mode="auto")
    with pytest.raises(SourceError, match="予約操作"):
        engine.mutate(start)
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    with pytest.raises(SourceError, match="Auto"):
        engine.mutate(start)
    monkeypatch.setenv("ARMS_ENABLE_AUTO", "1")
    assert engine.mutate(start) == 1
    assert Engine(tmp_path).snapshot()["settings"]["MODE"] == "auto"
    assert engine.mutate(Command(operation="stop", revision=1)) == 2
    restored = Engine(tmp_path).snapshot()
    assert restored["stopped"] and restored["settings"]["MODE"] == "dry-run"


def test_legacy_arm_ts_is_checked_even_if_encoding_was_cancelled(tmp_path, monkeypatch):
    from arms.booking import insert
    from arms.results import reconcile

    engine = Engine(tmp_path)
    engine.initialize()
    slot = {"program_id": 12, "channel_id": 1, "name": "架空の港 #1", "start_ms": 2_000_000, "end_ms": 3_800_000}
    monkeypatch.setenv("ARMS_QNAP_ENABLED", "1")
    monkeypatch.setenv("ARMS_ENCODE_PROFILE", "Fixture")
    monkeypatch.setattr("arms.results.probe_media", lambda *args: True)
    monkeypatch.setattr("arms.results.media_details", lambda *args: {"seconds": 1800})
    with connect(engine.path) as db:
        from arms.booking import save

        entry = insert(db, slot, "trial", 1)
        directory = f"ARM/{entry['token']}"
        save(db, entry, 2, "reserved", directory=directory, reserve_id=77)
        path = directory + "/sample.m2ts"
        ts = {"path":path,"size":99,"media_kind":"recording_ts","recorded_ids":[17]}
        job = tmp_path / ".qnap-encode-queue" / ("c" * 64)
        job.mkdir(parents=True)
        (job / "request.json").write_text(json.dumps({"input":path,"size":99,"profile":"h265-hq"}))
        (job / "cancel").touch()
        record = {"id":17,"programId":12,"channelId":1,"name":slot["name"],
                  "startAt":slot["start_ms"],"endAt":slot["end_ms"]}
        result = reconcile(db, [], [record], [ts], tmp_path, {"free_bytes": 99}, 4_500_000)[0]
        assert result["recorded_id"] == 17 and result["state"] == "review"
        assert result["ts_integrity_verified"] and result["media_details"]["ts"]["seconds"] == 1800
        assert result["qnap_worker"]["state"] == "cancelled" and result.get("mp4_bytes") is None


def test_backup_of_a_wal_database_is_standalone(tmp_path):
    from arms.store import copy_database

    source, backup = tmp_path / "source.sqlite", tmp_path / "backup.sqlite"
    with connect(source) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        publish(db, {"generated_at": datetime.now(JST).isoformat()}, [], [], [])
        copy_database(source, backup)
    with connect(backup, readonly=True) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert db.execute("SELECT count(*) FROM dry_runs").fetchone() == (1,)


def test_ffprobe_ignores_streams_with_unknown_codec_type(tmp_path, monkeypatch):
    from arms.storage import probe_media

    monkeypatch.setattr("arms.storage.child_json", lambda *args: {
        "format": {"format_name":"mpegts","duration":"300","size":"42"},
        "streams":[{"codec_type":"video"},{"codec_type":"audio"},{}],
    })
    assert probe_media(tmp_path, {"path":"fixture.m2ts","size":42}, 300, "mpegts")


@pytest.mark.parametrize(("ts_ok", "mp4_ok", "worker", "quality", "encode"), [
    (True, False, "cancelled", "success", "cancelled"),
    (True, False, "failed", "success", "failed"),
    (True, False, "queued", "success", "queued"),
    (False, True, "done", "success", "success"),
    (False, False, "failed", "corrupt", "failed"),
])
def test_recording_and_encoding_axes_are_independent(tmp_path, monkeypatch, ts_ok, mp4_ok, worker, quality, encode):
    from arms.booking import blocked, insert
    from arms.recording_state import retry_allowed
    from arms.results import check_record
    from arms.trial import slot_for

    engine = Engine(tmp_path)
    engine.initialize()
    _, item = sample(engine)
    start = int(datetime.fromisoformat(item["start_at"]).timestamp() * 1000)
    slot = slot_for(item, {"id": 8, "channelId": 1, "startAt": start, "endAt": start + 1_800_000,
                           "name": item["name"]})
    monkeypatch.setenv("ARMS_ENCODE_PROFILE", "Fixture")
    monkeypatch.setattr("arms.results.probe_media", lambda root, asset, duration, kind: ts_ok if kind == "mpegts" else mp4_ok)
    monkeypatch.setattr("arms.results.media_details", lambda *args: {"seconds": 1800})
    with connect(engine.path) as db:
        entry = insert(db, slot, "trial", 1)
        ts = entry["directory"] + "/test.m2ts"
        mp4 = entry["directory"] + "/test.mp4"
        assets = [{"path": ts, "size": 1, "media_kind": "recording_ts", "recorded_ids": [4]}] if not mp4_ok else []
        if mp4_ok:
            assets.append({"path": mp4, "size": 2, "media_kind": "encoded", "recorded_ids": [4]})
        check_record(db, entry, {"id": 4}, assets, {ts: {"state": worker}}, tmp_path, {"free_bytes": 1}, start + 1_900_000)
        assert (entry["recording_state"], entry["encoding_state"]) == (quality, encode)
        assert retry_allowed(entry) == (quality == "corrupt")
        duplicate = slot | {"program_id": 9, "identity": slot["identity"] | {"confidence": "high"}}
        entry["identity"]["confidence"] = "high"
        assert blocked(duplicate, [entry]) == (quality == "success")

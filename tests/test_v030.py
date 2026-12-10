import asyncio
import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta

import httpx
import pytest

from arms.admin_api import Access
from arms.admin_engine import Command, Engine
from arms.api import app
from arms.discord_bot import deliver, listing, notification
from arms.identity import Identity
from arms.metadata import wikidata
from arms.notices import (acknowledge, dumps, enqueue, lease, materialize_premieres, observe_premieres,
                          report_due, season_rows, signal, storage_status)
from arms.operation import recording_plan
from arms.policy import load
from arms.preferences import load_catalog, resolution
from arms.safety import DEFAULTS
from arms.sources import JST, SourceError
from arms.store import SCHEMA, connect, copy_database, publish

A = "epg:架空作品"
NOW = int(datetime(2026, 12, 3, 12, tzinfo=JST).timestamp())
IDENTITY = Identity("架空作品", "架空作品", "", "1", "到着", "standard", "2026", False,
                    confidence="high", episodes=("1",))


def insert_work(db, work=A, title="架空作品"):
    db.execute("INSERT INTO catalog_works(id,title) VALUES (?,?)", (work, title))


def test_catalog_migrates_legacy_and_backup_rollback_preserves_ledger(tmp_path):
    original = tmp_path / "legacy.sqlite"
    with sqlite3.connect(original) as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO arm_attempts VALUES ('previous','trial','{}')")
        db.execute("INSERT INTO admin_config VALUES (1,2,?)", (dumps({"works": {A: {"included": False}}}),))
    backup = tmp_path / "backup.sqlite"
    copy_database(original, backup)
    for _ in range(2):
        with connect(original) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 5
            assert db.execute("SELECT token FROM arm_attempts").fetchone()[0] == "previous"
            _, policy = load(db)
            assert resolution(policy | {"catalog": load_catalog(db)}, IDENTITY)[0] == "exclude"
    with connect(backup, readonly=True) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("policy_value, expected", [
    ("automatic", "exclude"), ("record", "record"), ("favorite", "favorite"), ("priority", "priority"),
    ("low", "low"), ("exclude", "exclude"),
])
def test_individual_preferences_override_series_and_child_filter(policy_value, expected):
    catalog = {"works": {A: {"policy": policy_value, "series": "group"}},
               "series": {"group": {"policy": "exclude"}},
               "observations": {A: {"operator": {"facts": [
                   {"kind": "age", "value": "幼児・子供向け", "confidence": "high"}]}}},
               "attributes": {"age:幼児・子供向け": "exclude"}}
    policy = {"works": {}, "catalog": catalog}
    assert resolution(policy, IDENTITY)[0] == expected
    catalog["series"] = {}
    assert resolution(policy, IDENTITY)[0] == expected
    catalog["observations"][A]["operator"]["facts"][0]["confidence"] = "medium"
    if policy_value == "automatic":
        assert resolution(policy, IDENTITY)[0] == "automatic"


def test_first_episode_requires_confirmed_single_episode_and_keeps_manual_episode_controls():
    policy = {"works": {}, "catalog": {"works": {A: {"policy": "record", "scope": "first"}}}}
    assert resolution(policy, IDENTITY)[0] == "record"
    assert resolution(policy, replace(IDENTITY, bundled=True))[0] == "exclude"
    assert resolution(policy, replace(IDENTITY, confidence="low"))[0] == "exclude"
    assert resolution(policy, replace(IDENTITY, episode="2"), True)[0] == "record"
    assert resolution(policy, IDENTITY, False)[0] == "exclude"


def slot(pid, group, start, rank=3):
    ident = vars(replace(IDENTITY, episode=str(group), episodes=(str(group),), subtitle=f"話 {group}"))
    return {"program_id": pid, "episode_group": group, "name": "架空作品", "classification": "anime",
            "identity": ident, "decision": "candidate", "channel_id": 1, "channel": "架空放送",
            "channel_type": "GR", "start_at": datetime.fromtimestamp(start/1000, JST).isoformat(),
            "end_at": datetime.fromtimestamp((start+1_800_000)/1000, JST).isoformat(),
            "is_free": True, "evidence": [], "preference": {"rank": rank}, "access": {"eligibility": "eligible", "type": "free"}}


def programs(rows):
    return {r["program_id"]: {"id": r["program_id"], "channelId": r["channel_id"],
                             "startAt": int(datetime.fromisoformat(r["start_at"]).timestamp()*1000),
                             "endAt": int(datetime.fromisoformat(r["end_at"]).timestamp()*1000),
                             "name": r["name"]} for r in rows}


def test_plan_prefers_feasible_rare_slots_and_excludes_beyond_horizon():
    base = NOW * 1000 + 3_600_000
    rows = [slot(1, 1, base), slot(2, 1, base + 3_600_000),
            slot(3, 2, base), slot(4, 2, base + 25*3_600_000)]
    report = recording_plan(rows, programs(rows), [], [["GR"]], {1: {"channelType": "GR"}}, NOW*1000, [])
    assert report["selected"] == [3, 2]
    assert report["held"][4] == "outside_booking_horizon"
    assert report["after"]["episode_estimate"] >= report["before"]["episode_estimate"]
    rows[1]["access"]["eligibility"] = "review"
    report = recording_plan(rows, programs(rows), [], [["GR"]], {1: {"channelType": "GR"}}, NOW*1000, [])
    assert report["held"][2] == "channel_unavailable"
    assert len(report["selected"]) == 1


def test_preference_ranking_applies_to_shared_budget_without_displacing_existing_booking(monkeypatch):
    monkeypatch.setenv("ARMS_AUTO_DAILY_COUNT", "1")
    base = NOW * 1000 + 3_600_000
    rows = [slot(1, 1, base), slot(2, 2, base + 3_600_000, 0)]
    plan = recording_plan(rows, programs(rows), [], [["GR"]], {1: {"channelType": "GR"}}, NOW*1000, [])
    assert plan["selected"] == [2]
    assert plan["held"][1] == "daily_recording_count"
    old = {"id": 50, "startAt": base + 3_600_000, "endAt": base + 5_400_000, "channelId": 1}
    plan = recording_plan(rows, programs(rows), [old], [["GR"]], {1: {"channelType": "GR"}}, NOW*1000, [])
    assert plan["selected"] == [1]


def test_season_separates_epg_external_and_unconfirmed_schedule(tmp_path):
    titles = {tid: {"Title": "架空" + tid, "Cat": "1", "FirstYear": "2026", "FirstMonth": "12"}
              for tid in ("21", "22", "23")}
    base = NOW * 1000 + 3_600_000
    row = slot(1, 1, base)
    row["identity"]["tid"] = "21"
    row["work_id"] = "syoboi:21"
    air = [{"TID": tid, "Count": "1", "ChID": "1", "StTime": row["start_at"]} for tid in ("21", "22")]
    with connect(tmp_path / "arm.sqlite") as db, db:
        observe_premieres(db, [row], ([{"ChID": "1", "ChName": "架空局"}], air, titles))
        _, policy = load(db)
        season = {row["id"]: row for row in season_rows(db, NOW, load_catalog(db), policy)}
        assert season["syoboi:21"]["source"] == "epg"
        assert season["syoboi:22"]["reception"] == "unknown"
        assert season["syoboi:23"]["start"] is None
        assert "EPG放送予定未確認" in listing("season", {"rows": [season["syoboi:22"]], "label": "今期", "status": {}})


def test_reminder_once_with_minimum_gap_after_original_delivery(tmp_path):
    with connect(tmp_path / "arm.sqlite") as db, db:
        row = {"id": "event", "state": "unanswered", "policy": None, "policy_source": "work",
               "start": datetime.fromtimestamp(NOW + 25 * 3600, JST).isoformat(),
               "first_detected": datetime.fromtimestamp(NOW, JST).isoformat()}
        materialize_premieres(db, [row], NOW, {}, 1)
        first = lease(db, NOW)
        assert acknowledge(db, first["id"], first["lease"], "sent", NOW, "1")
        materialize_premieres(db, [row], NOW + 3600, {}, 1)
        assert not lease(db, NOW + 3600)
        materialize_premieres(db, [row], NOW + 4 * 3600, {"SEASON_REMINDER": False}, 1)
        assert not lease(db, NOW + 4 * 3600)
        materialize_premieres(db, [row], NOW + 5 * 3600, {}, 1)
        second = lease(db, NOW + 5 * 3600)
        assert second["kind"] == "reminder"
        assert acknowledge(db, second["id"], second["lease"], "sent", NOW + 5 * 3600, "2")
        materialize_premieres(db, [row], NOW + 7 * 3600, {}, 1)
        assert not lease(db, NOW + 7 * 3600)


def test_crashed_sender_reconciliation_and_stale_receipt(tmp_path):
    path = tmp_path / "db"
    with connect(path) as db, db:
        item = enqueue(db, "stable", "result", {}, NOW)
        assert enqueue(db, "stable", "result", {}, NOW) == item
        first = lease(db, NOW)
        assert lease(db, NOW + 60) is None
    with connect(path) as db, db:
        retry = lease(db, NOW + 180)
        assert retry["reconcile"]
        assert retry["lease"] != first["lease"]
        assert not acknowledge(db, item, first["lease"], "retry", NOW + 180)
        assert acknowledge(db, item, retry["lease"], "sent", NOW + 180, "100")
        assert lease(db, NOW + 360) is None


def test_durable_alert_dedup_and_recovery_and_idle_worker(tmp_path):
    with connect(tmp_path / "db") as db, db:
        for when, level in ((0, "ok"), (20, "worker_not_running"), (40, "worker_not_running"), (60, "ok")):
            signal(db, "worker", level, NOW + when, {"kind": "incident", "notify_initial": True})
        assert [json.loads(row[0])["value"] for row in db.execute("SELECT payload FROM notification_outbox ORDER BY due")] == [
            "worker_not_running", "ok"]


@pytest.mark.parametrize("free,expected", [(2_000, "ok"), (1_500, "caution"), (1_000, "warning"), (600, "danger")])
def test_storage_levels_use_projected_space_and_guard_distinct_from_notifications(free, expected):
    assert storage_status({"storage": {"total_bytes": 5 * 10**12}, "storage_projection": {"additional_bytes": 10**9}},
                          {"free_bytes": free * 10**9}, DEFAULTS, {})["status"] == expected


def test_storage_floor_remains_visible_when_worker_capacity_is_unavailable():
    report = {"storage": {"total_bytes": 5 * 10**12, "minimum_free_bytes": 20 * 2**30}}
    status = storage_status(report, {}, DEFAULTS, {})
    assert status["status"] == "unknown"
    assert status["floor"] == 750 * 10**9


def test_daily_timezone_and_gating():
    now = int(datetime(2026, 12, 3, 20, 3, tzinfo=JST).timestamp())
    assert report_due({}, now) is None
    assert report_due({"DISCORD_DAILY_ENABLED": True}, now).day == 3
    assert report_due({"DISCORD_DAILY_ENABLED": True, "DISCORD_TIMEZONE": "UTC"}, now) is None


def test_metadata_checks_title_year_and_keeps_raw_genre_out_of_age_rules():
    def value(raw_type, data):
        return {"rank": "normal", "mainsnak": {"datavalue": {"type": raw_type, "value": data}}}
    claims = {"P580": [value("time", {"time": "+2026-10-10T00:00:00Z", "precision": 11})],
              "P136": [value("wikibase-entityid", {"entity-type": "item", "id": "Q9"})]}
    fixture = {"entities": {"Q111": {"labels": {"ja": {"value": "架空作品"}}, "claims": claims}}}
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=fixture))) as client:
        row = wikidata(client, "Q111", "架空作品", 2026)
        assert row["provider_claims"]["genre"] == ["Q9"]
        assert not row["provider_claims"]["age"] and not row["facts"]
        with pytest.raises(SourceError):
            wikidata(client, "Q111", "架空作品", 2010)
        with pytest.raises(SourceError):
            wikidata(client, "Q111", "架空作品　映画版", 2026)


def test_gateway_delivery_protocol_with_mock_and_no_mentions():
    async def run():
        requests = []
        def remote(request):
            assert request.url.path == "/api/v10/channels/22/messages"
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "99"})
        def engine(request):
            assert json.loads(request.content)["state"] == "sent"
            return httpx.Response(200)
        async with httpx.AsyncClient(base_url="https://discord.test/api/v10",transport=httpx.MockTransport(remote)) as discord:
            async with httpx.AsyncClient(base_url="http://engine.test/internal/discord/",transport=httpx.MockTransport(engine)) as api:
                await deliver(api, discord, {"guild":"11","channel":"22"},
                              {"id":"a"*24,"kind":"result","reconcile":False,"lease":"b"*32,
                               "payload":{"target":"録画","name":"@everyone","value":"success","at":NOW}})
        assert requests == [notification({"id":"a"*24,"kind":"result",
                                         "payload":{"target":"録画","name":"@everyone","value":"success","at":NOW}})]
        assert requests[0]["allowed_mentions"] == {"parse":[]}
        assert requests[0]["enforce_nonce"]
    asyncio.run(run())


def test_discord_api_auth_permissions_actions_and_old_buttons(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    secret = tmp_path / "fixture.secret"
    secret.write_text("fictional-internal-secret-for-tests-only")
    for key, value in {"DISCORD_API_SECRET_FILE": str(secret), "DISCORD_EXTERNAL_ALERTS": "epg,tuner,worker",
                       "DISCORD_GUILD": "11", "DISCORD_CHANNEL": "22",
                       "DISCORD_USERS": "33"}.items():
        monkeypatch.setenv("ARMS_"+key, value)
    monkeypatch.setattr(app.state, "management", (engine, Access("https://manager.test", "fixture-only-password")), raising=False)
    now = int(datetime.now(JST).timestamp())
    start = datetime.fromtimestamp(now + 2 * 3600, JST)
    with connect(engine.path) as db, db:
        insert_work(db)
        raw = {"title":"架空作品","start":start.isoformat(),"release_month":start.isoformat(),
               "first_detected":datetime.fromtimestamp(now,JST).isoformat(),"source":"syoboi",
               "reception":"unknown","confidence":"external_only","season":"1"}
        db.execute("INSERT INTO premieres VALUES ('fake',?,?)", (A, dumps(raw)))
        publish(db, {"generated_at": datetime.fromtimestamp(now,JST).isoformat()}, [], [], [])
    async def run():
        actor = {"guild":"11","channel":"22","user":"33"}
        headers = {"Authorization": "Bearer " + secret.read_text()}
        async with httpx.AsyncClient(base_url="http://engine.test", transport=httpx.ASGITransport(app=app)) as api:
            assert (await api.post("/internal/discord/query", json=actor | {"command":"season"})).status_code == 403
            assert (await api.post("/internal/discord/query", headers=headers,
                                   json=actor | {"command":"season","user":"44"})).status_code == 403
            target = {"guild":"11","channel":"22"}
            item = (await api.post("/internal/discord/lease", headers=headers, json=target)).json()["item"]
            assert item["kind"] == "premiere"
            ack = target | {"id":item["id"],"lease":item["lease"],"state":"sent","message":"55"}
            assert (await api.post("/internal/discord/receipt", headers=headers, json=ack)).status_code == 200
            # Unrelated configuration changes must not invalidate this work's buttons.
            with connect(engine.path) as db, db:
                revision, policy = load(db)
                db.execute("INSERT OR REPLACE INTO admin_config VALUES (1,?,?)", (revision + 1, dumps(policy)))
            choice = actor | {"notice":item["id"],"interaction":"65","action":"later"}
            assert (await api.post("/internal/discord/choice", headers=headers, json=choice)).status_code == 200
            rows = (await api.post("/internal/discord/query", headers=headers, json=actor | {"command":"new"})).json()["rows"]
            assert rows[0]["state"] == "unanswered"
            choice |= {"interaction":"66","action":"first"}
            assert (await api.post("/internal/discord/choice", headers=headers, json=choice)).status_code == 200
            assert (await api.post("/internal/discord/choice", headers=headers, json=choice)).json()["status"] == "already_applied"
            assert (await api.post("/internal/discord/choice", headers=headers, json=choice | {"interaction":"67"})).json()["status"] == "already_applied"
            conflict = await api.post("/internal/discord/choice", headers=headers, json=choice | {"interaction":"68", "action":"ignore"})
            assert conflict.status_code == 409
            assert "録画（第1話だけ）" in conflict.json()["detail"]
    asyncio.run(run())
    assert Engine(tmp_path).snapshot()["catalog"]["works"][A]["scope"] == "first"


def test_auto_submits_the_same_selected_slot_as_preview(tmp_path, monkeypatch):
    from arms.operation import Runtime, sync
    from arms.sources import Epg

    monkeypatch.setenv("ARMS_ENABLE_AUTO", "1")
    monkeypatch.setenv("ARMS_AUTO_DAILY_COUNT", "1")
    monkeypatch.setattr("arms.operation.utc_ms", lambda: NOW * 1000)
    monkeypatch.setattr("arms.operation.observe", lambda *_: {"reason": None})
    monkeypatch.setattr(Runtime, "storage", lambda self: {"ok": True, "free_bytes": 10**13, "minimum_free_bytes": 0})
    monkeypatch.delenv("ARMS_ENCODE_PROFILE", raising=False)
    start = NOW * 1000 + 3_600_000
    rows = [slot(1, 1, start), slot(2, 2, start + 3_600_000, 0)]
    epg_programs = programs(rows)
    for program in epg_programs.values():
        program["isFree"] = True
    posts = []
    responses = {"/api/config": {"recorded": ["recorded"], "encode": []},
                 "/api/reserves": {"total": 0, "reserves": []},
                 "/api/recorded": {"total": 0, "records": []},
                 "/api/recording": {"total": 0, "records": []},
                 "/api/tuners": [{"isAvailable": True, "isFree": True, "types": ["GR"]}],
                 **{f"/api/schedules/detail/{pid}": value for pid, value in epg_programs.items()}}

    def respond(request):
        if request.method == "POST":
            posts.append(json.loads(request.content)["programId"])
            return httpx.Response(201, json={"reserveId": 91})
        return httpx.Response(200, json=responses[request.url.path])

    with connect(tmp_path / "arm.sqlite") as db, httpx.Client(transport=httpx.MockTransport(respond)) as client:
        epg = Epg(client, "http://epg.test")
        channels = {1: {"channelType": "GR"}}
        preview = recording_plan(rows, epg_programs, [], [["GR"]], channels, NOW * 1000, [])
        dry = sync(db, epg, epg, Runtime(tmp_path), rows, epg_programs, channels, "2.10.0", preview)
        assert dry["gate"] == "dry_run" and not posts
        live = sync(db, epg, epg, Runtime(tmp_path, "auto"), rows, epg_programs, channels, "2.10.0", preview)
        assert posts == preview["selected"] == [2]
        assert live["submitted"] == [{"program_id": 2, "state": "reserved", "reserve_id": 91}]


def test_external_health_reports_stale_without_disclosing_details(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    monkeypatch.setattr(app.state, "management", (engine, Access("https://manager.test", "fixture-only-password")), raising=False)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://manager.test") as client:
            stale = await client.get("/health/recorder")
            assert stale.status_code == 503 and stale.json() == {"status": "stale"}
            with connect(engine.path) as db:
                publish(db, {"generated_at": datetime.now(JST).isoformat()}, [], [], [])
            assert (await client.get("/health/recorder")).json() == {"status": "ok"}
    asyncio.run(run())


def test_syoboi_retry_after_survives_restarting_the_adapter(tmp_path):
    from arms.sources import Calendar

    path = tmp_path / "legacy.sqlite"
    calls = []

    def throttle(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "7200"})

    with httpx.Client(transport=httpx.MockTransport(throttle)) as client:
        with connect(path) as db:
            first = Calendar(client, db)
            assert first.lookup("ChLookup", "ChItem", 600) == []
        with connect(path) as db:
            second = Calendar(client, db)
            assert second.lookup("TitleLookup", "TitleItem", 600, TID="300") == []
    assert len(calls) == 1


def test_auto_resume_never_clears_existing_book_stop(tmp_path, monkeypatch):
    from arms.operation import stop

    engine = Engine(tmp_path)
    engine.initialize()
    secret = tmp_path / "fixture.secret"
    secret.write_text("fictional-discord-api-control-secret")
    monkeypatch.setattr(app.state, "management", (engine, Access("https://manager.test", "fixture-only-password")), raising=False)
    for key, value in {"DISCORD_API_SECRET_FILE": str(secret), "DISCORD_GUILD": "11", "DISCORD_CHANNEL": "22",
                       "DISCORD_USERS": "33", "ENABLE_AUTO": "1"}.items():
        monkeypatch.setenv("ARMS_" + key, value)
    stop(tmp_path)
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO admin_config VALUES(1,6,?)", (dumps({"settings":{"MODE":"auto","DISCORD_PAUSED":True}}),))

    async def run():
        body = {"guild":"11","channel":"22","user":"33","revision":6,"interaction":"44","action":"resume"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://manager.test") as client:
            result = await client.post("/internal/discord/autocontrol", json=body,
                                       headers={"Authorization": "Bearer " + secret.read_text()})
            assert result.status_code == 409
    asyncio.run(run())
    assert (tmp_path / "STOP_BOOKING").exists()
    assert engine.snapshot()["settings"]["DISCORD_PAUSED"]

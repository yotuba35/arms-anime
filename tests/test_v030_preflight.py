import asyncio
import json
from datetime import datetime

import httpx
import pytest

from arms.admin_api import Access
from arms.admin_engine import Engine
from arms.api import app
from arms.discord_routes import configured_routes
from arms.identity import Identity
from arms.notices import acknowledge, enqueue, lease, materialize_status, signal
from arms.preferences import resolution
from arms.safety import DEFAULTS, observe
from arms.sources import JST
from arms.store import connect


def env(monkeypatch, **settings):
    for setting, value in settings.items():
        monkeypatch.setenv(f"ARMS_DISCORD_{setting}", value)


def fixture(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    secret = tmp_path / "discord-fixture"
    secret.write_text("long-fictional-preflight-secret-for-authentication")
    env(monkeypatch, API_SECRET_FILE=str(secret), GUILD="11", CHANNEL="22", USERS="33", EXTERNAL_ALERTS="epg,tuner,worker,storage")
    monkeypatch.setattr(app.state, "management", (engine, Access("https://manager.test", "fixture-access-password")), raising=False)
    headers = {"Authorization": "Bearer " + secret.read_text()}
    return engine, headers


def test_all_channel_roles_can_share_a_channel(monkeypatch):
    env(monkeypatch, GUILD="11", CHANNEL="22", TEST_CHANNEL="22", USERS="33, 44")
    route = configured_routes()
    assert route.poll_channel == "22"
    assert {route.channel_for(kind) for kind in ("premiere", "result", "daily", "incident", "storage", "test")} == {"22"}
    assert route.command_channels == route.choice_channels == route.delivery_channels == {"22"}
    assert route.users == {"33", "44"}


def test_separate_destinations_roles_and_pinned_receipt(tmp_path, monkeypatch):
    engine, headers = fixture(tmp_path, monkeypatch)
    env(monkeypatch, OPERATIONS_CHANNEL="22", PREMIERE_CHANNEL="23", REPORT_CHANNEL="24", WARNING_CHANNEL="25",
        TEST_CHANNEL="26", EXTERNAL_ALERTS="epg,tuner,worker")
    now = int(datetime.now(JST).timestamp())
    with connect(engine.path) as db, db:
        for kind in ("premiere", "continuation", "result", "daily", "incident", "storage"):
            enqueue(db, "route-"+kind, kind, {"id": "fixture", "state": "selected"}, now)
        # Pending premiere and daily messages are subject to policy and approval revalidation.
        db.execute("UPDATE notification_outbox SET state='check' WHERE kind IN ('premiere','daily')")

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://manager.test") as api:
            async def post(path, channel, payload=None):
                return await api.post("/internal/discord/"+path, headers=headers,
                                      json={"guild":"11","channel":channel} | (payload or {}))
            assert (await post("query","23",{"user":"33","command":"today"})).status_code == 403
            assert (await post("query","26",{"user":"33","command":"today"})).status_code == 403
            assert (await post("query","22",{"user":"33","command":"today"})).status_code == 200
            assert (await post("choice","25",{"user":"33","choice":"series","interaction":"6","notice":"f"*24})).status_code == 422
            assert (await post("choice","25",{"user":"33","action":"series","interaction":"6","notice":"f"*24})).status_code == 403
            assert (await post("lease","25")).status_code == 403
            seen = {}
            for _ in range(6):
                item = (await post("lease","22")).json()["item"]
                target = item["destination"]["channel"]
                seen[item["kind"]] = target
                ack = {"id":item["id"],"lease":item["lease"],"state":"sent","message":"7"}
                assert (await post("receipt","26",ack)).status_code == 403
                assert (await post("receipt",target,ack)).status_code == 200
            assert seen == {"premiere":"23","continuation":"23","result":"24","daily":"24","incident":"25","storage":"25"}
            assert (await post("lease","22")).json()["item"] is None
    asyncio.run(run())


def test_test_daily_is_idempotent_and_confined_to_test_channel(tmp_path, monkeypatch):
    engine, headers = fixture(tmp_path, monkeypatch)
    env(monkeypatch, TEST_ONLY="1", ALLOW_TEST="1", TEST_CHANNEL="26", REPORT_CHANNEL="24")
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://manager.test") as api:
            async def post(path, channel, payload=None):
                return await api.post("/internal/discord/"+path, headers=headers,
                                      json={"guild":"11","channel":channel} | (payload or {}))
            payload = {"user":"33","interaction":"77","variant":"daily"}
            assert (await post("test-notice","22",payload)).status_code == 403
            first = (await post("test-notice","26",payload)).json()
            assert (await post("test-notice","26",payload)).json() == first
            item = (await post("lease","26")).json()["item"]
            assert item["destination"]["channel"] == "26" and item["kind"] == "test_daily"
            assert (await post("lease","26")).json()["item"] is None
    asyncio.run(run())


def test_correlated_worker_and_capacity_signals_have_one_owner(tmp_path):
    report = {"tuners": [["GR"]]}
    monitor = {"reason": "worker_nfs_unavailable"}
    summary = {"fresh": True, "storage":{"status":"danger"},
               "safety":{"reason":"worker_nfs_unavailable","monitor":monitor}}
    with connect(tmp_path/"db") as db, db:
        materialize_status(db,report,summary,[],100,{"DISCORD_EXTERNAL_ALERTS":"worker,storage"})
        assert list(db.execute("SELECT kind FROM notification_outbox")) == []
        materialize_status(db,report,summary,[],120,{})
        events = [json.loads(raw) for (raw,) in db.execute("SELECT payload FROM notification_outbox")]
        assert sorted(event["target"] for event in events) == ["NAS","worker"]
        materialize_status(db,report,summary,[],140,{})
        assert db.execute("SELECT count(*) FROM notification_outbox").fetchone()[0] == 2


def test_external_probes_independent_of_engine_and_bot(tmp_path, monkeypatch):
    # The supervisor owns its own state and its webhook. Neither ARMs app is a dependency.
    now = int(datetime.now(JST).timestamp())
    monitor = tmp_path/"qnap-fixture"
    monkeypatch.setenv("ARMS_WORKER_MONITOR_FILE", str(monitor))
    sent = []
    healthy = True

    def prepare_worker(ts, nfs):
        monitor.write_text(json.dumps({"checked_at":datetime.fromtimestamp(ts,JST).isoformat(),
            "nfs":nfs,"vaapi_device":"/fixture","worker":"running","ok":nfs,"errors":[],
            "queue":{"pending":0,"working":0},"free_bytes":10**12}))

    def remote(request):
        if request.url.host == "engine.test":
            if not healthy:
                raise httpx.ConnectError("fixture service stopped", request=request)
            return httpx.Response(200)
        sent.append(json.loads(request.content))
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(remote)) as client, connect(tmp_path/"external.db") as db, db:
        for seconds, online, nfs in ((0,True,True),(60,False,False),(120,False,False),(180,True,True)):
            healthy = online
            ts = now + seconds
            prepare_worker(ts, nfs)
            try:
                client.get("http://engine.test/health/recorder").raise_for_status()
                state = "ok"
            except httpx.HTTPError:
                state = "engine_unreachable"
            signal(db, "epg", state, ts, {"kind":"incident","target":"engine","notify_initial":True})
            worker = observe(DEFAULTS,ts*1000)["reason"] or "ok"
            signal(db, "worker", worker, ts, {"kind":"incident","target":"qnap","notify_initial":True})
            while item := lease(db, ts):
                result = client.post("https://webhook.test/fixture",json=item["payload"])
                assert result.status_code == 204
                assert acknowledge(db,item["id"],item["lease"],"sent",ts)
        assert observe(DEFAULTS,(now+361)*1000)["reason"] == "worker_monitor_stale"
    by_service = {key:[row["value"] for row in sent if row["target"] == key] for key in ("engine","qnap")}
    assert by_service == {"engine":["engine_unreachable","ok"],"qnap":["worker_nfs_unavailable","ok"]}


@pytest.mark.parametrize(("title","tag","level","expected"),[
    ("しまじろうのわお！","幼児・子供向け","high","exclude"),
    ("しまころ","幼児・子供向け","medium","automatic"),
    ("真・侍伝 YAIBA","少年漫画","high","automatic"),
    ("アン・シャーリー","幅広い視聴者","high","automatic"),
    ("ドラえもん","家族向け","high","automatic"),
    ("仮の作品","全年齢","high","automatic"),
    ("仮の作品","幼児・子供向け","low","automatic"),
])
def test_audience_policy_rejects_age_guesswork(title,tag,level,expected):
    identity=Identity(title,title,"","1","","standard","2026",False,confidence="high")
    work="epg:"+title
    catalog={"works":{work:{}}, "observations":{work:{"fixture":{"facts":[
        {"kind":"age","value":tag,"confidence":level}]}}}, "attributes":{"age:幼児・子供向け":"exclude"}}
    assert resolution({"catalog":catalog,"works":{}},identity)[0] == expected


def test_conflicting_audience_evidence_keeps_the_work_as_a_candidate():
    title = "分類確認用の架空作品"
    identity = Identity(title, title, "", "1", "", "standard", "2026", False, confidence="high")
    work = "epg:" + title
    attrs = {"age:幼児・子供向け": "exclude"}
    evidence = {
        "operator": {"facts": [{"kind": "age", "value": "幼児・子供向け", "confidence": "high"}]},
        "second": {"facts": [{"kind": "age", "value": "幅広い視聴者", "confidence": "high"}]},
    }
    catalog = {"works": {work: {}}, "observations": {work: evidence}, "attributes": attrs}
    assert resolution({"catalog": catalog, "works": {}}, identity)[0] == "automatic"

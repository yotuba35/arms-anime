import json
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta

import pytest

from arms.admin_engine import Command, Conflict, Engine
from arms.identity import parse, key
from arms.merge import canonical, duplicate_candidates, effective_policy, project_rows
from arms.notices import morning_items, season_rows
from arms.policy import WorkCatalog, load, episode_key
from arms.preferences import load_catalog, work_preference
from arms.sources import JST, SourceError
from arms.store import connect, encode, publish
from arms.webdata import report_context
from arms.discord_api import booked

SOURCE = "epg:星降る港"
TARGET = "syoboi:123"


@pytest.fixture
def engine(tmp_path):
    engine = Engine(tmp_path)
    engine.initialize()
    now = datetime.now(JST)
    identity = asdict(parse("星降る港 #1")) | {"confidence": "high"}
    future = now + timedelta(hours=3)
    with connect(engine.path) as db, db:
        db.executemany("INSERT INTO catalog_works(id,title,policy,scope) VALUES (?,?,?,?)",
                       [(SOURCE, "星降る港", "favorite", "first"), (TARGET, "星降る港", None, None)])
        db.executemany("INSERT INTO catalog_seasons VALUES (?,?)", [(SOURCE, ""), (TARGET, "")])
        db.executemany("INSERT INTO catalog_episodes VALUES (?,?,?,?)", [(SOURCE, "", "1", "港"), (TARGET, "", "2", "海")])
        for work, facts in [(SOURCE, [{"kind": "genre", "value": "SF", "confidence": "high"}]),
                            (TARGET, [{"kind": "age", "value": "全年齢", "confidence": "high"}])]:
            db.execute("INSERT INTO catalog_observations VALUES (?,'operator',?,?)", (work, encode({"facts": facts}), now.isoformat()))
            data = {"title": "星降る港", "start": future.isoformat(), "release_month": now.replace(day=1).isoformat(),
                    "first_detected": now.isoformat(), "source": "epg", "reception": "eligible", "confidence": "high", "season": ""}
            db.execute("INSERT INTO premieres VALUES (?,?,?)", (work, work, encode(data)))
        row = {"program_id": 10, "name": "星降る港 #2", "work_id": TARGET, "identity": identity | {"tid": "123", "episode": "2", "episodes": ["2"]},
               "classification": "anime", "decision": "candidate", "start_at": future.isoformat(), "end_at": (future + timedelta(minutes=30)).isoformat()}
        publish(db, {"generated_at": now.isoformat()}, [row], [], [], [])
        history = {"id": 8, "programId": 9, "name": "星降る港 #1", "identity": identity, "status": "recorded", "startAt": int(now.timestamp()*1000)}
        db.execute("INSERT INTO recording_history VALUES (8,1,?)", (encode(history),))
        attempt = {"token": "one", "work_id": SOURCE, "identity": identity, "name": "星降る港 #1", "state": "reserved", "reserve_id": 8,
                   "start_ms": int(future.timestamp()*1000), "end_ms": int((future+timedelta(minutes=30)).timestamp()*1000), "program_id": 9}
        db.execute("INSERT INTO arm_attempts VALUES ('one','auto',?)", (encode(attempt),))
        policy = {"settings": {}, "works": {SOURCE: {"included": False}}, "aliases": {},
                  "episodes": {episode_key(SOURCE, "", "1"): False}, "programs": {}, "titles": {}}
        db.execute("INSERT INTO admin_config VALUES (1,0,?)", (encode(policy),))
    return engine


def command(engine, operation, **fields):
    revision = engine.snapshot()["revision"]
    return engine.mutate(Command(operation=operation, revision=revision, **fields))


def recording_tables(engine):
    with connect(engine.path, readonly=True) as db:
        return {name: db.execute("SELECT * FROM " + name).fetchall() for name in
                ("arm_attempts", "arm_events", "arm_control", "recording_history", "file_inventory")}


def test_merge_all_views_and_unmerge_preserve_data(engine, monkeypatch):
    monkeypatch.setenv("ARMS_DEMO", "1")
    before = recording_tables(engine)
    snapshot = engine.snapshot()
    candidate, = snapshot["duplicate_candidates"]
    assert candidate["target"]["id"] == TARGET and candidate["recommended"]
    assert candidate["source"]["collected"] == 1
    assert len(report_context(engine.root, "library")["works"]) == 2
    command(engine, "merge", work=SOURCE, target=TARGET)
    snapshot = engine.snapshot()
    assert not snapshot["duplicate_candidates"]
    assert set(snapshot["catalog"]["works"]) == {TARGET}
    assert snapshot["catalog"]["works"][TARGET]["policy"] == "favorite"
    assert snapshot["catalog"]["works"][TARGET]["scope"] == "first"
    assert {fact["value"] for fact in snapshot["catalog"]["observations"][TARGET]["operator"]["facts"]} == {"SF", "全年齢"}
    assert {row["work"] for row in snapshot["library_history"] + snapshot["library_episodes"]} == {TARGET}
    assert snapshot["episodes"][episode_key(TARGET, "", "1")] is False
    assert snapshot["works"][TARGET]["included"] is False
    assert snapshot["bookings"][0]["work_id"] == TARGET
    work, = report_context(engine.root, "library")["works"]
    assert (work["observed"], work["collected"]) == (2, 1)
    with connect(engine.path, readonly=True) as db:
        _, policy = load(db)
        catalog = load_catalog(db)
        rows = season_rows(db, int(datetime.now(JST).timestamp()), catalog, policy)
        assert len(rows) == 1 and rows[0]["work"] == TARGET and rows[0]["policy"] == "favorite"
        ledger = booked(db)
        assert ledger[0]["work_id"] == TARGET
        items = morning_items(ledger, 0, 10**15)
        assert items[0]["title"] == "星降る港"
    command(engine, "unmerge", work=SOURCE)
    snapshot = engine.snapshot()
    assert set(snapshot["catalog"]["works"]) == {SOURCE, TARGET}
    assert snapshot["catalog"]["works"][TARGET]["policy"] is None
    assert snapshot["catalog"]["works"][SOURCE]["policy"] == "favorite"
    assert snapshot["merge_history"][0]["active"] is False
    assert len(report_context(engine.root, "library")["works"]) == 2
    assert recording_tables(engine) == before


def test_destination_explicit_policy_and_episode_win(engine):
    with connect(engine.path) as db, db:
        db.execute("UPDATE catalog_works SET policy='exclude',scope='all' WHERE id=?", (TARGET,))
        revision, policy = load(db)
        policy["episodes"][episode_key(TARGET, "", "1")] = True
        db.execute("UPDATE admin_config SET payload=?", (encode(policy),))
    command(engine, "merge", work=SOURCE, target=TARGET)
    state = engine.snapshot()
    assert state["catalog"]["works"][TARGET]["policy"] == "exclude"
    assert state["catalog"]["works"][TARGET]["scope"] == "all"
    assert state["episodes"][episode_key(TARGET, "", "1")] is True
    command(engine, "unmerge", work=SOURCE)
    assert engine.snapshot()["catalog"]["works"][TARGET]["policy"] == "exclude"


def test_independent_and_dependent_unmerges(engine):
    with connect(engine.path) as db, db:
        db.executemany("INSERT INTO catalog_works(id,title) VALUES (?,?)", [("third", "第三"), ("fourth", "第四"), ("fifth", "第五")])
    command(engine, "merge", work=SOURCE, target=TARGET)
    command(engine, "merge", work="fourth", target="fifth")
    command(engine, "merge", work=TARGET, target="third")
    with pytest.raises(SourceError, match="先に"):
        command(engine, "unmerge", work=SOURCE)
    command(engine, "unmerge", work="fourth")
    command(engine, "unmerge", work=TARGET)
    command(engine, "unmerge", work=SOURCE)
    assert engine.snapshot()["aliases"] == {}


def test_reject_self_cycle_stale_and_legacy_unmerge(engine):
    with pytest.raises(SourceError):
        command(engine, "merge", work=SOURCE, target=SOURCE)
    command(engine, "merge", work=SOURCE, target=TARGET)
    with pytest.raises(Conflict):
        engine.mutate(Command(operation="unmerge", revision=0, work=SOURCE))
    with pytest.raises(SourceError):
        command(engine, "merge", work=TARGET, target=SOURCE)
    with pytest.raises(SourceError):
        command(engine, "unmerge", work="missing")


def test_policy_changes_after_merge_survive_unmerge(engine):
    command(engine, "merge", work=SOURCE, target=TARGET)
    command(engine, "preference", work=TARGET, preference="low", scope="all")
    command(engine, "unmerge", work=SOURCE)
    state = engine.snapshot()
    assert state["catalog"]["works"][TARGET]["policy"] == "low"
    assert state["catalog"]["works"][SOURCE]["policy"] == "favorite"


def test_reverse_merge_is_supported_and_reversible(engine):
    command(engine, "merge", work=TARGET, target=SOURCE)
    assert set(engine.snapshot()["catalog"]["works"]) == {SOURCE}
    command(engine, "unmerge", work=TARGET)
    assert len(engine.snapshot()["catalog"]["works"]) == 2


def test_alias_policy_is_applied_to_identification(engine):
    command(engine, "merge", work=SOURCE, target=TARGET)
    with connect(engine.path, readonly=True) as db:
        _, policy = load(db)
        policy["catalog"] = load_catalog(db)
    identity = parse("星降る港 #1")
    corrected = WorkCatalog(None, policy).correct({"name": "星降る港 #1"}, identity)
    assert corrected.master_id == TARGET
    assert work_preference(policy, SOURCE) == ("favorite", "work_preference")
    assert effective_policy(policy)["episodes"][episode_key(TARGET, "", "1")] is False


def test_candidate_only_and_conservative_normalization():
    assert key("作品\u200b 名") == key("作品名")
    assert key("作品 第2期") != key("作品 第3期")
    assert parse("作品名【字】 #1[字]").title == "作品名"
    catalog = {"works": {"epg:a": {"title": "長い作品タイトル"}, "syoboi:1": {"title": "長い作品タイトル！"}}}
    before = deepcopy(catalog)
    pairs = duplicate_candidates(catalog, [], [], [])
    assert pairs and pairs[0]["target"]["id"] == "syoboi:1"
    assert catalog == before
    assert canonical("a", {"a": "b", "b": "c"}) == "c"
    rows = [{"work_id": "a", "identity": {"title": "元"}}]
    assert project_rows(rows, {"aliases": {"a": "b"}}, {"works": {"b": {"title": "先"}}})[0]["identity"]["title"] == "先"
    assert rows[0]["identity"]["title"] == "元"


def test_authenticated_api_merge_unmerge_and_immediate_refresh(engine, monkeypatch):
    import asyncio
    import httpx
    from arms.admin_api import Access
    from arms.api import app
    origin = "https://merge.test"
    monkeypatch.setattr(app.state, "management", (engine, Access(origin, "fictional-merge-password")), raising=False)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
            payload = {"operation": "merge", "revision": 0, "work": SOURCE, "target": TARGET}
            headers = {"Origin": origin}
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 401
            login = await client.post("/admin/login", json={"password": "fictional-merge-password"}, headers=headers)
            assert login.is_success
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 403
            headers["X-ARMs-CSRF"] = login.json()["csrf"]
            assert (await client.post("/admin/command", json=payload, headers=headers)).json() == {"revision": 1}
            state = (await client.get("/admin/state")).json()
            assert not state["duplicate_candidates"] and len(state["catalog"]["works"]) == 1
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 409
            undo = {"operation": "unmerge", "revision": 1, "work": SOURCE}
            assert (await client.post("/admin/command", json=undo, headers=headers)).json() == {"revision": 2}
            state = (await client.get("/admin/state")).json()
            assert len(state["duplicate_candidates"]) == 1 and len(state["catalog"]["works"]) == 2
    asyncio.run(check())


@pytest.mark.parametrize("source,target,first,second,recommended", [
    ("epg:a", "syoboi:1", "長い作品タイトル", "長い作品タイトル", True),
    ("syoboi:1", "syoboi:2", "長い作品タイトル", "長い作品タイトル", False),
    ("syoboi:1", "syoboi:2", "長い作品タイトル", "長い作品タイトル 2期", False),
    ("epg:a", "syoboi:1", "長い作品タイトル", "長い作品タイトル 2期", False),
    ("manual:a", "syoboi:1", "長い作品タイトル", "長い作品タイトル", False),
    ("epg:a", "epg:b", "長い作品タイトル", "長い作品タイトル", False),
])
def test_recommend_only_exact_epg_to_syoboi(source, target, first, second, recommended):
    catalog = {"works": {source: {"title": first}, target: {"title": second}}}
    pair, = duplicate_candidates(catalog, [], [], [])
    assert pair["recommended"] is recommended
    assert pair["exact"] is (key(first) == key(second))

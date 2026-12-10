import asyncio
import json
from datetime import datetime, timedelta

import httpx

from arms.admin_api import Access
from arms.admin_engine import Engine
from arms.api import app
from arms.discord_bot import notification
from arms.notices import materialize_premieres, observe_premieres, season_rows
from arms.policy import load
from arms.preferences import load_catalog
from arms.program_content import details, notice_overview, observe, sections, summaries
from arms.sources import JST
from arms.store import connect


def airing(program, work, start, **identity):
    return {"program_id": program, "work_id": work, "start_at": start.isoformat(),
            "channel": "架空局", "classification": "anime",
            "identity": {"title": work, "normalized_title": work, "episode": "1", "season": "1",
                         "confidence": "high", **identity}}


def test_epg_sections_keep_full_text_and_remove_promotions_and_duplicate_blocks():
    raw = """◇作品紹介
一通の手紙から始まる物語。
◇番組内容２
空を渡る。出演者たちの話。
◇番組内容３
空を渡る。出演者たちの話。
◇出演者
【架空役】架空出演者
◇制作
架空制作
◇番組ホームページ
https://example.com/promo
"""
    parts = sections("空を渡る。出演者たちの話。", raw)
    assert [p["kind"] for p in parts] == ["intro", "credits", "credits"]
    assert parts[1]["text"] == "【架空役】架空出演者"
    assert "promo" not in str(parts)
    text = "\n".join(["長いあらすじ"*300,"<script>window.executed=true</script>"])
    assert sections("", text)[0]["text"] == text


def test_archive_survives_epg_expiration_and_corrected_work_has_only_its_own_content(tmp_path):
    now = datetime.now(JST)
    different = now + timedelta(days=1)
    data = {1:{"description":"A の話","genre1":7,"subGenre1":0},
            2:{"description":"B の話","extended":"◇スタッフ\n架空スタッフ"},
            3:{"extended":"◇番組内容\n説明のある詳細"},
            4:{"description":"帰属不明"}}
    with connect(tmp_path/"arm.sqlite") as db, db:
        coverage = observe(db,[airing(1,"A",now),airing(2,"B",now),airing(3,"A",different),
                               airing(4,"C",now,confidence="low")],data,[],[],{})
        assert coverage["description_present"] == 3 and coverage["linked_overview"] == 3
        observe(db,[],{},[],[],{})
        assert [r["brief"] for r in details(db,["A"],0)["rows"]] == ["説明のある詳細","A の話"]
        assert details(db,["B"],0)["rows"][0]["brief"] == "B の話"
        assert not details(db,["C"],0)["rows"]
        assert notice_overview(db,1,now.isoformat(),"B",{}) == {}
        observe(db,[airing(1,"B",now)],data,[],[],{})
        assert len(details(db,["A"],0)["rows"]) == 1
        assert len(details(db,["B"],0)["rows"]) == 2


def test_ambiguous_editions_are_not_presented_as_a_single_card_synopsis(tmp_path):
    now=datetime.now(JST)
    contents={1:{"description":"旧作だけの概要"},2:{"description":"新版だけの概要"}}
    with connect(tmp_path/"arm.sqlite") as db, db:
        observe(db,[airing(1,"same",now,year="1994"),airing(2,"same",now,season="2",year="2026")],
                contents,[],[],{})
        assert summaries(db,now.isoformat())["same"] == {"ambiguous":True}
        assert {r["year"] for r in details(db,["same"],0)["rows"]} == {"1994","2026"}


def test_reuses_recording_history_and_rejects_an_unlinked_recorded_program(tmp_path):
    now = datetime.now(JST)
    identity = {"normalized_title":"記録作品","title":"記録作品","confidence":"medium","episode":"4","season":"1"}
    base = {"description":"保存された概要","channel":"架空局","startAt":int(now.timestamp()*1000)}
    recordings = [base|{"id":10,"programId":1},base|{"id":11,"programId":2}]
    attempts = [{"recorded_id":10,"program_id":1,"identity":identity},
                {"recorded_id":11,"program_id":999,"identity":identity}]
    with connect(tmp_path/"arm.sqlite") as db, db:
        stats = observe(db,[],{},recordings,attempts,{})
        assert stats["reused_recording_overviews"] == 1
        only, = details(db,["epg:記録作品"],0)["rows"]
        assert only["source"] == "EPGStation 録画履歴" and only["episodes"] == ["4"]


def test_new_notice_uses_exact_airing_text_and_keeps_suppressed_notice_unchanged(tmp_path):
    now=datetime.now(JST)
    start=now+timedelta(hours=36)
    stamp=int(now.timestamp())
    airing_row = airing(10,"epg:fixture",start) | {
        "decision":"candidate","evidence":[],"name":"[新] 架空作品","explicit_premiere":True,
        "access":{"eligibility":"eligible"}}
    content="長い内容"+"😀"*680+" @everyone <script>alert(1)</script>"
    with connect(tmp_path/"arm.sqlite") as db, db:
        db.execute("insert into catalog_works(id,title) values ('epg:fixture','架空作品')")
        observe(db,[airing_row],{10:{"description":content}},[],[],{})
        observe_premieres(db,[airing_row],([],[],{}),now)
        _, policy=load(db)
        rows=season_rows(db,stamp,load_catalog(db),policy,current=False)
        assert len(rows) == 1 and rows[0]["epg_overview"].endswith("…")
        materialize_premieres(db,rows,stamp,{},0)
        identifier, kind, raw = db.execute("select id,kind,payload from notification_outbox").fetchone()
        rendered=notification({"id":identifier,"kind":kind,"payload":json.loads(raw)})
        assert "第1話の番組概要（EPG）" in rendered["content"]
        assert len(rendered["content"].encode("utf-16-le"))//2 < 2000
        assert rendered["allowed_mentions"]=={"parse":[]} and len(rendered["components"][0]["components"])==5
        db.execute("update notification_outbox set state='obsolete'")
        materialize_premieres(db,rows,stamp+12,{},0)
        assert db.execute("select state,attempts,payload from notification_outbox").fetchall()==[("obsolete",0,raw)]


def test_work_content_api_requires_login_and_returns_literal_epg_text(tmp_path, monkeypatch):
    engine=Engine(tmp_path)
    engine.initialize()
    origin="http://127.0.0.1:8080"
    monkeypatch.setattr(app.state,"management",(engine,Access(origin,"fictional-admin-password")),raising=False)
    now=datetime.now(JST)
    with connect(engine.path) as db, db:
        observe(db,[airing(1,"one",now)],{1:{"description":"<script>window.invalid = 1</script>"}},[],[],{})
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url=origin) as client:
            assert (await client.get("/admin/work-content",params={"work":"one"})).status_code==401
            assert (await client.post("/admin/login",headers={"Origin":origin},json={"password":"fictional-admin-password"})).is_success
            good=(await client.get("/admin/work-content",params={"work":"one"})).json()
            assert good["rows"][0]["description"]=="<script>window.invalid = 1</script>"
            assert (await client.get("/admin/work-content",params={"work":"missing"})).json()=={"rows":[],"next":None}
    asyncio.run(run())

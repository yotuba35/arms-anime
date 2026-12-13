"""Phase J: recording library — EPGStation links, history display and the guarded delete. Fictional data only."""
import asyncio
import json
import sqlite3
from contextlib import contextmanager

import httpx
import pytest

from arms.admin_api import AUTH_FILE, Access
from arms.admin_engine import Engine
from arms.api import app
from arms.booking import protects
from arms.recorded_library import delete_block, public_base, recorded_link
from arms.store import connect, encode

ORIGIN = "https://manager.test"
SHARED = "fictional-shared-password"
EPG = "http://epg.test:8888"
START = 1_767_000_000_000
GIB = 1024 ** 3


def entry(token, **fields):
    base = {"token": token, "program_id": 11, "channel_id": 1, "channel": "架空放送", "name": "星雲観測 #3「雨」",
            "start_ms": START, "end_ms": START + 1_800_000, "state": "completed", "mode": "auto",
            "recording_state": "success", "encoding_state": "success", "recorded_id": 5, "reserve_id": 70,
            "ts_bytes": 2 * GIB, "mp4_bytes": GIB, "directory": f"ARMs/{token}",
            "identity": {"title": "星雲観測", "episode": "3", "subtitle": "雨", "master_id": "epg:星雲観測", "confidence": "high"}}
    return base | fields


def seed(engine, *entries):
    with connect(engine.path) as db, db:
        for row in entries:
            db.execute("INSERT INTO arm_attempts VALUES (?, ?, ?)", (row["token"], row["mode"], encode(row)))


def ledger(engine, token):
    with sqlite3.connect(engine.path) as db:
        return json.loads(db.execute("SELECT payload FROM arm_attempts WHERE token=?", (token,)).fetchone()[0])


def audit_rows(engine):
    with sqlite3.connect(engine.path) as db:
        return [(a, json.loads(d)) for a, d in db.execute("SELECT action, detail FROM admin_audit ORDER BY rowid")]


@contextmanager
def environment(tmp_path, monkeypatch, allow=True):
    monkeypatch.setenv("ARMS_EPG_URL", EPG)
    monkeypatch.delenv("ARMS_EPG_PUBLIC_URL", raising=False)
    monkeypatch.delenv("ARM_EPG_PUBLIC_URL", raising=False)
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1" if allow else "0")
    engine = Engine(tmp_path)
    engine.initialize()
    access = Access(ORIGIN, SHARED, auth_path=tmp_path / AUTH_FILE)
    monkeypatch.setattr(app.state, "management", (engine, access), raising=False)
    yield engine


def run(check):
    async def main():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
            reply = await client.post("/admin/login", json={"password": SHARED}, headers={"Origin": ORIGIN})
            assert reply.status_code == 200
            await check(client, {"Origin": ORIGIN, "X-ARMs-CSRF": reply.json()["csrf"]})
    asyncio.run(main())


def fake_epg(monkeypatch, routes):
    """Route table: (method, path) -> response or callable. Every request is recorded; unknown requests fail the test."""
    seen = []

    def handle(request):
        seen.append((request.method, request.url.path))
        answer = routes.get((request.method, request.url.path))
        if answer is None:
            raise AssertionError(f"unexpected EPGStation request {request.method} {request.url.path}")
        return answer(request) if callable(answer) else answer

    monkeypatch.setattr(Engine, "http", staticmethod(lambda: httpx.Client(transport=httpx.MockTransport(handle), trust_env=False)))
    return seen


def record(**fields):
    return {"id": 5, "programId": 11, "channelId": 1, "name": "星雲観測 #3「雨」", "isRecording": False, "isEncoding": False} | fields


VERSION = httpx.Response(200, json={"version": "2.10.0"})


# --- link generation -------------------------------------------------------------------------------------------

def test_link_uses_epgstation_hash_route_for_the_recorded_detail_page():
    assert recorded_link("https://tv.example.test", 42) == "https://tv.example.test/#/recorded/detail/42"
    assert recorded_link("https://tv.example.test/epg", 7) == "https://tv.example.test/epg/#/recorded/detail/7"


@pytest.mark.parametrize("recorded_id", [None, 0, -3, True, "5", 5.0])
def test_no_link_without_a_real_recorded_id(recorded_id):
    assert recorded_link("https://tv.example.test", recorded_id) is None


def test_no_link_without_a_base_url():
    assert recorded_link(None, 5) is None and recorded_link("", 5) is None


def test_public_url_wins_and_is_sanitised(monkeypatch):
    monkeypatch.setenv("ARMS_EPG_URL", "http://epgstation:8888")
    monkeypatch.setenv("ARMS_EPG_PUBLIC_URL", "https://user:secret@tv.example.test/epg/?x=1#frag")
    assert public_base() == ("https://tv.example.test/epg", "public")


def test_public_url_falls_back_to_the_epg_url(monkeypatch):
    monkeypatch.setenv("ARMS_EPG_URL", "http://epgstation:8888/")
    monkeypatch.delenv("ARMS_EPG_PUBLIC_URL", raising=False)
    assert public_base() == ("http://epgstation:8888", "derived")
    monkeypatch.setenv("ARMS_EPG_PUBLIC_URL", "")
    assert public_base() == ("http://epgstation:8888", "derived")


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "ftp://tv.example.test", "tv.example.test", "//tv.example.test"])
def test_unsafe_public_url_is_ignored(monkeypatch, bad):
    monkeypatch.setenv("ARMS_EPG_URL", "http://epgstation:8888")
    monkeypatch.setenv("ARMS_EPG_PUBLIC_URL", bad)
    assert public_base() == ("http://epgstation:8888", "derived")


# --- history display -------------------------------------------------------------------------------------------

def test_history_lists_recordings_with_links_sizes_and_reasons(tmp_path, monkeypatch):
    monkeypatch.setenv("ARMS_EPG_PUBLIC_URL", "https://tv.example.test")
    with environment(tmp_path, monkeypatch) as engine:
        monkeypatch.setenv("ARMS_EPG_PUBLIC_URL", "https://tv.example.test")
        seed(engine,
             entry("a" * 8),
             entry("b" * 8, name="月面食堂 #1", start_ms=START + 10, recorded_id=None, recording_state="failed", state="failed",
                   ts_bytes=None, mp4_bytes=None, identity={"title": "月面食堂", "episode": "1", "master_id": "epg:月面食堂"}),
             entry("c" * 8, name="霧の駅 #2", start_ms=START + 20, recorded_id=9, recording_state="deleted", state="review",
                   deleted_at=START + 99, identity={"title": "霧の駅", "episode": "2", "master_id": "epg:霧の駅"}),
             # Pending or refused reservations are not recordings.
             entry("d" * 8, state="reserved", recording_state="reserved", recorded_id=None, start_ms=START + 30),
             entry("e" * 8, state="rejected", recording_state="uncollected", recorded_id=None, start_ms=START + 40))
        payload = engine.recordings()
    rows = {row["token"]: row for row in payload["rows"]}
    assert set(rows) == {"a" * 8, "b" * 8, "c" * 8}
    assert [row["token"] for row in payload["rows"]] == ["c" * 8, "b" * 8, "a" * 8]  # newest broadcast first
    done = rows["a" * 8]
    assert (done["work"], done["episode"], done["status"]) == ("星雲観測", "3", "complete")
    assert done["link"] == "https://tv.example.test/#/recorded/detail/5" and done["link_reason"] is None
    assert done["total_bytes"] == 3 * GIB and done["save_path"] == "recorded/ARMs/" + "a" * 8
    missing = rows["b" * 8]
    assert missing["status"] == "failed" and missing["link"] is None and missing["link_reason"] == "no_recorded_id"
    assert missing["delete_block"] == "no_recorded_id"
    gone = rows["c" * 8]
    assert gone["status"] == "deleted" and gone["link"] is None and gone["link_reason"] == "deleted"
    assert gone["delete_block"] == "already_deleted" and gone["deleted_at"]
    assert payload["counts"] == {"complete": 1, "in_progress": 0, "failed": 1, "review": 0, "deleted": 1}
    assert payload["link_source"] == "public" and payload["can_delete"] is True


def test_missing_epg_url_explains_why_there_is_no_link(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        monkeypatch.setenv("ARMS_EPG_URL", "not a url")
        seed(engine, entry("a" * 8))
        row = engine.recordings()["rows"][0]
    assert row["link"] is None and row["link_reason"] == "no_url"


def test_library_endpoint_requires_a_signed_in_administrator(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))

        async def check(client, headers):
            assert (await client.get("/admin/recorded", headers=headers)).json()["rows"][0]["token"] == "a" * 8
            anonymous = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)
            async with anonymous:
                assert (await anonymous.get("/admin/recorded")).status_code == 401
                assert (await anonymous.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True},
                                             headers={"Origin": ORIGIN})).status_code == 401
        run(check)


# --- delete guards -------------------------------------------------------------------------------------------------

def test_delete_is_refused_without_the_host_opt_in_and_never_reaches_epgstation(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch, allow=False) as engine:
        seed(engine, entry("a" * 8))
        seen = fake_epg(monkeypatch, {})

        async def check(client, headers):
            listing = (await client.get("/admin/recorded", headers=headers)).json()
            assert listing["can_delete"] is False and listing["rows"][0]["delete_block"] == "host_disabled"
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 422 and "無効" in reply.json()["detail"]
        run(check)
        assert seen == []  # not even a read
        assert ledger(engine, "a" * 8)["recording_state"] == "success"


def test_delete_requires_explicit_confirmation_and_exact_ids(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        seen = fake_epg(monkeypatch, {("GET", "/api/version"): VERSION})

        async def check(client, headers):
            body = {"token": "a" * 8, "recorded_id": 5}
            assert (await client.post("/admin/recorded/delete", json=body, headers=headers)).status_code == 422
            assert (await client.post("/admin/recorded/delete", json=body | {"confirm": False}, headers=headers)).status_code == 422
            assert (await client.post("/admin/recorded/delete", json=body | {"confirm": True, "extra": 1}, headers=headers)).status_code == 422
            wrong = await client.post("/admin/recorded/delete", json=body | {"recorded_id": 6, "confirm": True}, headers=headers)
            assert wrong.status_code == 422 and "一致しません" in wrong.json()["detail"]
            unknown = await client.post("/admin/recorded/delete", json={"token": "zzz", "recorded_id": 5, "confirm": True}, headers=headers)
            assert unknown.status_code == 422
        run(check)
        assert all(method == "GET" for method, _ in seen)
        assert ledger(engine, "a" * 8)["recording_state"] == "success"


@pytest.mark.parametrize("fields,reason", [
    ({"state": "recording", "recording_state": "recording"}, "in_progress"),
    ({"state": "encoding", "encoding_state": "running"}, "in_progress"),
    ({"recorded_id": None}, "no_recorded_id"),
    ({"recording_state": "deleted", "state": "review"}, "already_deleted"),
])
def test_rows_that_cannot_be_deleted_say_why(fields, reason):
    assert delete_block(entry("a" * 8, **fields), True) == reason
    assert delete_block(entry("a" * 8, **fields), False) == "host_disabled"
    assert delete_block(entry("a" * 8), True) is None


@pytest.mark.parametrize("epg_record", [record(isRecording=True), record(isEncoding=True), record(programId=99),
                                        record(channelId=2), record(name="別の番組")])
def test_delete_refuses_a_record_that_is_busy_or_does_not_match(tmp_path, monkeypatch, epg_record):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        seen = fake_epg(monkeypatch, {("GET", "/api/version"): VERSION, ("GET", "/api/recorded/5"): httpx.Response(200, json=epg_record)})

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 422
        run(check)
        assert ("DELETE", "/api/recorded/5") not in seen
        assert ledger(engine, "a" * 8)["recording_state"] == "success"


def test_delete_refuses_an_unsupported_epgstation_version(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        seen = fake_epg(monkeypatch, {("GET", "/api/version"): httpx.Response(200, json={"version": "2.11.0"})})

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 422 and "バージョン" in reply.json()["detail"]
        run(check)
        assert ("DELETE", "/api/recorded/5") not in seen


# --- delete outcome ----------------------------------------------------------------------------------------------

def test_successful_delete_keeps_a_deleted_history_row_and_still_blocks_rerecording(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8), entry("b" * 8, name="月面食堂 #1", recorded_id=6, program_id=12))
        seen = fake_epg(monkeypatch, {("GET", "/api/version"): VERSION,
                                      ("GET", "/api/recorded/5"): httpx.Response(200, json=record()),
                                      ("DELETE", "/api/recorded/5"): httpx.Response(200, json={"code": 200})})

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 200
            rows = {row["token"]: row for row in reply.json()["rows"]}
            assert rows["a" * 8]["status"] == "deleted" and rows["a" * 8]["link"] is None
            assert rows["b" * 8]["status"] == "complete"  # a neighbour is untouched
            again = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert again.status_code == 422 and "削除済み" in again.json()["detail"]
        run(check)
        assert seen == [("GET", "/api/version"), ("GET", "/api/recorded/5"), ("DELETE", "/api/recorded/5")]
        row = ledger(engine, "a" * 8)
        assert row["recording_state"] == "deleted" and row["deleted_at"] and row["recorded_id"] == 5
        assert protects({"program_id": 99}, row) is True  # booking decisions treat an intentional deletion as already collected
        assert ledger(engine, "b" * 8)["recording_state"] == "success"
        logged = [detail for action, detail in audit_rows(engine) if action == "recorded_delete"]
        assert logged[0] == {"recorded_id": 5, "token": "a" * 8, "name": "星雲観測 #3「雨」"}  # the successful delete
        assert logged[1]["status"] == "rejected"  # the repeat was refused and logged


def test_failed_delete_leaves_the_ledger_unchanged_and_says_so(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        before = ledger(engine, "a" * 8)
        fake_epg(monkeypatch, {("GET", "/api/version"): VERSION,
                               ("GET", "/api/recorded/5"): httpx.Response(200, json=record()),
                               ("DELETE", "/api/recorded/5"): httpx.Response(500, json={"code": 500, "message": "boom"})})

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 422 and "状態は変わっていません" in reply.json()["detail"]
            assert reply.json()["outcome"] == "unchanged"
            listing = (await client.get("/admin/recorded", headers=headers)).json()
            assert listing["rows"][0]["status"] == "complete" and listing["rows"][0]["link"]
        run(check)
        assert ledger(engine, "a" * 8) == before
        assert audit_rows(engine)[-1][1]["status"] == "rejected"


def test_lost_reply_and_failed_recheck_is_reported_as_unknown_not_as_undeleted(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        before = ledger(engine, "a" * 8)
        reads = iter([httpx.Response(200, json=record()), httpx.Response(503)])
        fake_epg(monkeypatch, {("GET", "/api/version"): VERSION, ("GET", "/api/recorded/5"): lambda request: next(reads),
                               ("DELETE", "/api/recorded/5"): httpx.Response(500)})

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            body = reply.json()
            assert reply.status_code == 502 and body["outcome"] == "unknown"
            assert "再確認もできませんでした" in body["detail"]
            # The server must not claim either result: the recording may already be gone.
            assert "削除されていません" not in body["detail"] and "状態は変わっていません" not in body["detail"]
        run(check)
        assert ledger(engine, "a" * 8) == before  # ARMs does not record a delete it cannot prove
        assert audit_rows(engine)[-1][1]["status"] == "unknown"


def test_a_delete_that_fails_but_leaves_the_record_readable_is_provably_unchanged(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))

        def drop(request):
            raise httpx.ReadTimeout("reply lost", request=request)

        reads = iter([httpx.Response(200, json=record()), httpx.Response(200, json=record())])
        fake_epg(monkeypatch, {("GET", "/api/version"): VERSION, ("GET", "/api/recorded/5"): lambda request: next(reads),
                               ("DELETE", "/api/recorded/5"): drop})

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 422 and reply.json()["outcome"] == "unchanged"
        run(check)
        assert ledger(engine, "a" * 8)["recording_state"] == "success"


def test_ledger_write_failure_after_a_real_delete_is_unknown_to_the_screen(tmp_path, monkeypatch):
    import arms.recorded_library as library
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        fake_epg(monkeypatch, {("GET", "/api/version"): VERSION, ("GET", "/api/recorded/5"): httpx.Response(200, json=record()),
                               ("DELETE", "/api/recorded/5"): httpx.Response(200, json={"code": 200})})

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(library, "save", broken)

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 502 and reply.json()["outcome"] == "unknown"
            assert "EPGStationでは削除済み" in reply.json()["detail"]
        run(check)


def test_a_delete_whose_reply_was_lost_is_recorded_once_the_record_is_confirmed_gone(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        reads = iter([httpx.Response(200, json=record()), httpx.Response(404)])
        fake_epg(monkeypatch, {("GET", "/api/version"): VERSION, ("GET", "/api/recorded/5"): lambda request: next(reads),
                               ("DELETE", "/api/recorded/5"): httpx.Response(500)})

        async def check(client, headers):
            reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 200
        run(check)
        assert ledger(engine, "a" * 8)["recording_state"] == "deleted"


def test_after_a_successful_delete_the_ledger_is_updated_even_if_the_browser_never_sees_the_reply(tmp_path, monkeypatch):
    # The browser reports a lost reply as "result unknown"; a refresh must then show the truth, and a retry must be refused.
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        seen = fake_epg(monkeypatch, {("GET", "/api/version"): VERSION, ("GET", "/api/recorded/5"): httpx.Response(200, json=record()),
                                      ("DELETE", "/api/recorded/5"): httpx.Response(200, json={"code": 200})})
        engine.delete_recording("a" * 8, 5)  # the reply of this call is the one that would be lost

        async def check(client, headers):
            listing = (await client.get("/admin/recorded", headers=headers)).json()
            assert listing["rows"][0]["status"] == "deleted" and listing["rows"][0]["delete_block"] == "already_deleted"
            retry = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert retry.status_code == 422 and retry.json()["outcome"] == "unchanged" and "削除済み" in retry.json()["detail"]
        run(check)
        assert seen.count(("DELETE", "/api/recorded/5")) == 1


def test_record_already_absent_in_epgstation_is_marked_deleted_without_a_delete_call(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        seen = fake_epg(monkeypatch, {("GET", "/api/version"): VERSION, ("GET", "/api/recorded/5"): httpx.Response(404)})

        async def check(client, headers):
            assert (await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)).status_code == 200
        run(check)
        assert ("DELETE", "/api/recorded/5") not in seen
        assert ledger(engine, "a" * 8)["recording_state"] == "deleted"


def test_delete_waits_for_a_running_scan(tmp_path, monkeypatch):
    from arms.service import scan_lock
    with environment(tmp_path, monkeypatch) as engine:
        seed(engine, entry("a" * 8))
        seen = fake_epg(monkeypatch, {})

        async def check(client, headers):
            with scan_lock(tmp_path):
                reply = await client.post("/admin/recorded/delete", json={"token": "a" * 8, "recorded_id": 5, "confirm": True}, headers=headers)
            assert reply.status_code == 409 and reply.json()["outcome"] == "unchanged"
        run(check)
        assert seen == [] and ledger(engine, "a" * 8)["recording_state"] == "success"


# --- screen wiring -------------------------------------------------------------------------------------------------

def test_management_page_serves_the_library_tab_and_its_assets(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch):
        async def check(client, headers):
            page = (await client.get("/manage", headers={"host": "manager.test"})).text
            assert 'data-tab="archive"' in page and "manage-recorded.js" in page and "manage-recorded.css" in page
            script = (await client.get("/ui/assets/manage-recorded.js")).text
            assert 'target="_blank" rel="noopener noreferrer"' in script  # opens EPGStation in a new tab
            assert "confirm: true" in script and "data-rec-confirm" in script  # delete goes through the confirmation dialog
            assert "data-rec-guard" in script  # the host guard is explained on screen
            style = (await client.get("/ui/assets/manage-recorded.css")).text
            assert "style=" not in script and "max-width:550px" in style
        run(check)

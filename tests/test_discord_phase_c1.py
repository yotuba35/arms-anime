"""Discord policy UX and persistence regressions; no live Discord or recorder calls."""
import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

from arms import discord_api
from arms.admin_engine import Engine
from arms.discord_api import Choice
from arms.discord_bot import choice_response, notification
from arms.discord_vocab import CHOICES, POLICY_NAMES, REASON_LABELS, reason_text
from arms.notices import ACTIONS, enqueue, season_rows
from arms.policy import load
from arms.preferences import load_catalog
from arms.sources import JST, SourceError
from arms.store import connect, encode


@pytest.fixture
def notice(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    now = datetime.now(JST)
    raw = {"title": "架空作品", "start": (now + timedelta(days=2)).isoformat(),
           "release_month": now.isoformat(), "first_detected": now.isoformat(), "source": "epg",
           "reception": "eligible", "confidence": "high", "season": "1",
           "evidence": ["episode_label", "free_access"]}
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO catalog_works(id,title) VALUES ('fake','架空作品')")
        db.execute("INSERT INTO premieres VALUES ('fake','fake',?)", (encode(raw),))
        revision, policy = load(db)
        row = season_rows(db, int(now.timestamp()), load_catalog(db), policy, current=False)[0]
        payload = row | {"revision": revision, "expires": int(now.timestamp()) + 86400}
        identifier = enqueue(db, "c1", "premiere", payload, int(now.timestamp()))
        db.execute("UPDATE notification_outbox SET state='sent' WHERE id=?", (identifier,))
        db.execute("INSERT INTO notification_destinations VALUES (?,'11','22')", (identifier,))
    monkeypatch.setattr(discord_api, "permitted", lambda *_: (engine, None))
    return engine, identifier, payload


def choose(identifier, action="first", interaction="44", **kwargs):
    result = discord_api.choice(None, Choice(guild="11", channel="22", user="33", notice=identifier,
                                         action=action, interaction=interaction, **kwargs))
    return json.loads(result.body)


@pytest.mark.parametrize("action", ["series", "priority", "first", "ignore", "later"])
def test_unrelated_revision_and_repeat_are_safe(notice, action):
    engine, identifier, _ = notice
    with connect(engine.path) as db, db:
        revision, policy = load(db)
        db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 10, encode(policy)))
    result = choose(identifier, action)
    assert result["title"] == "架空作品"
    assert result["action"] == action
    assert choose(identifier, action)["status"] == "already_applied"
    repeated = choose(identifier, action, "45")
    assert repeated["status"] == ("applied" if action == "later" else "already_applied")
    with connect(engine.path, readonly=True) as db:
        if action != "later":
            assert db.execute("SELECT policy,scope FROM catalog_works WHERE id='fake'").fetchone() == ACTIONS[action]
            assert db.execute("SELECT generation FROM catalog_works WHERE id='fake'").fetchone()[0] == 1
        else:
            assert db.execute("SELECT count(*) FROM premiere_deferrals").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM arm_attempts").fetchone()[0] == 0


def test_conflicting_change_shows_current_policy(notice):
    engine, identifier, _ = notice
    with connect(engine.path) as db, db:
        db.execute("UPDATE catalog_works SET policy='exclude',generation=generation+1")
    with pytest.raises(HTTPException) as error:
        choose(identifier)
    assert error.value.status_code == 409
    assert "除外" in error.value.detail
    assert "Webの作品ライブラリ" in error.value.detail


def test_inherited_change_without_work_generation_is_protected(notice):
    engine, identifier, _ = notice
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO catalog_series VALUES ('series','架空シリーズ')")
        db.execute("UPDATE catalog_works SET series_id='series'")
        db.execute("INSERT INTO series_preferences VALUES ('series','priority')")
    with pytest.raises(HTTPException) as error:
        choose(identifier)
    assert "優先" in error.value.detail


def test_expired_and_missing_notices_explain_next_step(notice):
    engine, identifier, payload = notice
    with connect(engine.path) as db, db:
        db.execute("UPDATE notification_outbox SET payload=?", (encode(payload | {"expires": 0}),))
    with pytest.raises(HTTPException, match="有効期限"):
        choose(identifier)
    with pytest.raises(HTTPException, match="見つかりません"):
        choose("0" * 24)


def test_busy_retry_can_succeed(notice, monkeypatch):
    _, identifier, _ = notice
    original = discord_api.scan_lock
    def busy(*_):
        raise SourceError("busy")
    monkeypatch.setattr(discord_api, "scan_lock", busy)
    with pytest.raises(HTTPException, match="再試行"):
        choose(identifier)
    monkeypatch.setattr(discord_api, "scan_lock", original)
    assert choose(identifier)["status"] == "applied"


def test_destination_is_checked_before_idempotent_reply(notice):
    _, identifier, _ = notice
    choose(identifier)
    with pytest.raises(HTTPException) as error:
        discord_api.choice(None, Choice(guild="11", channel="99", user="33", notice=identifier,
                                       action="first", interaction="44"))
    assert error.value.status_code == 403


def test_notification_and_responses_explain_policy_evidence_and_reminders(notice):
    _, identifier, payload = notice
    for policy in (None, "priority", "record", "favorite", "exclude"):
        item = {"id": identifier, "kind": "premiere", "payload": payload | {"policy": policy}}
        message = notification(item)
        assert "現在の方針:" in message["content"]
        assert "話数表記を検出" in message["content"]
        assert "無料枠として確認" in message["content"]
        assert "24時間前" in message["content"]
        assert "4時間以上" in message["content"]
        assert all(button["label"].startswith("変更: ") == bool(policy)
                   for button in message["components"][0]["components"])
    for action in CHOICES:
        reply = choice_response(httpx.Response(200, json={"title":"架空作品", "status":"applied"}), action)
        assert "架空作品" in reply and CHOICES[action] in reply and "作品ライブラリ" in reply
    assert "再通知しません" in choice_response(httpx.Response(200, json={}), "later")
    assert "別作品" in choice_response(httpx.Response(200, json={}), "ignore")
    assert "同期中" in choice_response(httpx.Response(409, json={"detail":"同期中です。再試行してください。"}), "first")
    for status in (403, 404, 422, 500):
        assert "internal-secret" not in choice_response(httpx.Response(status, text="internal-secret"), "first")


def test_vocabulary_matches_web():
    web = Path("arms/web/vocab.js").read_text()
    for key, value in POLICY_NAMES.items():
        assert f"{key}:'{value}'" in web
    for key, value in REASON_LABELS.items():
        assert f"{key}:'{value}'" in web or f"'{key}':'{value}'" in web
    assert reason_text("epg_genre:国内アニメ") == "EPG のジャンル区分あり（国内アニメ）"
    assert reason_text("unknown_code") == "その他の根拠（unknown_code）"


def test_selected_continuation_policy_can_be_changed(notice):
    engine, identifier, payload = notice
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO catalog_series VALUES ('series','架空シリーズ')")
        db.execute("UPDATE catalog_works SET series_id='series'")
        db.execute("INSERT INTO series_preferences VALUES ('series','favorite')")
        _, policy = load(db)
        current = season_rows(db, int(datetime.now(JST).timestamp()), load_catalog(db), policy, current=False)[0]
        payload |= current
        db.execute("UPDATE notification_outbox SET kind='continuation',payload=?", (encode(payload),))
    assert "変更: 優先" in str(notification({"id":identifier, "kind":"continuation", "payload":payload}))
    assert choose(identifier, "priority")["status"] == "applied"
    with connect(engine.path, readonly=True) as db:
        assert db.execute("SELECT policy FROM series_preferences").fetchone()[0] == "favorite"


def test_long_notice_keeps_discord_limit_and_marker(notice):
    _, identifier, payload = notice
    payload |= {"summary": "😀" * 3000}
    result = notification({"id":identifier, "kind":"premiere", "payload":payload})
    assert len(result["content"].encode("utf-16-le")) // 2 <= 2000
    assert f"arms:{identifier}" in result["content"]
    assert "再通知" in result["content"]

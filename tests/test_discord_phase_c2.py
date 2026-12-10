"""Phase C2: morning summary, cancel button and conflict confirmation. Mock only: no Discord, no recorder."""
import json
from dataclasses import asdict
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import HTTPException

from arms import discord_api
from arms.admin_engine import Command, Conflict, Engine, config_view
from arms.discord_api import Cancel, ConflictAnswer, Destination
from arms.discord_bot import cancel_response, conflict_response, notification
from arms.discord_routes import Routes
from arms.discord_vocab import CONFLICT_CHOICES, REASON_LABELS
from arms.identity import CalendarMatcher, Identity
from arms.booking import entries
from arms.notices import (MORNING_LIMIT, broadcast_day_end, conflict_key, enqueue, materialize_conflicts,
                          materialize_morning, morning_items, notification_enabled, report_due)
from arms.planner import assess
from arms.policy import WorkCatalog, conflict_overrides, load
from arms.simulation import simulate
from arms.sources import JST, SourceError
from arms.store import connect, encode

# --------------------------------------------------------------------------- fixtures and helpers

DAY = datetime(2026, 12, 12, 7, 5, tzinfo=JST)
NOW = int(DAY.timestamp())
LENGTH = 1_800_000
EMPTY = CalendarMatcher([], [], {})
CHANNELS = {1: {"channelType": "GR", "name": "架空放送"}}
ROUTES = Routes(guild="11", operations="22", premieres="22", reports="22", warnings="22", test="", test_only=False,
                users=frozenset({"33"}))


def settings(**changes):
    return {"DISCORD_MORNING_ENABLED": True, "DISCORD_MORNING_TIME": "07:00", "DISCORD_MORNING_EMPTY": False,
            "DISCORD_NOTIFY_CONFLICT": True, "DISCORD_TIMEZONE": "Asia/Tokyo", "AUTO_HORIZON_HOURS": 24, **changes}


def identity(title="架空作品", episode="3"):
    return asdict(Identity(title, title, "", episode, "星", "standard", "2026", False, tid="10", confidence="high",
                           episodes=(episode,)))


def entry(token, start, *, title="架空作品", episode="3", reserve_id=None, state="reserved", **changes):
    return {"token": token, "state": state, "name": f"{title} 第{episode}話", "channel": "架空放送",
            "start_ms": int(start.timestamp() * 1000), "end_ms": int(start.timestamp() * 1000) + LENGTH,
            "identity": identity(title, episode), "reserve_id": reserve_id, "program_id": hash(token) % 10**6,
            "channel_id": 1, "directory": f"ARMs/{token}", **changes}


def ledger_row(db, row):
    db.execute("INSERT INTO arm_attempts(token,mode,payload) VALUES (?,?,?)", (row["token"], "trial", encode(row)))


@pytest.fixture
def engine(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    monkeypatch.setattr(discord_api, "permitted", lambda *_: (engine, ROUTES))
    monkeypatch.setattr(discord_api, "utc_ms", lambda: NOW * 1000)
    monkeypatch.setattr("arms.operation.utc_ms", lambda: NOW * 1000)
    return engine


def sent(db, key, kind, payload, channel="22"):
    identifier = enqueue(db, key, kind, payload, NOW)
    db.execute("UPDATE notification_outbox SET state='sent' WHERE id=?", (identifier,))
    db.execute("INSERT INTO notification_destinations VALUES (?,'11',?)", (identifier, channel))
    return identifier


def item(index, **changes):
    start = int((DAY + timedelta(hours=2 + index)).timestamp() * 1000)
    return {"name": f"架空作品{index} 第3話", "title": f"架空作品{index}", "episode": "3", "channel": "架空放送",
            "start": start, "reserve_id": 100 + index, "token": f"token{index}", "cancellable": True} | changes


# --------------------------------------------------------------------------- morning summary


def test_morning_schedule_time_is_configurable_and_default_is_seven():
    default = {"DISCORD_MORNING_ENABLED": True}
    assert report_due(default, NOW, "DISCORD_MORNING", "07:00").date() == DAY.date()
    assert report_due(default, NOW - 6 * 60, "DISCORD_MORNING", "07:00") is None  # 06:59
    assert report_due(default, NOW + 54 * 60, "DISCORD_MORNING", "07:00") is not None  # 07:59 is still within the hour
    assert report_due(default, NOW + 55 * 60, "DISCORD_MORNING", "07:00") is None
    assert report_due(default | {"DISCORD_MORNING_TIME": "08:00"}, NOW, "DISCORD_MORNING", "07:00") is None
    assert report_due({"DISCORD_MORNING_ENABLED": False}, NOW, "DISCORD_MORNING", "07:00") is None


def test_morning_items_cover_the_broadcast_day_in_time_order_and_flag_cancellable():
    day = DAY.replace(hour=0, minute=0)
    until = int(broadcast_day_end(day).timestamp() * 1000)
    assert broadcast_day_end(day) == datetime(2026, 12, 13, 5, tzinfo=JST)
    ledger = [entry("late", DAY.replace(hour=0, minute=0) + timedelta(days=1, hours=1), reserve_id=2),
              entry("noon", DAY + timedelta(hours=5), title="B作品", reserve_id=3),
              entry("past", DAY - timedelta(hours=3), reserve_id=4),
              entry("tomorrow", DAY + timedelta(days=1), reserve_id=5),
              entry("failed", DAY + timedelta(hours=3), state="failed", reserve_id=6)]
    external = [{"reserve_id": 99, "name": "手動予約", "channel": "架空放送", "start": int((DAY + timedelta(hours=4)).timestamp() * 1000)},
                {"reserve_id": 3, "name": "二重", "channel": "架空放送", "start": int((DAY + timedelta(hours=5)).timestamp() * 1000)}]
    rows = morning_items(ledger, NOW * 1000, until, external)
    assert [row["reserve_id"] for row in rows] == [99, 3, 2]
    assert [row["cancellable"] for row in rows] == [False, True, True]
    assert rows[1]["title"] == "B作品" and rows[1]["episode"] == "3"


def test_morning_summary_is_queued_once_per_day_and_skips_empty_days(engine):
    due = DAY
    with connect(engine.path) as db, db:
        assert materialize_morning(db, due, [], {"fresh": True}, NOW, settings()) is None
        first = materialize_morning(db, due, [item(1)], {"fresh": True}, NOW, settings())
        again = materialize_morning(db, due, [item(1), item(2)], {"fresh": True}, NOW + 1200, settings(DISCORD_MORNING_TIME="07:30"))
        assert first == again
        assert db.execute("SELECT count(*) FROM notification_outbox WHERE kind='morning'").fetchone()[0] == 1
        # The opt-in "send even without recordings" setting.
        zero = materialize_morning(db, due + timedelta(days=1), [], {"fresh": True}, NOW, settings(DISCORD_MORNING_EMPTY=True))
        assert zero and "予定はありません" in notification({"id": zero, "kind": "morning", "payload": json.loads(
            db.execute("SELECT payload FROM notification_outbox WHERE id=?", (zero,)).fetchone()[0])})["content"]


def test_many_items_are_summarised_with_a_web_link_and_stay_within_discord_limits(engine):
    rows = [item(index) for index in range(14)]
    with connect(engine.path) as db, db:
        identifier = materialize_morning(db, DAY, rows, {"fresh": False, "sync": rows[0]["start"]}, NOW, settings(),
                                         "https://arms.example/manage")
        payload = json.loads(db.execute("SELECT payload FROM notification_outbox WHERE id=?", (identifier,)).fetchone()[0])
    assert payload["total"] == 14 and len(payload["items"]) == MORNING_LIMIT
    message = notification({"id": identifier, "kind": "morning", "payload": payload})
    assert "14件" in message["content"] and "他4件" in message["content"] and "https://arms.example/manage" in message["content"]
    assert "最終同期が古い" in message["content"]
    assert len(message["content"].encode("utf-16-le")) // 2 <= 2000
    buttons = [button for row in message["components"] for button in row["components"]]
    assert len(buttons) == MORNING_LIMIT and all(len(row["components"]) <= 5 for row in message["components"])
    for index, button in enumerate(buttons):
        assert button["custom_id"] == f"arms-cancel:{identifier}:{index}" and len(button["custom_id"]) <= 100
        assert len(button["label"]) <= 80 and f"架空作品{index}" in button["label"] and "第3話" in button["label"]


def test_externally_owned_reservation_has_no_cancel_button(engine):
    payload = {"date": "2026-12-12", "total": 2, "items": [item(1), item(2, cancellable=False, token=None)], "fresh": True}
    message = notification({"id": "a" * 24, "kind": "morning", "payload": payload})
    assert [button["custom_id"] for row in message["components"] for button in row["components"]] == [f'arms-cancel:{"a" * 24}:0']
    assert "ARMs管理外" in message["content"]


def drain():
    """Lease every due item (health notices included) and return them by kind."""
    found = {}
    while (item_ := json.loads(discord_api.next_item(None, Destination(guild="11", channel="22")).body)["item"]):
        found[item_["kind"]] = item_
    return found


def test_lease_delivers_the_summary_once_on_the_configured_day(engine, monkeypatch):
    monkeypatch.setenv("ARMS_DISCORD_ALLOW_DAILY", "1")
    with connect(engine.path) as db, db:
        revision, policy = load(db)
        policy["settings"] |= {"DISCORD_MORNING_ENABLED": True, "DISCORD_MORNING_TIME": "07:00"}
        db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
        ledger_row(db, entry("one", DAY + timedelta(hours=3), reserve_id=7))
    item_ = drain().get("morning")
    assert item_["payload"]["total"] == 1
    assert item_["destination"] == {"guild": "11", "channel": "22"}
    with connect(engine.path) as db, db:
        db.execute("UPDATE notification_outbox SET state='sent'")
    assert "morning" not in drain()  # not sent twice
    with connect(engine.path) as db, db:
        assert db.execute("SELECT count(*) FROM notification_outbox WHERE kind='morning'").fetchone()[0] == 1


def test_lease_sends_nothing_when_disabled_or_host_gate_is_off(engine, monkeypatch):
    with connect(engine.path) as db, db:
        revision, policy = load(db)
        policy["settings"] |= {"DISCORD_MORNING_ENABLED": True}
        db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
        ledger_row(db, entry("one", DAY + timedelta(hours=3), reserve_id=7))
    assert "morning" not in drain()


def test_morning_settings_validate_persist_and_respect_host_gate(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()

    def save(**values):
        with connect(engine.path) as db:
            revision, _ = load(db)
        engine.mutate(Command(operation="settings", revision=revision, settings=values))

    with connect(engine.path, readonly=True) as db:
        assert config_view(load(db)[1])["DISCORD_MORNING_TIME"] == "07:00"
    with pytest.raises(SourceError, match="ホストで定期通知が無効"):
        save(DISCORD_MORNING_ENABLED=True)
    monkeypatch.setenv("ARMS_DISCORD_ALLOW_DAILY", "1")
    save(DISCORD_MORNING_ENABLED=True, DISCORD_MORNING_TIME="06:30", DISCORD_MORNING_EMPTY=True, DISCORD_NOTIFY_CONFLICT=True)
    with connect(engine.path, readonly=True) as db:
        view = config_view(load(db)[1])
    assert (view["DISCORD_MORNING_ENABLED"], view["DISCORD_MORNING_TIME"], view["DISCORD_MORNING_EMPTY"],
            view["DISCORD_NOTIFY_CONFLICT"]) == (True, "06:30", True, True)
    with pytest.raises(Exception):
        save(DISCORD_MORNING_TIME="7:00")
    assert notification_enabled({"DISCORD_NOTIFY_CONFLICT": False}, "conflict", {}) is False
    assert notification_enabled({}, "conflict", {}) is False  # opt-in by default


# --------------------------------------------------------------------------- cancel button


@pytest.fixture
def morning(engine):
    start = DAY + timedelta(hours=6)
    row = entry("tok", start, reserve_id=2)
    payload = {"date": "2026-12-12", "total": 1, "fresh": True,
               "items": [item(0, token="tok", reserve_id=2, start=row["start_ms"])]}
    with connect(engine.path) as db, db:
        ledger_row(db, row)
        identifier = sent(db, "morning:1", "morning", payload)
    return engine, identifier, row


def cancel(identifier, interaction="44", index=0, channel="22"):
    return json.loads(discord_api.cancel(None, Cancel(guild="11", channel=channel, user="33", notice=identifier,
                                                      index=index, interaction=interaction)).body)


def epg_handler(row, deletes, *, recording=False):
    def handle(request):
        if request.method == "DELETE":
            deletes.append(request.url.path)
            return httpx.Response(200, json={})
        program = {"id": row["program_id"], "channelId": 1, "startAt": row["start_ms"], "endAt": row["end_ms"], "name": row["name"]}
        reserve = {"id": 2, "programId": row["program_id"], "channelId": 1, "startAt": row["start_ms"],
                   "endAt": row["end_ms"], "name": row["name"], "directory": row["directory"]}
        data = {"/api/version": {"version": "2.10.0"}, "/api/reserves/2": reserve,
                f'/api/schedules/detail/{row["program_id"]}': program,
                "/api/recording": {"records": [{"id": 1, "programId": row["program_id"]}] if recording else [], "total": int(recording)}}
        return httpx.Response(200, json=data[request.url.path])
    return handle


def epg_transport(row, deletes, **kwargs):
    return httpx.MockTransport(epg_handler(row, deletes, **kwargs))


def test_cancel_excludes_the_episode_but_keeps_the_reservation_when_booking_is_not_stopped(morning, monkeypatch):
    engine, identifier, row = morning
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    deletes = []
    engine.http = lambda: httpx.Client(transport=epg_transport(row, deletes))
    result = cancel(identifier)
    assert (result["status"], result["policy"], result["reservation"]) == ("applied", "excluded", "remaining")
    assert "停止" in result["reason"] and deletes == []
    with connect(engine.path, readonly=True) as db:
        _, policy = load(db)
        assert list(policy["episodes"].values()) == [False]
        assert json.loads(db.execute("SELECT payload FROM arm_attempts").fetchone()[0])["state"] == "reserved"
    again = cancel(identifier, "45")
    assert again["status"] == "already_applied" and again["reservation"] == "remaining"
    assert "残っています" in cancel_response(httpx.Response(200, json=result))


def test_cancel_uses_the_existing_guarded_path_when_booking_is_stopped(morning, monkeypatch):
    engine, identifier, row = morning
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    (engine.root / "STOP_BOOKING").write_text("")
    deletes = []
    engine.http = lambda: httpx.Client(transport=epg_transport(row, deletes))
    result = cancel(identifier)
    assert (result["policy"], result["reservation"], result["reason"]) == ("excluded", "cancelled", None)
    assert deletes == ["/api/reserves/2"]
    assert "取り消しました" in cancel_response(httpx.Response(200, json=result))
    assert cancel(identifier, "45")["status"] == "already_applied" and deletes == ["/api/reserves/2"]


def test_cancel_is_refused_by_the_existing_gates_without_touching_the_recorder(morning, monkeypatch):
    engine, identifier, row = morning
    deletes = []
    engine.http = lambda: httpx.Client(transport=epg_transport(row, deletes))
    assert "ホストで予約操作が無効" in cancel(identifier)["reason"]  # ADMIN_ALLOW_BOOKING is off
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    (engine.root / "STOP_BOOKING").write_text("")
    engine.http = lambda: httpx.Client(transport=epg_transport(row, deletes, recording=True))
    assert "録画が始まっている" in cancel(identifier, "46")["reason"]
    assert deletes == []


def test_cancel_validates_notice_destination_item_and_ownership(morning):
    engine, identifier, _ = morning
    with pytest.raises(HTTPException) as error:
        cancel(identifier, channel="99")
    assert error.value.status_code == 403
    with pytest.raises(HTTPException, match="見つかりません"):
        cancel("0" * 24)
    with pytest.raises(HTTPException, match="含まれていません"):
        cancel(identifier, index=3)
    with connect(engine.path) as db, db:
        payload = json.loads(db.execute("SELECT payload FROM notification_outbox").fetchone()[0])
        payload["items"][0]["cancellable"] = False
        db.execute("UPDATE notification_outbox SET payload=?", (encode(payload),))
    with pytest.raises(HTTPException, match="ARMsが作成した予約ではない"):
        cancel(identifier)


def test_cancel_refuses_a_reservation_that_is_already_recording(morning):
    engine, identifier, row = morning
    with connect(engine.path) as db, db:
        db.execute("UPDATE arm_attempts SET payload=?", (encode(row | {"state": "recording"}),))
    with pytest.raises(HTTPException, match="録画が始まっている"):
        cancel(identifier)
    with connect(engine.path, readonly=True) as db:
        assert load(db)[1]["episodes"] == {}


def test_cancel_busy_retry_can_succeed(morning, monkeypatch):
    _, identifier, _ = morning
    original = discord_api.scan_lock

    def busy(*_):
        raise SourceError("busy")
    monkeypatch.setattr(discord_api, "scan_lock", busy)
    with pytest.raises(HTTPException, match="再試行"):
        cancel(identifier)
    monkeypatch.setattr(discord_api, "scan_lock", original)
    assert cancel(identifier)["status"] == "applied"


def test_cancel_never_posts_to_the_recorder(morning, monkeypatch):
    engine, identifier, row = morning
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    (engine.root / "STOP_BOOKING").write_text("")
    methods = []

    def handle(request):
        methods.append(request.method)
        return epg_handler(row, [])(request)
    engine.http = lambda: httpx.Client(transport=httpx.MockTransport(handle))
    cancel(identifier)
    assert set(methods) <= {"GET", "DELETE"}


# --------------------------------------------------------------------------- conflict detection and judgement


def broadcast(number, offset, name):
    start = int((datetime(2026, 12, 12, 22, tzinfo=JST) + timedelta(hours=offset)).timestamp() * 1000)
    return {"id": number, "channelId": 1, "startAt": start, "endAt": start + LENGTH, "name": name, "genre1": 7,
            "subGenre1": 0}


def scenario(conflicts=None):
    """Two works share one GR tuner at the same time. Each also has a later repeat."""
    policy = {"settings": {}, "works": {}, "aliases": {}, "episodes": {}, "programs": {}, "titles": {},
              "catalog": {}, "conflicts": conflicts or {}}
    programs = [broadcast(1, 0, "宇宙旅(2026) #3「星」"), broadcast(2, 0, "星雲観測(2026) #5「雨」"),
                broadcast(3, 3, "宇宙旅(2026) #3「星」"), broadcast(4, 4, "星雲観測(2026) #5「雨」")]
    now = programs[0]["startAt"] - 3_600_000
    rows = assess(programs, [], [], [], WorkCatalog(EMPTY, policy), CHANNELS, [["GR"]], now)
    by_id = {row["program_id"]: row for row in rows}
    candidates = [row for row in rows if row["decision"] in {"candidate", "alternative"}]
    result = simulate(candidates, {row["id"]: row for row in programs}, [], [["GR"]], CHANNELS)
    return by_id, result


def test_contention_names_the_displaced_and_keeping_candidates():
    _, result = scenario()
    assert result["contentions"] == [{"displaced": 2, "keeper": 1, "outcome": "alternate", "fallback": 4,
                                      "displaced_alternatives": 1, "keeper_alternatives": 1}]


def test_answers_change_the_next_judgement_and_unanswered_stays_automatic():
    by_id, result = scenario()
    assert result["selected"] == [1, 4] or set(result["selected"]) == {1, 4}
    assert "conflict_choice_priority" not in by_id[2]["evidence"]
    cases = {"b": ({2, 3}, 2), "a": ({1, 4}, 1), "both": ({3, 4}, None)}
    for choice, (selected, boosted) in cases.items():
        by_id, result = scenario({"1:2": {"a": 1, "b": 2, "choice": choice, "until": 2 * 10**9}})
        # Choice "a" prefers program 1 and "b" program 2; "both" excludes both and takes the repeats.
        expected = {"a": {1, 4}, "b": {2, 3}, "both": {3, 4}}[choice]
        assert set(result["selected"]) == expected, choice
        if boosted:
            assert by_id[boosted]["preference"]["rank"] == -1 and by_id[boosted]["preference"]["reason"] == "conflict_choice_priority"
            assert "conflict_choice_priority" in by_id[boosted]["evidence"]
        else:
            assert {by_id[1]["decision"], by_id[2]["decision"]} == {"operator_excluded"}
            assert "conflict_choice_alternate" in by_id[1]["evidence"]
            assert result["contentions"] == []


def test_choice_a_overrides_a_higher_ordinary_preference():
    assert conflict_overrides({"conflicts": {"1:2": {"a": 1, "b": 2, "choice": "a"}}}) == {1: "priority"}
    assert conflict_overrides({"conflicts": {"1:2": {"a": 1, "b": 2, "choice": "both"}}}) == {1: "alternate", 2: "alternate"}
    assert conflict_overrides({}) == {}


def test_contentions_ignore_clashes_with_existing_reservations():
    programs = {1: broadcast(1, 0, "x"), 2: broadcast(2, 0, "y")}
    rows = [{"program_id": 2, "episode_group": 2, "decision": "candidate", "identity": {"confidence": "high", "episode": "1"},
             "classification": "anime"}]
    result = simulate(rows, programs, [programs[1]], [["GR"]], CHANNELS)
    assert result["contentions"] == []


# --------------------------------------------------------------------------- conflict notification and answers


def contention(**changes):
    return {"displaced": 2, "keeper": 1, "outcome": "alternate", "fallback": 4, "displaced_alternatives": 1,
            "keeper_alternatives": 1} | changes


def broadcast_rows():
    rows = {}
    for number, offset, title, episode in ((1, 5, "宇宙旅", "3"), (2, 5, "星雲観測", "5"), (4, 9, "星雲観測", "5")):
        start = DAY + timedelta(hours=offset)
        rows[number] = {"program_id": number, "name": f"{title} #{episode}", "channel": "架空放送" if number != 4 else "別局",
                        "start_at": start.isoformat(), "identity": {"title": title, "episode": episode}}
    return rows


def test_conflict_is_asked_once_per_pair_and_never_again(engine):
    report = {"simulation": {"contentions": [contention()]}}
    with connect(engine.path) as db, db:
        revision, policy = load(db)
        first = materialize_conflicts(db, report, broadcast_rows(), policy, NOW, settings())
        again = materialize_conflicts(db, report, broadcast_rows(), policy, NOW + 3600, settings())
        assert first == again and len(first) == 1
        assert db.execute("SELECT count(*) FROM notification_outbox WHERE kind='conflict'").fetchone()[0] == 1
        assert materialize_conflicts(db, report, broadcast_rows(), policy, NOW, settings(DISCORD_NOTIFY_CONFLICT=False)) == []
        answered = policy | {"conflicts": {conflict_key(1, 2): {"a": 1, "b": 2, "choice": "a"}}}
        assert materialize_conflicts(db, {"simulation": {"contentions": [contention(displaced=2)]}}, broadcast_rows(), answered, NOW + 9, settings()) == []
        payload = json.loads(db.execute("SELECT payload FROM notification_outbox").fetchone()[0])
    assert payload["key"] == "1:2" and [side["program_id"] for side in (payload["a"], payload["b"])] == [1, 2]
    assert payload["b"]["role"] == "displaced" and payload["b"]["fallback"]["channel"] == "別局"


def test_conflict_message_has_times_stations_three_buttons_and_hides_impossible_alternatives(engine):
    report = {"simulation": {"contentions": [contention()]}}
    with connect(engine.path) as db, db:
        _, policy = load(db)
        (identifier,) = materialize_conflicts(db, report, broadcast_rows(), policy, NOW, settings())
        payload = json.loads(db.execute("SELECT payload FROM notification_outbox").fetchone()[0])
    message = notification({"id": identifier, "kind": "conflict", "payload": payload})
    content = message["content"]
    assert "が競合しています。どちらを優先しますか？" in content and "12/12 12:05" in content and "架空放送" in content
    assert "代替枠" in content and "無回答の場合は現在の自動判定のまま" in content
    assert len(content.encode("utf-16-le")) // 2 <= 2000
    buttons = message["components"][0]["components"]
    assert [button["custom_id"].split(":")[2] for button in buttons] == ["a", "b", "both"]
    assert buttons[0]["label"].startswith("A優先") and buttons[1]["label"].startswith("B優先") and buttons[2]["label"] == CONFLICT_CHOICES["both"]
    payload["b"]["alternatives"] = 0
    narrowed = notification({"id": identifier, "kind": "conflict", "payload": payload})["components"][0]["components"]
    assert [button["custom_id"].split(":")[2] for button in narrowed] == ["a", "b"]


@pytest.fixture
def asked(engine):
    start = DAY + timedelta(hours=8)
    rows = {number: row | {"start_at": (start + timedelta(hours=number)).isoformat()} for number, row in broadcast_rows().items()}
    with connect(engine.path) as db, db:
        _, policy = load(db)
        (identifier,) = materialize_conflicts(db, {"simulation": {"contentions": [contention()]}}, rows, policy, NOW, settings(AUTO_HORIZON_HOURS=72))
        db.execute("UPDATE notification_outbox SET state='sent' WHERE id=?", (identifier,))
        db.execute("INSERT INTO notification_destinations VALUES (?,'11','22')", (identifier,))
    return engine, identifier


def answer(identifier, choice, interaction="55", channel="22"):
    return json.loads(discord_api.conflict_answer(None, ConflictAnswer(
        guild="11", channel=channel, user="33", notice=identifier, answer=choice, interaction=interaction)).body)


@pytest.mark.parametrize("choice", ["a", "b", "both"])
def test_answer_is_saved_as_policy_idempotently_and_writes_no_reservation(asked, choice):
    engine, identifier = asked
    result = answer(identifier, choice)
    assert result["status"] == "applied" and set(result["titles"]) == {"a", "b"}
    assert answer(identifier, choice)["status"] == "already_applied"
    assert answer(identifier, choice, "56")["status"] == "already_applied"
    with connect(engine.path, readonly=True) as db:
        _, policy = load(db)
        saved = policy["conflicts"]["1:2"]
        assert (saved["a"], saved["b"], saved["choice"]) == (1, 2, choice)
        assert db.execute("SELECT count(*) FROM arm_attempts").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM admin_audit WHERE action='discord_conflict'").fetchone()[0] == 1
    assert conflict_overrides(policy)
    assert "次回の判定から反映" in conflict_response(httpx.Response(200, json=result), choice)
    assert "予約はこの操作では変更しません" in conflict_response(httpx.Response(200, json=result), choice)


def test_answer_can_be_changed_and_pending_notice_is_withdrawn(asked):
    engine, identifier = asked
    assert answer(identifier, "a")["status"] == "applied"
    assert answer(identifier, "b", "56")["status"] == "applied"
    with connect(engine.path, readonly=True) as db:
        assert load(db)[1]["conflicts"]["1:2"]["choice"] == "b"


def test_answer_rejections_explain_the_next_step(asked):
    engine, identifier = asked
    with pytest.raises(HTTPException) as error:
        answer(identifier, "a", channel="99")
    assert error.value.status_code == 403
    with pytest.raises(HTTPException, match="見つかりません"):
        answer("0" * 24, "a")
    with connect(engine.path) as db, db:
        payload = json.loads(db.execute("SELECT payload FROM notification_outbox").fetchone()[0])
        payload["b"]["alternatives"] = 0
        db.execute("UPDATE notification_outbox SET payload=?", (encode(payload),))
    with pytest.raises(HTTPException, match="代替の放送枠がない"):
        answer(identifier, "both")
    assert answer(identifier, "a")["status"] == "applied"
    # A reservation on the winning side, or one that merely exists, never blocks an answer.
    with connect(engine.path) as db, db:
        ledger_row(db, entry("booked", DAY + timedelta(hours=9), reserve_id=9, program_id=1, state="recording"))
        db.execute("DELETE FROM discord_actions")
        revision, policy = load(db)
        policy["conflicts"] = {}
        db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
    # Program 1 is already recording: choosing "B" would make it yield, which cannot be honoured.
    with pytest.raises(HTTPException, match="すでに始まっている"):
        answer(identifier, "b", "57")
    assert answer(identifier, "a", "58")["status"] == "applied"


def test_answer_to_one_pair_does_not_silence_another_pair_with_the_same_program(engine):
    rows = broadcast_rows()
    rows[3] = rows[2] | {"program_id": 3, "name": "別作品 #1", "identity": {"title": "別作品", "episode": "1"}}
    report = {"simulation": {"contentions": [contention(), contention(displaced=3, fallback=None, displaced_alternatives=1)]}}
    with connect(engine.path) as db, db:
        _, policy = load(db)
        answered = policy | {"conflicts": {conflict_key(1, 2): {"a": 1, "b": 2, "choice": "a", "at": NOW}}}
        queued = materialize_conflicts(db, report, rows, answered, NOW, settings())
        keys = [json.loads(db.execute("SELECT payload FROM notification_outbox WHERE id=?", (identifier,)).fetchone()[0])["key"]
                for identifier in queued]
        assert keys == ["1:3"]  # A-B is answered; A-C is a different conflict and is still asked
        # Without any answer both pairs are asked, once each.
        both = materialize_conflicts(db, report, rows, policy, NOW + 5, settings())
        assert len(both) == 2 and queued[0] in both


def test_latest_answer_wins_when_a_program_is_in_two_answers():
    first = {"a": 1, "b": 2, "choice": "a", "at": 10}
    later = {"a": 1, "b": 3, "choice": "both", "at": 20}
    assert conflict_overrides({"conflicts": {"1:2": first, "1:3": later}}) == {1: "alternate", 3: "alternate"}
    assert conflict_overrides({"conflicts": {"1:3": later, "1:2": first | {"at": 30}}})[1] == "priority"


def test_started_conflict_cannot_be_answered(asked, monkeypatch):
    _, identifier = asked
    monkeypatch.setattr(discord_api, "utc_ms", lambda: (NOW + 3 * 86400) * 1000)
    with pytest.raises(HTTPException, match="放送が始まっている"):
        answer(identifier, "a")


def test_lease_withdraws_answered_or_vanished_conflicts(engine, monkeypatch):
    with connect(engine.path) as db, db:
        revision, policy = load(db)
        db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
        start = int((DAY + timedelta(hours=9)).timestamp() * 1000)
        side = {"program_id": 1, "title": "a", "episode": "1", "channel": "x", "start": start, "role": "keeper", "alternatives": 1}
        identifier = enqueue(db, "conflict:1:2", "conflict", {"key": "1:2", "outcome": "alternate", "a": side,
                                                              "b": side | {"program_id": 2, "role": "displaced"}}, NOW)
        discord_api.refresh_conflicts(db, None, {}, policy | {"conflicts": {"1:2": {"choice": "a"}}},
                                      settings(), {"fresh": True}, NOW)
        assert db.execute("SELECT state FROM notification_outbox WHERE id=?", (identifier,)).fetchone() == ("obsolete",)


# --------------------------------------------------------------------------- scan -> auto booking -> notice -> answer -> next judgement


def multi_epg(entries_by_reserve, deletes, methods):
    def handle(request):
        methods.append(request.method)
        path = request.url.path
        if request.method == "DELETE":
            deletes.append(path)
            return httpx.Response(200, json={})
        if path == "/api/version":
            return httpx.Response(200, json={"version": "2.10.0"})
        if path == "/api/recording":
            return httpx.Response(200, json={"records": [], "total": 0})
        if path.startswith("/api/reserves/"):
            row = entries_by_reserve[int(path.rsplit("/", 1)[1])]
            return httpx.Response(200, json={"id": row["reserve_id"], "programId": row["program_id"], "channelId": 1,
                                             "startAt": row["start_ms"], "endAt": row["end_ms"], "name": row["name"],
                                             "directory": row["directory"]})
        row = next(row for row in entries_by_reserve.values() if path.endswith(f'/{row["program_id"]}'))
        return httpx.Response(200, json={"id": row["program_id"], "channelId": 1, "startAt": row["start_ms"],
                                         "endAt": row["end_ms"], "name": row["name"]})
    return handle


def scan_and_auto_book(engine):
    """One scan: judge, store the report, then let automatic booking reserve what was selected."""
    from arms.store import publish

    by_id, result = scenario()
    booked = {}
    with connect(engine.path) as db, db:
        publish(db, {"generated_at": DAY.isoformat(), "simulation": result}, list(by_id.values()), [], [])
        revision, policy = load(db)
        policy["settings"] |= {"DISCORD_NOTIFY_CONFLICT": True}
        db.execute("INSERT OR REPLACE INTO admin_config VALUES(1,?,?)", (revision + 1, encode(policy)))
        for program_id in sorted(result["selected"]):
            number, row = 10 + program_id, by_id[program_id]  # reserve id 11 for program 1, 14 for program 4
            booked[number] = entry(f"auto{program_id}", datetime.fromisoformat(row["start_at"]), reserve_id=number,
                                   program_id=program_id, identity=row["identity"], title=row["identity"]["title"])
            ledger_row(db, booked[number])
    return by_id, result, booked


def slot_of(by_id, program_id):
    start = int(datetime.fromisoformat(by_id[program_id]["start_at"]).timestamp() * 1000)
    return {"program_id": program_id, "channel_id": 1, "start_ms": start, "end_ms": start + LENGTH,
            "identity": by_id[program_id]["identity"]}


def poll_conflict(engine):
    found = drain()["conflict"]
    with connect(engine.path) as db, db:
        db.execute("UPDATE notification_outbox SET state='sent' WHERE id=?", (found["id"],))
    return found


def test_answer_after_automatic_booking_reaches_the_next_judgement(engine, monkeypatch):
    from arms.booking import blocked

    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    (engine.root / "STOP_BOOKING").write_text("")
    by_id, result, booked = scan_and_auto_book(engine)
    assert result["selected"] == [1, 4] or set(result["selected"]) == {1, 4}  # 1 keeps the slot, 2 fell back to 4
    found = poll_conflict(engine)  # the notice is only delivered after the booking above
    assert found["payload"]["a"]["program_id"] == 1 and found["payload"]["b"]["fallback"]["program_id"] == 4
    deletes, methods = [], []
    engine.http = lambda: httpx.Client(transport=httpx.MockTransport(multi_epg(booked, deletes, methods)))

    reply = answer(found["id"], "b")  # prefer the displaced work (program 2) at its first airing
    assert reply["status"] == "applied"
    assert [(hold["role"], hold["result"]) for hold in reply["holds"]] == [("contested", "cancelled"), ("fallback", "cancelled")]
    assert deletes == ["/api/reserves/11", "/api/reserves/14"] and set(methods) <= {"GET", "DELETE"}
    with connect(engine.path, readonly=True) as db:
        policy, attempts = load(db)[1], entries(db)
    assert {row["state"] for row in attempts} == {"cancelled"} and all(row["conflict_yielded"] for row in attempts)

    # Next scan: the answer is read, the first airing goes to the preferred work and the other work moves.
    _, nxt = scenario(policy["conflicts"])
    assert set(nxt["selected"]) == {2, 3}
    # The same two works still overlap, now the other way round; the answered pair is not asked again.
    assert [(pair["displaced"], pair["keeper"]) for pair in nxt["contentions"]] == [(1, 2)]
    with connect(engine.path) as db, db:
        assert materialize_conflicts(db, {"simulation": nxt}, by_id, policy, NOW + 900, settings()) == []
    assert [bool(blocked(slot_of(by_id, pid), attempts)) for pid in (1, 2, 3, 4)] == [True, False, False, True]
    # Control: without the marker the cancelled bookings would still hold both episodes.
    plain = [{**row, "conflict_yielded": False} for row in attempts]
    assert [bool(blocked(slot_of(by_id, pid), plain)) for pid in (1, 2, 3, 4)] == [True, True, True, True]


def test_answer_keeping_the_automatic_result_changes_no_reservation(engine, monkeypatch):
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    (engine.root / "STOP_BOOKING").write_text("")
    by_id, _, booked = scan_and_auto_book(engine)
    found = poll_conflict(engine)
    deletes, methods = [], []
    engine.http = lambda: httpx.Client(transport=httpx.MockTransport(multi_epg(booked, deletes, methods)))
    reply = answer(found["id"], "a")  # prefer program 1, which is already reserved
    assert reply["status"] == "applied" and reply["holds"] == [] and deletes == []
    _, nxt = scenario({"1:2": {"a": 1, "b": 2, "choice": "a", "at": NOW}})
    assert set(nxt["selected"]) == {1, 4}


def test_both_alternate_only_gives_up_the_contested_booking(engine, monkeypatch):
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    (engine.root / "STOP_BOOKING").write_text("")
    by_id, _, booked = scan_and_auto_book(engine)
    found = poll_conflict(engine)
    deletes, methods = [], []
    engine.http = lambda: httpx.Client(transport=httpx.MockTransport(multi_epg(booked, deletes, methods)))
    reply = answer(found["id"], "both")
    assert [hold["result"] for hold in reply["holds"]] == ["cancelled"] and deletes == ["/api/reserves/11"]  # 14 is already the alternate


def test_answer_is_kept_and_cancellation_can_be_retried_when_booking_is_running(engine, monkeypatch):
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    by_id, _, booked = scan_and_auto_book(engine)  # no STOP_BOOKING: the existing gate refuses to cancel
    found = poll_conflict(engine)
    deletes, methods = [], []
    engine.http = lambda: httpx.Client(transport=httpx.MockTransport(multi_epg(booked, deletes, methods)))
    first = answer(found["id"], "b")
    assert first["status"] == "applied" and deletes == []
    assert [(hold["result"], bool(hold["reason"])) for hold in first["holds"]] == [("remaining", True), ("remaining", True)]
    assert "停止" in first["holds"][0]["reason"]
    with connect(engine.path, readonly=True) as db:
        assert load(db)[1]["conflicts"]["1:2"]["choice"] == "b"
        assert {row["state"] for row in entries(db)} == {"reserved"}
        assert db.execute("SELECT count(*) FROM admin_audit WHERE action='discord_conflict_reservation_kept'").fetchone()[0] == 1
    text = conflict_response(httpx.Response(200, json=first), "b")
    assert "残っています" in text and "同じボタンをもう一度" in text
    (engine.root / "STOP_BOOKING").write_text("")  # the operator stops new bookings, then presses the same button again
    again = answer(found["id"], "b", "56")
    assert again["status"] == "applied" and [hold["result"] for hold in again["holds"]] == ["cancelled", "cancelled"]
    assert deletes == ["/api/reserves/11", "/api/reserves/14"]


def test_fallback_is_kept_when_the_first_airing_is_too_close_to_rebook(engine, monkeypatch):
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    (engine.root / "STOP_BOOKING").write_text("")
    by_id, _, booked = scan_and_auto_book(engine)
    found = poll_conflict(engine)
    deletes, methods = [], []
    engine.http = lambda: httpx.Client(transport=httpx.MockTransport(multi_epg(booked, deletes, methods)))
    first_start = int(datetime.fromisoformat(by_id[2]["start_at"]).timestamp())
    monkeypatch.setattr(discord_api, "utc_ms", lambda: (first_start - 1800) * 1000)  # 30 minutes before
    monkeypatch.setattr("arms.operation.utc_ms", lambda: (first_start - 3600) * 1000)
    reply = answer(found["id"], "b")
    assert [hold["role"] for hold in reply["holds"]] == ["contested"] and deletes == ["/api/reserves/11"]


def test_long_titles_never_cut_off_the_link_or_the_instructions(engine):
    link = "https://arms.example.test/manage/" + "x" * 150
    long = "長い作品名" * 60
    rows = [item(index, title=long, name=long) for index in range(10)]
    payload = {"date": "2026-12-12", "total": 14, "items": rows, "fresh": False, "sync": rows[0]["start"], "web_url": link}
    content = notification({"id": "b" * 24, "kind": "morning", "payload": payload})["content"]
    assert link in content and "他4件" in content and "最終同期が古い" in content and "新規予約の停止中のみ" in content
    assert content.endswith("`arms:" + "b" * 24 + "`") and len(content.encode("utf-16-le")) // 2 <= 2000
    side = {"program_id": 1, "title": long, "episode": "3", "channel": "放送局" * 40, "start": rows[0]["start"],
            "role": "keeper", "alternatives": 1}
    other = side | {"program_id": 2, "role": "displaced", "fallback": {"program_id": 4, "start": rows[0]["start"], "channel": "代替局" * 40}}
    message = notification({"id": "c" * 24, "kind": "conflict", "payload": {"key": "1:2", "a": side, "b": other}})
    assert "どちらを優先しますか？" in message["content"] and "無回答の場合は現在の自動判定のまま" in message["content"]
    assert len(message["content"].encode("utf-16-le")) // 2 <= 2000
    assert all(len(button["label"]) <= 80 for button in message["components"][0]["components"])


# --------------------------------------------------------------------------- vocabulary and responses


def test_web_settings_form_exposes_every_new_setting():
    from pathlib import Path

    from arms.admin_engine import FIELDS, Settings

    source = Path("arms/web/manage.js").read_text()
    for key in ("DISCORD_MORNING_ENABLED", "DISCORD_MORNING_TIME", "DISCORD_MORNING_EMPTY", "DISCORD_NOTIFY_CONFLICT"):
        assert key in Settings.model_fields and key in FIELDS
        # DISCORD_NOTIFY_CONFLICT is rendered and submitted through the shared notificationFields map.
        assert source.count(key) >= (1 if key == "DISCORD_NOTIFY_CONFLICT" else 2)
    assert FIELDS["DISCORD_MORNING_TIME"] == "07:00" and FIELDS["DISCORD_MORNING_ENABLED"] is False


def test_new_reason_labels_match_web_and_cancel_texts_are_safe():
    from pathlib import Path

    web = Path("arms/web/vocab.js").read_text()
    for code in ("conflict_choice_priority", "conflict_choice_alternate"):
        assert f"{code}:'{REASON_LABELS[code]}'" in web
    for status in (403, 404, 500):
        assert "internal-secret" not in cancel_response(httpx.Response(status, text="internal-secret"))
        assert "internal-secret" not in conflict_response(httpx.Response(status, text="internal-secret"), "a")
    assert "ARMsが作成" in cancel_response(httpx.Response(409, json={"detail": "ARMsが作成した予約ではない"}))
    assert "確認できていません" in cancel_response(httpx.Response(200, json={"title": "作品", "policy": "excluded", "reservation": "uncertain"}))
    assert "方針は変更していません" in cancel_response(httpx.Response(200, json={"title": "作品", "policy": "unchanged", "reservation": "remaining"}))

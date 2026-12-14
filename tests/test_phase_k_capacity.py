"""Phase K: usage-rate alert for EPGStation's recording storage. Mock only: no Discord, no recorder."""
import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

from arms.admin_api import Access
from arms.admin_engine import Command, Engine, config_view
from arms.api import app
from arms.capacity import REPEAT_SECONDS, discard_superseded, evaluate, fetch, level_of, view
from arms.discord_bot import notification
from arms.notices import discard_disabled_notices, lease, notification_enabled
from arms.policy import load
from arms.sources import JST, Epg, SourceError
from arms.store import connect

NOW = int(datetime(2026, 12, 14, 12, tzinfo=JST).timestamp())
HOUR = 3600
GB = 10**9
SECRET = "fictional-internal-secret-for-tests-only"


# --------------------------------------------------------------------------- helpers

def disk(used, free=None, *, name="recorded", total=None):
    """One /api/storages item. By default `used` and `free` are permille of a 1 TB disk."""
    free = 1000 - used if free is None else free
    total = used + free if total is None else total
    return {"name": name, "total": total * GB, "used": used * GB, "available": free * GB}


def read(handler, name="recorded", now=NOW):
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return fetch(Epg(client, "http://epg.test"), name, now)


def serving(*items):
    return lambda request: httpx.Response(200, json={"items": list(items)})


def reading(used, free=None, **kwargs):
    result = read(serving(disk(used, free, **kwargs)))
    assert result["ok"]
    return result


def notices(db):
    """Capacity notices in the order they were queued: (level, state)."""
    return [(json.loads(raw)["value"], state) for raw, state in db.execute(
        "SELECT payload,state FROM notification_outbox WHERE kind='capacity' ORDER BY rowid")]


def signals(db):
    return db.execute("SELECT * FROM notification_signals WHERE id LIKE 'capacity:%' ORDER BY id").fetchall()


@pytest.fixture
def db(tmp_path):
    with connect(tmp_path / "arm.sqlite") as db, db:
        yield db


def step(db, permille, at, settings=None):
    """Observe `permille`/10 percent at `at` seconds after NOW; report whether a notice was queued."""
    return evaluate(db, reading(permille), settings or {}, NOW + at) is not None


# --------------------------------------------------------------------------- fetching


def test_fetch_picks_the_recording_root_with_one_get():
    calls = []

    def handle(request):
        calls.append((request.method, request.url.path))
        return serving(disk(10, name="other"), disk(800, name="recorded"), disk(999, name="third"))(request)

    result = read(handle)
    assert calls == [("GET", "/api/storages")]
    assert result == {"ok": True, "reason": "ok", "name": "recorded", "total_bytes": 1000 * GB,
                      "used_bytes": 800 * GB, "free_bytes": 200 * GB, "used_percent": 80.0,
                      "observed_at": datetime.fromtimestamp(NOW, JST).isoformat()}
    assert read(handle, name="third")["used_percent"] == 99.9


def test_usage_ignores_filesystem_reserved_blocks():
    # 800 used + 200 offered out of 1100: df says 80%, used/total would say 72.7%.
    result = reading(800, 200, total=1100)
    assert (result["used_percent"], result["total_bytes"], level_of(result, {})) == (80.0, 1100 * GB, "warning")


def test_displayed_percentage_never_rounds_up_across_a_threshold():
    result = reading(79999, 20001)
    assert (result["used_percent"], level_of(result, {})) == (79.9, "ok")


def test_a_single_differently_named_storage_is_taken_as_the_recording_storage():
    # Current behaviour, wider than the spec's "item name matches the recording root".
    result = read(serving(disk(500, name="videos")))
    assert (result["ok"], result["name"]) == (True, "videos")


def raising(error):
    def handle(request):
        raise error("fixture", request=request)
    return handle


def answering(status=200, **kwargs):
    return lambda request: httpx.Response(status, **kwargs)


def broken(**changes):
    item = disk(950) | changes
    return serving({key: value for key, value in item.items() if value is not None})


FAILURES = {
    "http-500": (answering(500), "fetch_failed"),
    "http-404": (answering(404), "fetch_failed"),
    "redirect": (answering(302, headers={"Location": "http://elsewhere.test/"}), "fetch_failed"),
    "timeout": (raising(httpx.ReadTimeout), "fetch_failed"),
    "connect": (raising(httpx.ConnectError), "fetch_failed"),
    "invalid-json": (answering(content=b"<html>not json"), "fetch_failed"),
    "empty-body": (answering(content=b""), "fetch_failed"),
    "json-list": (answering(json=[disk(950)]), "invalid_response"),
    "json-null": (answering(content=b"null"), "invalid_response"),
    "no-items": (answering(json={}), "invalid_response"),
    "items-object": (answering(json={"items": {}}), "invalid_response"),
    "item-not-object": (serving("recorded"), "invalid_response"),
    "empty-items": (serving(), "storage_not_found"),
    "name-not-listed": (serving(disk(950, name="a"), disk(950, name="b")), "storage_not_found"),
    "names-missing": (serving(*[{k: v for k, v in disk(950).items() if k != "name"}] * 2), "storage_not_found"),
    "zero-total": (broken(total=0), "invalid_response"),
    "zero-used-and-free": (broken(used=0, available=0), "invalid_response"),
    "negative": (broken(used=-1), "invalid_response"),
    "float": (broken(used=1.5), "invalid_response"),
    "string": (broken(available="50"), "invalid_response"),
    "boolean": (broken(total=True), "invalid_response"),
    "missing-total": (broken(total=None), "invalid_response"),
    "missing-used": (broken(used=None), "invalid_response"),
    "missing-available": (broken(available=None), "invalid_response"),
}


@pytest.mark.parametrize("handler,reason", FAILURES.values(), ids=FAILURES)
def test_failed_read_neither_notifies_nor_resets(db, handler, reason):
    assert step(db, 850, 0)
    before = signals(db), notices(db)
    result = read(handler)
    assert (result["ok"], result["reason"]) == (False, reason)
    assert level_of(result, {}) == "unknown"
    # Even long after the repeat window, a failed read is not an observation.
    assert evaluate(db, result, {}, NOW + 3 * REPEAT_SECONDS) is None
    assert (signals(db), notices(db)) == before
    assert not step(db, 850, HOUR)


# --------------------------------------------------------------------------- judgement


@pytest.mark.parametrize("permille,level", [(0, "ok"), (799, "ok"), (800, "warning"), (801, "warning"),
                                            (899, "warning"), (900, "danger"), (1000, "danger")])
def test_default_threshold_boundaries(db, permille, level):
    assert level_of(reading(permille), {}) == level
    evaluate(db, reading(permille), {}, NOW)
    assert notices(db) == ([] if level == "ok" else [(level, "pending")])


def test_boundaries_are_exact_for_byte_counts():
    def level(used, free):
        return level_of({"ok": True, "used_bytes": used, "free_bytes": free}, {})

    for scale in (7, 10**9 + 7, 3 * 10**15 + 1):
        assert level(8 * scale, 2 * scale) == "warning"
        assert level(8 * scale - 1, 2 * scale + 1) == "ok"
        assert level(9 * scale, scale) == "danger"
        assert level(9 * scale - 1, scale + 1) == "warning"


@pytest.mark.parametrize("warning,danger", [(50, 60), (1, 99), (98, 99), (1, 2)])
def test_custom_threshold_boundaries(db, warning, danger):
    settings = {"CAPACITY_WARNING_PERCENT": warning, "CAPACITY_DANGER_PERCENT": danger}
    levels = [level_of(reading(value), settings)
              for value in (warning * 10 - 1, warning * 10, danger * 10 - 1, danger * 10)]
    assert levels == ["ok", "warning", "warning", "danger"]
    assert evaluate(db, reading(danger * 10), settings, NOW)
    payload = json.loads(db.execute("SELECT payload FROM notification_outbox").fetchone()[0])
    assert (payload["warning_percent"], payload["danger_percent"], payload["value"]) == (warning, danger, "danger")


def test_notice_payload_carries_usage_free_space_and_thresholds(db):
    identifier = evaluate(db, reading(855), {}, NOW)
    row = db.execute("SELECT id,kind,payload,state,due FROM notification_outbox").fetchone()
    assert (row[0], row[1], row[3], row[4]) == (identifier, "capacity", "pending", NOW)
    assert json.loads(row[2]) == {"name": "recorded", "total_bytes": 1000 * GB, "used_bytes": 855 * GB,
                                  "free_bytes": 145 * GB, "used_percent": 85.5, "value": "warning", "at": NOW,
                                  "warning_percent": 80, "danger_percent": 90,
                                  "target": "録画ストレージ使用率", "safety": None,
                                  "impact": "使用率 85.5% · 空き 145.0 GB", "check": "閾値 警告80% · 危険90%"}


# --------------------------------------------------------------------------- suppression and transitions


@pytest.mark.parametrize("permille", [850, 950])
def test_same_level_is_sent_once_per_24_hours(db, permille):
    assert REPEAT_SECONDS == 24 * HOUR
    assert step(db, permille, 0)
    assert not step(db, permille, 1)
    assert not step(db, permille, REPEAT_SECONDS - 1)
    assert step(db, permille, REPEAT_SECONDS)
    # The window restarts at the latest notice.
    assert not step(db, permille, 2 * REPEAT_SECONDS - 1)
    assert step(db, permille, 2 * REPEAT_SECONDS)


def test_escalation_is_immediate_and_supersedes_the_pending_warning(db):
    assert not step(db, 500, 0)
    assert step(db, 800, 1)
    assert step(db, 900, 2)
    assert notices(db) == [("warning", "obsolete"), ("danger", "pending")]


def test_first_observation_at_danger_covers_the_warning_level(db):
    assert step(db, 950, 0)
    assert notices(db) == [("danger", "pending")]
    assert [row[0] for row in signals(db)] == ["capacity:danger", "capacity:warning"]
    assert not step(db, 850, HOUR)


def test_danger_to_warning_is_suppressed_until_the_window_ends(db):
    assert step(db, 950, 0)
    assert not step(db, 850, HOUR)
    assert not step(db, 850, REPEAT_SECONDS - 1)
    assert step(db, 850, REPEAT_SECONDS)
    assert notices(db) == [("danger", "obsolete"), ("warning", "pending")]
    assert step(db, 950, REPEAT_SECONDS + 1)


@pytest.mark.parametrize("lower", [800, 850, 899])
def test_rising_to_danger_again_within_24_hours_is_sent_at_once(db, lower):
    assert step(db, 950, 0)
    assert not step(db, lower, HOUR)
    assert [row[0] for row in signals(db)] == ["capacity:warning"]
    assert step(db, 950, 2 * HOUR)
    assert notices(db) == [("danger", "obsolete"), ("danger", "pending")]
    # The 24 hour window then runs from the latest notice.
    assert not step(db, 950, 2 * HOUR + REPEAT_SECONDS - 1)
    assert step(db, 950, 2 * HOUR + REPEAT_SECONDS)


def test_a_delivered_danger_is_followed_by_another_after_95_85_95(db):
    assert step(db, 950, 0)
    db.execute("UPDATE notification_outbox SET state='sent'")
    assert not step(db, 850, HOUR)
    assert step(db, 950, 2 * HOUR)
    assert notices(db) == [("danger", "sent"), ("danger", "pending")]


def test_a_failed_read_does_not_count_as_a_drop(db):
    assert step(db, 950, 0)
    assert evaluate(db, {"ok": False, "reason": "fetch_failed"}, {}, NOW + HOUR) is None
    assert not step(db, 950, 2 * HOUR)


@pytest.mark.parametrize("permille", [850, 950])
def test_dropping_below_warning_resets_and_obsoletes_the_pending_notice(db, permille):
    assert step(db, permille, 0)
    assert not step(db, 799, 1)
    assert signals(db) == [] and [state for _, state in notices(db)] == ["obsolete"]
    assert step(db, permille, 2)
    assert [state for _, state in notices(db)] == ["obsolete", "pending"]


def test_reset_leaves_delivered_notices_and_other_kinds_alone(db):
    assert step(db, 850, 0)
    db.execute("UPDATE notification_outbox SET state='sent'")
    db.execute("INSERT INTO notification_outbox(id,kind,payload,state,due) VALUES ('other','result','{}','pending',0)")
    db.execute("INSERT INTO notification_signals VALUES ('storage','warning',0,0,1)")
    assert not step(db, 100, 1)
    assert notices(db) == [("warning", "sent")]
    assert db.execute("SELECT state FROM notification_outbox WHERE id='other'").fetchone() == ("pending",)
    assert db.execute("SELECT value FROM notification_signals WHERE id='storage'").fetchone() == ("warning",)


def test_flapping_between_warning_and_danger_sends_every_rise_but_not_the_drops(db):
    sent = [step(db, permille, at * 600) for at, permille in enumerate([850, 950, 850, 950, 899, 900, 850])]
    assert sent == [True, True, False, True, False, True, False]
    assert notices(db) == [("warning", "obsolete"), ("danger", "obsolete"), ("danger", "obsolete"),
                           ("danger", "pending")]


def test_flapping_around_the_warning_threshold_notifies_after_every_reset(db):
    # Falling below the threshold resets, as specified: there is no hysteresis, and only one notice stays queued.
    sent = [step(db, permille, at * 600) for at, permille in enumerate([800, 799, 800, 799, 800])]
    assert sent == [True, False, True, False, True]
    assert [state for _, state in notices(db)] == ["obsolete", "obsolete", "pending"]


# --------------------------------------------------------------------------- enable toggle


def test_disabled_toggle_queues_nothing_and_enabling_notifies_at_once(db):
    off = {"DISCORD_NOTIFY_CAPACITY": False}
    assert not step(db, 850, 0, off) and not step(db, 950, 1, off)
    assert notices(db) == [] and signals(db) == []
    assert step(db, 950, 2, {"DISCORD_NOTIFY_CAPACITY": True})


def test_reset_still_happens_while_disabled(db):
    assert step(db, 850, 0)
    assert not step(db, 100, 1, {"DISCORD_NOTIFY_CAPACITY": False})
    assert signals(db) == [] and notices(db) == [("warning", "obsolete")]


def test_a_drop_while_disabled_still_rearms_danger(db):
    assert step(db, 950, 0)
    assert not step(db, 850, HOUR, {"DISCORD_NOTIFY_CAPACITY": False})
    assert step(db, 950, 2 * HOUR)


def test_toggle_revokes_only_pending_capacity_notices(db):
    assert notification_enabled({}, "capacity", {})
    assert not notification_enabled({"DISCORD_NOTIFY_CAPACITY": False}, "capacity", {})
    # It is independent of the NAS free-space alert, in both directions.
    assert notification_enabled({"DISCORD_NOTIFY_STORAGE": False}, "capacity", {})
    assert notification_enabled({"DISCORD_NOTIFY_CAPACITY": False}, "storage", {"value": "danger"})
    assert step(db, 850, 0)
    discard_disabled_notices(db, {})
    assert notices(db) == [("warning", "pending")]
    discard_disabled_notices(db, {"DISCORD_NOTIFY_CAPACITY": False})
    assert notices(db) == [("warning", "obsolete")]


@pytest.mark.parametrize("later", [100, 950], ids=["reset", "escalated"])
def test_retried_notice_is_not_resent_after_it_was_superseded(db, later):
    from arms.notices import acknowledge

    step(db, 850, 0)
    item = lease(db, NOW)
    step(db, later, 60)
    assert acknowledge(db, item["id"], item["lease"], "retry", NOW + 61)
    discard_superseded(db)  # what /internal/discord/lease runs before handing out the next notice
    assert ("warning", "pending") not in notices(db)


def test_the_current_notice_survives_a_retry(db):
    from arms.notices import acknowledge

    step(db, 850, 0)
    item = lease(db, NOW)
    step(db, 850, 60)
    assert acknowledge(db, item["id"], item["lease"], "retry", NOW + 61)
    discard_superseded(db)
    assert notices(db) == [("warning", "pending")]


# --------------------------------------------------------------------------- management settings and state


@pytest.fixture
def engine(tmp_path):
    engine = Engine(tmp_path)
    engine.initialize()
    return engine


def save(engine, **values):
    with connect(engine.path, readonly=True) as db:
        revision, _ = load(db)
    return engine.mutate(Command(operation="settings", revision=revision, settings=values))


def persisted(engine):
    with connect(engine.path, readonly=True) as db:
        return config_view(load(db)[1])


def capacity_settings(engine):
    view = persisted(engine)
    return view["CAPACITY_WARNING_PERCENT"], view["CAPACITY_DANGER_PERCENT"], view["DISCORD_NOTIFY_CAPACITY"]


def test_settings_defaults_and_persistence(engine):
    assert capacity_settings(engine) == (80, 90, True)
    save(engine, CAPACITY_WARNING_PERCENT=1, CAPACITY_DANGER_PERCENT=99, DISCORD_NOTIFY_CAPACITY=False)
    assert capacity_settings(Engine(engine.root)) == (1, 99, False)
    save(engine, SCAN_INTERVAL=300)
    assert capacity_settings(engine) == (1, 99, False)


@pytest.mark.parametrize("field", ["CAPACITY_WARNING_PERCENT", "CAPACITY_DANGER_PERCENT"])
@pytest.mark.parametrize("value", [-1, 0, 100, 101, 80.5, "high"])
def test_settings_reject_out_of_range_thresholds(engine, field, value):
    with pytest.raises(ValueError):
        save(engine, **{field: value})
    assert capacity_settings(engine) == (80, 90, True)


@pytest.mark.parametrize("values", [
    {"CAPACITY_WARNING_PERCENT": 90}, {"CAPACITY_WARNING_PERCENT": 95}, {"CAPACITY_DANGER_PERCENT": 80},
    {"CAPACITY_DANGER_PERCENT": 70}, {"CAPACITY_WARNING_PERCENT": 60, "CAPACITY_DANGER_PERCENT": 60},
    {"CAPACITY_WARNING_PERCENT": 70, "CAPACITY_DANGER_PERCENT": 60},
])
def test_settings_require_warning_below_danger(engine, values):
    with pytest.raises(SourceError, match="使用率の危険は警告より大きい"):
        save(engine, **values)
    assert capacity_settings(engine) == (80, 90, True)


def test_settings_order_is_checked_against_persisted_values(engine):
    save(engine, CAPACITY_WARNING_PERCENT=40, CAPACITY_DANGER_PERCENT=50)
    with pytest.raises(SourceError, match="使用率"):
        save(engine, CAPACITY_WARNING_PERCENT=50)
    save(engine, CAPACITY_DANGER_PERCENT=41)
    assert capacity_settings(engine) == (40, 41, True)
    # Moving both at once past the old values is valid.
    save(engine, CAPACITY_WARNING_PERCENT=95, CAPACITY_DANGER_PERCENT=96)
    assert capacity_settings(engine) == (95, 96, True)


def test_thresholds_come_from_management_settings_not_the_environment(engine, monkeypatch):
    monkeypatch.setenv("ARMS_CAPACITY_WARNING_PERCENT", "10")
    monkeypatch.setenv("ARMS_CAPACITY_DANGER_PERCENT", "not-a-number")
    assert capacity_settings(engine) == (80, 90, True)


def test_view_model():
    assert view(None, {}) == {"ok": False, "reason": "not_checked", "level": "unknown", "warning_percent": 80,
                              "danger_percent": 90, "notify": True}
    shown = view(reading(850), {"CAPACITY_WARNING_PERCENT": 50, "CAPACITY_DANGER_PERCENT": 85,
                                "DISCORD_NOTIFY_CAPACITY": False})
    assert (shown["level"], shown["warning_percent"], shown["danger_percent"], shown["notify"]) == (
        "danger", 50, 85, False)
    failed = view(read(answering(500)), {})
    assert (failed["level"], failed["reason"]) == ("unknown", "fetch_failed")


# --------------------------------------------------------------------------- the real scan path


class Recorder:
    """Mock EPGStation and Mirakurun behind the real scan."""

    def __init__(self):
        self.requests = []
        self.failing = set()
        self.storages = serving(disk(100, name="other"), disk(850))

    def __call__(self, request):
        self.requests.append((request.method, request.url.path))
        path = request.url.path
        if path in self.failing:
            return httpx.Response(500)
        if path == "/api/storages":
            return self.storages(request)
        answers = {"/api/channels": [], "/api/schedules": [], "/api/services": [], "/api/tuners": [],
                   "/api/recorded": {"records": [], "total": 0}, "/api/recording": {"records": [], "total": 0},
                   "/api/reserves": {"reserves": [], "total": 0}, "/api/version": {"version": "2.10.0"},
                   "/api/config": {"recorded": ["recorded"], "encode": []}}
        return httpx.Response(200, json=answers[path]) if path in answers else httpx.Response(404)

    def storage_calls(self):
        return [method for method, path in self.requests if path == "/api/storages"]


@pytest.fixture
def scanner(engine, monkeypatch):
    recorder, clock, real = Recorder(), [NOW], httpx.Client
    monkeypatch.setattr("arms.service.httpx", SimpleNamespace(
        Client=lambda **options: real(transport=httpx.MockTransport(recorder), **options)))
    monkeypatch.setattr("arms.service.time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr("arms.sources.time.sleep", lambda _: None)
    monkeypatch.setenv("ARMS_CALENDAR_ENABLED", "0")
    for name in ("ARMS_NAS", "ARM_NAS", "ARMS_PUBLISH_REPLICA", "ARMS_RECORDING_ROOT", "ARM_RECORDING_ROOT"):
        monkeypatch.delenv(name, raising=False)

    def scan(at=0, expect="done"):
        clock[0] = NOW + at
        engine.run_job("periodic", None)
        assert engine.job["status"] == expect, engine.job

    def outbox():
        with connect(engine.path, readonly=True) as db:
            return notices(db)

    return SimpleNamespace(engine=engine, recorder=recorder, scan=scan, outbox=outbox,
                           state=lambda: engine.snapshot()["capacity"])


def test_scan_reads_storages_with_get_only_and_queues_one_notice(scanner):
    assert scanner.state()["reason"] == "not_checked"
    scanner.scan()
    assert scanner.recorder.storage_calls() == ["GET"]
    assert {method for method, _ in scanner.recorder.requests} == {"GET"}
    assert scanner.outbox() == [("warning", "pending")]
    state = scanner.state()
    assert (state["ok"], state["level"], state["used_percent"], state["free_bytes"], state["total_bytes"],
            state["warning_percent"], state["danger_percent"], state["notify"]) == (
        True, "warning", 85.0, 150 * GB, 1000 * GB, 80, 90, True)
    scanner.scan(HOUR)
    assert scanner.outbox() == [("warning", "pending")]
    scanner.scan(REPEAT_SECONDS)
    assert scanner.outbox() == [("warning", "obsolete"), ("warning", "pending")]


def test_scans_at_95_85_95_percent_queue_a_second_danger_notice(scanner):
    for at, permille in enumerate([950, 850, 950]):
        scanner.recorder.storages = serving(disk(permille))
        scanner.scan(at * HOUR)
    assert scanner.outbox() == [("danger", "obsolete"), ("danger", "pending")]


@pytest.mark.parametrize("failure", ["http", "timeout", "invalid-json", "missing"])
def test_failing_storages_does_not_fail_the_scan_or_reset(scanner, failure):
    scanner.scan()
    with connect(scanner.engine.path, readonly=True) as db:
        before = signals(db)
    scanner.recorder.storages = {"http": answering(503), "timeout": raising(httpx.ReadTimeout),
                                 "invalid-json": answering(content=b"{"),
                                 "missing": serving()}[failure]
    scanner.scan(2 * REPEAT_SECONDS)
    assert scanner.engine.job["result"]["run_id"]
    with connect(scanner.engine.path, readonly=True) as db:
        assert signals(db) == before and notices(db) == [("warning", "pending")]
        report = json.loads(db.execute("SELECT report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone()[0])
    assert report["recording_storage"]["ok"] is False
    assert any(warning.startswith("EPGStation storages:") for warning in report["warnings"])
    assert (scanner.state()["ok"], scanner.state()["level"]) == (False, "unknown")
    assert set(scanner.recorder.storage_calls()) == {"GET"}


def test_first_scan_with_failing_storages_succeeds_silently(scanner):
    scanner.recorder.failing.add("/api/storages")
    scanner.scan()
    assert scanner.outbox() == [] and scanner.state()["reason"] == "fetch_failed"


def test_a_later_scan_failure_does_not_hold_back_the_alert(scanner):
    scanner.recorder.failing.add("/api/version")
    scanner.scan(expect="error")
    assert scanner.outbox() == [("warning", "pending")]


def test_scan_uses_the_persisted_thresholds_and_toggle(scanner):
    scanner.recorder.storages = serving(disk(650))
    scanner.scan()
    assert scanner.outbox() == [] and scanner.state()["level"] == "ok"
    save(scanner.engine, CAPACITY_WARNING_PERCENT=50, CAPACITY_DANGER_PERCENT=60, DISCORD_NOTIFY_CAPACITY=False)
    scanner.scan(1)
    assert scanner.outbox() == [] and (scanner.state()["level"], scanner.state()["notify"]) == ("danger", False)
    save(scanner.engine, DISCORD_NOTIFY_CAPACITY=True)
    scanner.scan(2)
    assert scanner.outbox() == [("danger", "pending")]
    save(scanner.engine, CAPACITY_WARNING_PERCENT=70, CAPACITY_DANGER_PERCENT=80)
    scanner.scan(3)
    assert scanner.outbox() == [("danger", "obsolete")] and scanner.state()["level"] == "ok"


def test_scan_matches_the_configured_recording_root(scanner, monkeypatch):
    monkeypatch.setenv("ARMS_RECORDING_ROOT", "videos")
    scanner.recorder.storages = serving(disk(100), disk(950, name="videos"))
    scanner.scan()
    assert scanner.outbox() == [("danger", "pending")] and scanner.state()["name"] == "videos"


def test_admin_state_exposes_capacity_over_http(scanner, monkeypatch):
    scanner.scan()
    origin, password = "https://manager.test", "fixture-only-password"
    monkeypatch.setattr(app.state, "management", (scanner.engine, Access(origin, password)), raising=False)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
            assert (await client.post("/admin/login", json={"password": password},
                                      headers={"Origin": origin})).status_code == 200
            return (await client.get("/admin/state")).json()

    state = asyncio.run(run())
    assert (state["capacity"]["level"], state["capacity"]["used_percent"]) == ("warning", 85.0)
    assert state["settings"]["CAPACITY_DANGER_PERCENT"] == 90 and state["settings"]["DISCORD_NOTIFY_CAPACITY"]


# --------------------------------------------------------------------------- Discord delivery


@pytest.mark.parametrize("permille,name,exceeded", [(805, "警告", "警告80%"), (955, "危険", "危険90%")])
def test_discord_message(db, permille, name, exceeded):
    identifier = evaluate(db, reading(permille), {}, NOW)
    item = lease(db, NOW)
    assert item["kind"] == "capacity"
    message = notification(item)
    content = message["content"]
    for text in (f"使用率：{name}", f"使用率 {permille / 10:.1f}%", f"空き {1000 - permille}.0 GB", "総容量 1000.0 GB",
                 "閾値 警告80% · 危険90%", exceeded, "12/14 12:00", f"`arms:{identifier}`"):
        assert text in content
    assert message["nonce"] == identifier and message["enforce_nonce"]
    assert message["allowed_mentions"] == {"parse": []} and "components" not in message


@pytest.fixture
def gateway(engine, tmp_path, monkeypatch):
    """The real internal routes with their real authentication and destination checks."""
    secret = tmp_path / "fixture.secret"
    secret.write_text(SECRET)
    for key, value in {"DISCORD_API_SECRET_FILE": str(secret), "DISCORD_GUILD": "11", "DISCORD_CHANNEL": "22",
                       "DISCORD_WARNING_CHANNEL": "55", "DISCORD_TEST_CHANNEL": "99", "DISCORD_USERS": "33",
                       # Keep unrelated health notices out of the queue.
                       "DISCORD_EXTERNAL_ALERTS": "epg,tuner,worker,reservation,storage"}.items():
        monkeypatch.setenv("ARMS_" + key, value)
    monkeypatch.delenv("ARMS_DISCORD_TEST_ONLY", raising=False)
    monkeypatch.setattr(app.state, "management", (engine, Access("https://manager.test", "fixture-only-password")),
                        raising=False)

    def post(route, body):
        async def run():
            async with httpx.AsyncClient(base_url="http://engine.test", transport=httpx.ASGITransport(app=app)) as api:
                return await api.post("/internal/discord/" + route, json=body,
                                      headers={"Authorization": "Bearer " + SECRET})
        response = asyncio.run(run())
        assert response.status_code == 200, response.text
        return response.json()

    def queue(permille=850):
        with connect(engine.path) as db, db:
            return evaluate(db, reading(permille), {}, int(datetime.now(JST).timestamp()) - 5)

    def states():
        with connect(engine.path, readonly=True) as db:
            return notices(db)

    return SimpleNamespace(engine=engine, post=post, queue=queue, states=states,
                           lease=lambda channel="22": post("lease", {"guild": "11", "channel": channel})["item"])


def test_payload_can_be_formatted_by_an_older_bot(db):
    """A bot that does not know "capacity" uses its generic branch; it must not raise there."""
    step(db, 850, 0)
    data = lease(db, NOW)["payload"]
    assert data["target"] and data["impact"].startswith("使用率 85.0%") and data["check"] == "閾値 警告80% · 危険90%"
    assert data["safety"] is None
    message = notification({"id": "0" * 24, "kind": "incident", "payload": data})  # the generic branch
    assert "使用率 85.0%" in message["content"]


def test_lease_routes_capacity_to_the_warning_channel(gateway):
    identifier = gateway.queue()
    item = gateway.lease()
    assert (item["id"], item["kind"], item["destination"]) == (identifier, "capacity", {"guild": "11", "channel": "55"})
    assert "使用率 85.0%" in notification(item)["content"]
    gateway.post("receipt", {"guild": "11", "channel": "55", "id": identifier, "lease": item["lease"],
                             "state": "sent", "message": "77"})
    assert gateway.states() == [("warning", "sent")] and gateway.lease() is None


def test_lease_in_test_only_mode_uses_the_test_channel(gateway, monkeypatch):
    monkeypatch.setenv("ARMS_DISCORD_TEST_ONLY", "1")
    gateway.queue(950)
    item = gateway.lease("99")
    assert (item["kind"], item["destination"]) == ("capacity", {"guild": "11", "channel": "99"})


def test_lease_revokes_a_pending_notice_when_the_toggle_is_off(gateway):
    gateway.queue()
    save(gateway.engine, DISCORD_NOTIFY_CAPACITY=False)
    assert gateway.lease() is None
    assert gateway.states() == [("warning", "obsolete")]
    save(gateway.engine, DISCORD_NOTIFY_CAPACITY=True)
    assert gateway.lease() is None  # A revoked notice is not revived.


def test_lease_never_sends_to_a_destination_that_is_no_longer_permitted(gateway, monkeypatch):
    identifier = gateway.queue()
    item = gateway.lease()
    gateway.post("receipt", {"guild": "11", "channel": "55", "id": identifier, "lease": item["lease"],
                             "state": "retry"})
    monkeypatch.setenv("ARMS_DISCORD_TEST_ONLY", "1")
    with connect(gateway.engine.path) as db, db:
        db.execute("UPDATE notification_outbox SET due=0")
    assert gateway.lease("99") is None
    assert gateway.states() == [("warning", "manual")]

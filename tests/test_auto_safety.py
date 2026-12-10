import json
from datetime import datetime

import httpx
import pytest

from arms import safety
from arms.booking import insert
from arms.operation import sync
from arms.service import scan_lock
from arms.sources import Epg, JST, SourceError
from arms.store import connect
from test_phase2 import CHANNELS, NOW, START, fake_runtime, pair


def slot(start=START, minutes=30):
    return {"start_ms": start, "end_ms": start + minutes * 60_000}


@pytest.mark.parametrize(("policy", "proposed", "previous", "reason"), [
    ({"AUTO_HORIZON_HOURS": 2}, slot(), [], "outside_booking_horizon"),
    ({"AUTO_DAILY_COUNT": 1}, slot(), [slot()], "daily_recording_count"),
    ({"AUTO_DAILY_MINUTES": 59}, slot(), [slot()], "daily_recording_duration"),
    ({"AUTO_DAILY_TS_GB": 11}, slot(), [slot()], "daily_ts_capacity"),
    ({}, slot(), [slot()], None),
    ({}, slot(), [slot(), slot()], "daily_recording_count"),
])
def test_safety_quotas(policy, proposed, previous, reason):
    assert safety.quota(proposed, NOW, previous, safety.DEFAULTS | policy) == reason


def test_jst_rollover_and_uncertain_budget(tmp_path):
    start = int(datetime(2026, 12, 4, 23, 59, tzinfo=JST).timestamp() * 1000)
    path = tmp_path / "arm.sqlite"
    policy = safety.DEFAULTS | {"AUTO_DAILY_COUNT": 1}
    day = slot(start)
    with connect(path) as db:
        insert(db, day, "manual", start - 100_000)
    with connect(path) as db:
        from arms.booking import entries
        assert safety.quota(day, start - 100_000, entries(db), policy) == "daily_recording_count"
        assert safety.quota(slot(start + 60_000), start - 100_000, entries(db), policy) is None
    with scan_lock(tmp_path), pytest.raises(SourceError, match="already running"):
        with scan_lock(tmp_path):
            pytest.fail("parallel Auto or manual scan passed")


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    path = tmp_path / "status.json"
    monkeypatch.setenv("ARMS_WORKER_MONITOR_FILE", str(path))
    base = dict(checked_at=datetime.fromtimestamp(NOW / 1000, JST).isoformat(),
                worker="running", nfs=True, vaapi_device=True, ok=True, errors=[],
                queue={"pending":0, "working":0}, free_bytes=2 * 10**12)
    def write(**patch):
        path.write_text(json.dumps(base | patch))
    return write


@pytest.mark.parametrize(("state", "elapsed", "reason"), [
    ({}, 0, None),
    ({}, 181_000, "worker_monitor_stale"),
    ({"worker":"exited"}, 0, "worker_not_running"),
    ({"nfs":False, "queue":{}}, 0, "worker_nfs_unavailable"),
    ({"errors":["encode_failed"]}, 0, "encode_failed"),
    ({"errors":["pending_not_picked_up"]}, 0, "pending_not_picked_up"),
    ({"queue":{"pending":1,"working":1}}, 0, "worker_queue_limit"),
])
def test_worker_monitor(monitor, state, elapsed, reason):
    monitor(**state)
    assert safety.observe(safety.DEFAULTS, NOW + elapsed)["reason"] == reason


def test_storage_floor_and_nfs_fault(monkeypatch, tmp_path):
    from arms.storage import check
    monkeypatch.setattr("arms.storage.mount_for", lambda *a: (str(tmp_path), "nfs", "nas:/TV"))
    monkeypatch.setattr("arms.storage.child_json", lambda *a: [501 * 10**9, 6 * 10**12])
    assert not check(tmp_path, 500 * 10**9, "/TV", percent=15)["ok"]
    monkeypatch.setattr("arms.storage.child_json", lambda *a: None)
    assert check(tmp_path, 500 * 10**9)["reason"] == "nas_probe_failed"


def test_shared_manual_auto_and_recovery(tmp_path, monkeypatch, monitor):
    monkeypatch.setenv("ARMS_ADMIN_ALLOW_BOOKING", "1")
    monkeypatch.setenv("ARMS_ENABLE_AUTO", "1")
    monkeypatch.setenv("ARMS_AUTO_DAILY_COUNT", "1")
    monkeypatch.delenv("ARMS_ENCODE_PROFILE", raising=False)
    monkeypatch.setattr("arms.operation.utc_ms", lambda: NOW)
    a, pa = pair(100)
    b, pb = pair(101, start=START+3_600_000, episode="4")
    posts = []
    def handler(request):
        if request.method == "POST":
            posts.append(request)
            return httpx.Response(201, json={"reserveId":len(posts)})
        answers = {"/api/config":{"recorded":["recorded"],"encode":[]},
                   "/api/schedules/detail/100":pa, "/api/schedules/detail/101":pb,
                   "/api/reserves":{"reserves":[],"total":0},
                   "/api/recorded":{"records":[],"total":0},
                   "/api/recording":{"records":[],"total":0},
                   "/api/tuners":[{"types":["GR"],"isAvailable":True,"isFree":True}]}
        return httpx.Response(200, json=answers[request.url.path])
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        epg = Epg(client, "http://epg.test")
        auto = fake_runtime(tmp_path, "auto")
        args = [epg, epg, auto, [a,b], {100:pa,101:pb}, CHANNELS, "2.10.0"]
        path = tmp_path / "arm.sqlite"
        with connect(path) as db:
            monitor(worker="exited")
            assert sync(db,*args)["gate"] == "worker_not_running"
            assert not posts
            monitor()
            assert len(sync(db,*args)["submitted"]) == 1
        with connect(path) as db:
            from arms.trial import slot_for
            manual = fake_runtime(tmp_path, "manual")
            manual.selected = [slot_for(b,pb)]
            args[2] = manual
            assert sync(db,*args)["skipped"][101] == "daily_recording_count"
            assert len(posts) == 1


def test_monitor_missing_and_malformed(tmp_path, monkeypatch):
    monkeypatch.delenv("ARMS_WORKER_MONITOR_FILE", raising=False)
    monkeypatch.delenv("ARM_WORKER_MONITOR_FILE", raising=False)
    assert safety.observe(safety.DEFAULTS, NOW)["reason"] == "worker_monitor_missing"
    path = tmp_path / "status.json"
    path.write_text("{")
    monkeypatch.setenv("ARMS_WORKER_MONITOR_FILE", str(path))
    assert safety.observe(safety.DEFAULTS, NOW)["reason"] == "worker_monitor_invalid"


def test_quota_settings_validation_persistence_and_audit(tmp_path):
    from pydantic import ValidationError
    from arms.admin_engine import Command, Engine
    engine = Engine(tmp_path)
    engine.initialize()
    with pytest.raises(ValidationError):
        Command(operation="settings", revision=0, settings={"AUTO_MIN_FREE_PERCENT": 100})
    fields = {"AUTO_DAILY_COUNT": 5, "AUTO_MIN_FREE_PERCENT": 22}
    engine.mutate(Command(operation="settings", revision=0, settings=fields))
    state = Engine(tmp_path).snapshot()
    assert all(state["auto_safety"]["limits"][name] == value for name, value in fields.items())
    assert set(state["audit"][0]["detail"]["fields"]) == set(fields)

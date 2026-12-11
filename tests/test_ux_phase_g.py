"""UX Phase G: the data behind the home dashboard and the preview result. Display only; no booking or reservation code runs."""
import json
from datetime import datetime, timedelta

import pytest

from arms.admin_engine import Engine, upcoming_view
from arms.sources import JST
from arms.store import connect, encode

NOW = int(datetime(2026, 12, 12, 12, 0, tzinfo=JST).timestamp() * 1000)
HOUR = 3_600_000


def row(name, start, length=HOUR // 2, state="reserved", reserve_id=None, episode="3"):
    return {"state": state, "name": name, "channel": "テスト局", "start_ms": NOW + start, "end_ms": NOW + start + length,
            "reserve_id": reserve_id, "identity": {"episode": episode}}


def test_upcoming_lists_running_and_future_reservations_in_order():
    records = [row("後の番組", 5 * HOUR, reserve_id=2), row("録画中の番組", -HOUR // 4, reserve_id=1),
               row("終わった番組", -3 * HOUR, reserve_id=3), row("取消済み", HOUR, state="cancelled", reserve_id=4),
               row("遠い番組", 20 * 24 * HOUR, reserve_id=5)]
    shown = upcoming_view(records, [], NOW)
    assert [item["name"] for item in shown] == ["録画中の番組", "後の番組"]
    assert shown[0]["source"] == "arms" and shown[0]["episode"] == "3"
    assert shown[0]["start_at"].startswith("2026-12-12T11:45") and shown[0]["end_at"].startswith("2026-12-12T12:15")


def test_upcoming_adds_epgstation_reservations_without_duplicating_ledger_rows():
    records = [row("ARMsの予約", 2 * HOUR, reserve_id=10)]
    known = [{"reserve_id": 10, "name": "ARMsの予約", "channel": "テスト局", "start": NOW + 2 * HOUR},
             {"reserve_id": 11, "name": "手動の予約", "channel": "別の局", "start": NOW + HOUR}]
    shown = upcoming_view(records, known, NOW)
    assert [(item["name"], item["source"]) for item in shown] == [("手動の予約", "epgstation"), ("ARMsの予約", "arms")]
    assert shown[0]["end_at"] is None


def test_upcoming_is_capped():
    records = [row(f"番組{n}", HOUR + n * 60_000, reserve_id=n) for n in range(100)]
    assert len(upcoming_view(records, [], NOW)) == 60


@pytest.fixture
def engine(tmp_path):
    engine = Engine(tmp_path)
    engine.initialize()
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO admin_config VALUES (1,0,?)", (encode({"settings": {}, "works": {}, "aliases": {}, "episodes": {}, "programs": {}, "titles": {}}),))
    return engine


def seed(engine, simulation, tuners, broadcasts=()):
    report = {"generated_at": "2026-12-12T00:18:58+09:00", "mode": "dry_run", "epg_version": "2.10.0", "tuners": tuners,
              "simulation": simulation, "warnings": ["Mirakurun tuners: http://private.example:40772 failed"],
              "storage": {"ok": False, "reason": "storage_not_configured", "path": "/private/nas"}, "existing_reservations": 2,
              "reported_reservation_conflicts": 0}
    with connect(engine.path) as db, db:
        run = db.execute("INSERT INTO dry_runs(created,report) VALUES (?,?)", (report["generated_at"], encode(report))).lastrowid
        for item in broadcasts:
            db.execute("INSERT INTO broadcasts VALUES (?,?,?)", (run, item["program_id"], encode(item)))
    return run


def broadcast(pid, simulation):
    return {"program_id": pid, "channel_id": 1, "name": f"番組{pid} #1", "channel": "テスト局", "classification": "anime",
            "decision": "candidate", "start_at": "2026-12-13T01:00:00+09:00", "end_at": "2026-12-13T01:30:00+09:00",
            "identity": {"title": f"番組{pid}", "confidence": "high", "episode": "1", "tid": str(pid)}, "work_id": f"syoboi:{pid}",
            "simulation": simulation}


def test_snapshot_carries_preview_and_server_facts_for_the_dashboard(engine):
    run = seed(engine, {"status": "dry_run", "demand": {"groups": 2}}, [["GR"], ["BS", "CS"]], [
        broadcast(1, {"state": "selected", "reason": None}), broadcast(2, {"state": "unallocated", "reason": "tuner_or_schedule_conflict"})])
    state = engine.snapshot()
    assert state["preview"] == {"run": run, "generated_at": "2026-12-12T00:18:58+09:00", "mode": "dry_run", "status": "dry_run", "demand": {"groups": 2}}
    assert state["server"]["tuners"] == [["GR"], ["BS", "CS"]] and state["server"]["epg_version"] == "2.10.0"
    assert state["upcoming"] == []
    simulated = {item["program_id"]: item["simulation"]["state"] for item in state["broadcasts"]}
    assert simulated == {1: "selected", 2: "unallocated"}


def test_snapshot_does_not_expose_paths_or_raw_warnings(engine):
    seed(engine, {"status": "tuners_unavailable"}, None)
    state = engine.snapshot()
    assert state["preview"]["status"] == "tuners_unavailable" and state["server"]["tuners"] is None
    assert state["server"]["storage"] == {"ok": False, "reason": "storage_not_configured"}
    text = json.dumps({key: state[key] for key in ("server", "preview", "upcoming")}, ensure_ascii=False)
    assert "private" not in text and "40772" not in text


def test_snapshot_without_any_run_still_has_the_dashboard_keys(engine):
    state = engine.snapshot()
    assert state["preview"]["generated_at"] is None and state["preview"]["status"] is None
    assert state["server"]["tuners"] is None and state["upcoming"] == []


def test_dashboard_data_only_reads(engine):
    seed(engine, {"status": "dry_run"}, [["GR"]], [broadcast(1, {"state": "selected", "reason": None})])
    tables = ("dry_runs", "broadcasts", "arm_attempts", "arm_events", "arm_control", "admin_config", "admin_audit")

    def rows():
        with connect(engine.path, readonly=True) as db:
            return {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}
    before = rows()
    engine.snapshot()
    assert rows() == before


def test_bookings_carry_the_times_the_dashboard_sorts_results_by(engine):
    """The ledger lists rows in reservation order; the UI orders the recent results by these times."""
    with connect(engine.path) as db, db:
        for token, name, start in (("a", "先に予約", NOW - 5 * HOUR), ("b", "後に予約", NOW - 9 * HOUR)):
            entry = {"token": token, "state": "completed", "mode": "auto", "name": name, "channel": "テスト局", "program_id": 1,
                     "start_ms": start, "end_ms": start + HOUR // 2, "identity": {"title": name}, "reserve_id": 7,
                     "integrity_verified": True, "recording_state": "success", "encoding_state": "success"}
            db.execute("INSERT INTO arm_attempts(token, mode, payload) VALUES (?,?,?)", (token, "auto", encode(entry)))
    bookings = engine.snapshot()["bookings"]
    assert [row["name"] for row in bookings] == ["先に予約", "後に予約"]
    assert [(row["start_ms"], row["end_ms"]) for row in bookings] == [(NOW - 5 * HOUR, NOW - 5 * HOUR + HOUR // 2), (NOW - 9 * HOUR, NOW - 9 * HOUR + HOUR // 2)]
    assert all(row["recording_state"] == "success" and row["integrity_verified"] is True for row in bookings)

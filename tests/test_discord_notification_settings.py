import json
from datetime import datetime, timedelta

from arms.discord_api import ended_history
from arms.notices import discard_disabled_notices, enqueue, materialize_status, report_due
from arms.sources import JST
from arms.store import connect

FIXTURE_NOW = int(datetime(2026, 12, 4, 20, 5, tzinfo=JST).timestamp())


def result(token, recording, encoding):
    return {"token": token, "name": "架空作品", "recording_state": recording, "encoding_state": encoding,
            "start_ms": FIXTURE_NOW * 1000}


def test_success_notifications_opt_in_and_failures_queue_at_first_observation(tmp_path):
    healthy = {"fresh": True, "storage": {"status": "ok"}, "safety": {"reason": None, "monitor": {}}}
    rows = [result("good", "success", "success"), result("bad", "failed", "cancelled")]
    with connect(tmp_path / "db") as db, db:
        materialize_status(db, {"tuners": [["GR"]]}, healthy, rows, FIXTURE_NOW, {})
        def notices():
            return sorted(json.loads(raw)["value"] for (raw,) in db.execute(
                "SELECT payload FROM notification_outbox WHERE kind='result'"))
        assert notices() == ["cancelled", "failed"]
        materialize_status(db, {"tuners": [["GR"]]}, healthy, rows, FIXTURE_NOW + 20, {"DISCORD_NOTIFY_SUCCESS": True})
        assert notices() == ["cancelled", "failed"]  # Do not send previous successes retroactively.
        new = [result("new", "success", "success")]
        materialize_status(db, {"tuners": [["GR"]]}, healthy, new, FIXTURE_NOW + 40, {"DISCORD_NOTIFY_SUCCESS": True})
        assert notices() == ["cancelled", "failed", "success", "success"]


def test_policy_change_revokes_pending_but_keeps_reconciliation_and_external_ownership(tmp_path):
    with connect(tmp_path / "db") as db, db:
        enqueue(db, "success", "result", {"value": "success"}, FIXTURE_NOW)
        enqueue(db, "failure", "result", {"value": "failed"}, FIXTURE_NOW)
        recovering = enqueue(db, "recovering", "incident", {"target": "epg", "value": "ok"}, FIXTURE_NOW)
        db.execute("UPDATE notification_outbox SET state='check' WHERE id=?", (recovering,))
        enqueue(db, "owned", "incident", {"target": "worker", "value": "worker_not_running"}, FIXTURE_NOW)
        enqueue(db, "capacity", "storage", {"value": "danger"}, FIXTURE_NOW)
        enqueue(db, "recovery", "storage", {"value": "ok"}, FIXTURE_NOW)
        discard_disabled_notices(db, {"DISCORD_EXTERNAL_ALERTS": "worker", "DISCORD_NOTIFY_RECOVERY": False})
        rows = {json.loads(raw)["value"]: state for raw, state in db.execute(
            "SELECT payload,state FROM notification_outbox WHERE id!=?", (recovering,))}
        assert rows == {"success": "obsolete", "failed": "pending", "worker_not_running": "obsolete",
                        "danger": "pending", "ok": "obsolete"}
        assert db.execute("SELECT state FROM notification_outbox WHERE id=?", (recovering,)).fetchone() == ("check",)


def test_daily_report_catches_recordings_which_finished_after_previous_cutoff(tmp_path):
    day = datetime(2026, 12, 4, 20, tzinfo=JST)
    assert report_due({"DISCORD_DAILY_ENABLED": False}, FIXTURE_NOW) is None
    assert report_due({"DISCORD_DAILY_ENABLED": True, "DISCORD_DAILY_TIME": "21:00"}, FIXTURE_NOW) is None
    assert report_due({"DISCORD_DAILY_ENABLED": True}, FIXTURE_NOW).date() == day.date()
    def milliseconds(instant):
        return int(instant.timestamp() * 1000)
    with connect(tmp_path / "db") as db, db:
        for idx, hours in enumerate((-25, -20, -.3, .1), 1):
            end = day + timedelta(hours=hours)
            row = {"id": idx, "name": f"架空作品 {idx}", "status": "recorded",
                   "startAt": milliseconds(end - timedelta(minutes=30)), "endAt": milliseconds(end)}
            db.execute("INSERT INTO recording_history VALUES (?,?,?)", (idx, 1, json.dumps(row)))
        a, b = milliseconds(day - timedelta(days=1)), milliseconds(day)
        past = ended_history(db, a, b, [], by_end=True)
        assert [row["name"] for row in past] == ["架空作品 2", "架空作品 3"]
        tomorrow = ended_history(db, b, milliseconds(day + timedelta(days=1)), [], by_end=True)
        assert [row["name"] for row in tomorrow] == ["架空作品 4"]

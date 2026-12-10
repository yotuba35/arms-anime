from datetime import datetime

from arms.replica import refresh
from arms.sources import JST
from arms.store import connect, publish
from arms.webdata import report_context


def test_atomic_replica_and_failed_refresh_keep_last_good(tmp_path, monkeypatch):
    source, replica = tmp_path / "source", tmp_path / "replica"
    source.mkdir()
    replica.mkdir()
    db_path = source / "arm.sqlite"
    report = {"phase": "2", "mode": "trial", "generated_at": datetime.now(JST).isoformat()}
    with connect(db_path) as db:
        publish(db, report, [], [], [])
    monkeypatch.setattr("arms.webdata.connections", lambda *args: {})
    assert refresh(source, replica)
    current = replica / "current"
    old = current.resolve()
    assert report_context(current, "dashboard")["data_stale"] is False
    assert refresh(source, replica)
    good = current.resolve()
    assert old != good
    assert (old / "arm.sqlite").stat().st_ino == (good / "arm.sqlite").stat().st_ino
    assert report_context(current, "dashboard")["run_id"] == 1
    with connect(db_path) as db:
        publish(db, report, [], [], [])
    broken = source / "phase2-trial-progress.json"
    broken.write_text("{bad json")
    assert not refresh(source, replica)
    assert current.resolve() == good
    failure = report_context(current, "dashboard")
    assert failure["data_stale"] and failure["run_id"] == 1
    broken.write_text('{"episodes":[]}')
    assert refresh(source, replica)
    current_data = report_context(current, "dashboard")
    assert current_data["run_id"] == 2 and not current_data["data_stale"]
    assert (good / "arm.sqlite").is_file()


def test_replica_updates_after_policy_only_merge(tmp_path):
    from arms.admin_engine import Command, Engine
    engine = Engine(tmp_path / "source")
    engine.initialize()
    replica = tmp_path / "replica"
    replica.mkdir()
    with connect(engine.path) as db, db:
        db.executemany("INSERT INTO catalog_works(id,title) VALUES (?,?)", [("epg:a", "A"), ("syoboi:1", "A")])
    assert refresh(engine.root, replica)
    before = (replica / "current" / "arm.sqlite").stat().st_ino
    engine.mutate(Command(operation="merge", revision=0, work="epg:a", target="syoboi:1"))
    assert refresh(engine.root, replica)
    assert (replica / "current" / "arm.sqlite").stat().st_ino != before
    with connect(replica / "current" / "arm.sqlite", readonly=True) as db:
        from arms.policy import load
        assert load(db)[1]["aliases"] == {"epg:a": "syoboi:1"}

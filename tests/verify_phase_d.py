"""Offline acceptance check on data-d only. No scanner, scheduler or HTTP client."""
import hashlib
import json
from pathlib import Path

from arms.admin_engine import Command, Engine
from arms.discord_api import booked
from arms.notices import morning_items, season_rows
from arms.policy import load
from arms.preferences import load_catalog
from arms.sources import JST
from arms.store import connect
from arms.webdata import report_context
from datetime import datetime


def digest(db):
    return {table: hashlib.sha256(repr(db.execute("SELECT * FROM " + table + " ORDER BY 1").fetchall()).encode()).hexdigest()
            for table in ("arm_attempts", "arm_events", "arm_control", "recording_history", "file_inventory")}


def verify():
    root = Path("/data-d")
    engine = Engine(root)
    engine.initialize()
    with connect(engine.path, readonly=True) as db:
        before = digest(db)
    state = engine.snapshot()
    candidates = state["duplicate_candidates"]
    assert candidates, "No real duplicate candidates"
    pair = next((row for row in candidates if "ゾンビ" in row["source"]["title"] and row["recommended"]), candidates[0])
    source, target = pair["source"]["id"], pair["target"]["id"]
    original_library = report_context(root, "library")
    original_aliases = dict(state["aliases"])
    visible_ids = {row["id"] for row in original_library["works"]}
    visible_pair = next((row for row in candidates if row["source"]["id"] in visible_ids and row["target"]["id"] in visible_ids), None)
    print(json.dumps({"zombie_candidate": pair, "visible_pair": visible_pair}, ensure_ascii=False))
    if visible_pair:
        pair = visible_pair
        source, target = pair["source"]["id"], pair["target"]["id"]
    print(json.dumps({"candidate_count": len(candidates), "selected": pair, "library_before": len(original_library["works"])}, ensure_ascii=False))
    revision = engine.mutate(Command(operation="merge", revision=state["revision"], work=source, target=target))
    state = engine.snapshot()
    assert source not in state["catalog"]["works"]
    assert all(row["work"] != source for row in state["library_history"] + state["library_episodes"])
    assert all(row["work_id"] != source for row in state["broadcasts"] + state["bookings"])
    merged_library = report_context(root, "library")
    for view in ("dashboard", "recordings", "review", "system", "trial"):
        assert report_context(root, view) is not None
    if visible_pair:
        assert len(merged_library["works"]) == len(original_library["works"]) - 1
    with connect(engine.path, readonly=True) as db:
        _, policy = load(db)
        catalog = load_catalog(db)
        season = season_rows(db, int(datetime.now(JST).timestamp()), catalog, policy, current=False)
        assert all(row["work"] != source for row in season)
        ledger = booked(db)
        assert all(row.get("work_id") != source for row in ledger)
        morning = morning_items(ledger, 0, 10**15)
        assert digest(db) == before
    print(json.dumps({"library_merged": len(merged_library["works"]), "season_rows": len(season), "morning_items": len(morning), "merged_views_consistent": True}, ensure_ascii=False))
    engine.mutate(Command(operation="unmerge", revision=revision, work=source))
    restored = engine.snapshot()
    assert restored["aliases"] == original_aliases
    assert len(report_context(root, "library")["works"]) == len(original_library["works"])
    assert any(row["source"]["id"] == source and row["target"]["id"] == target for row in restored["duplicate_candidates"])
    with connect(engine.path, readonly=True) as db:
        assert digest(db) == before
    print(json.dumps({"unmerge_restored": True, "recording_table_digests_unchanged": before}, ensure_ascii=False))


if __name__ == "__main__":
    verify()

"""Offline timing and acceptance check on data-e (a copy of the production DB). No scanner, scheduler or HTTP client."""
import hashlib
import json
import sys
import time
from pathlib import Path

from arms import merge
from arms.admin_engine import Command, Engine
from arms.store import connect


def digest(db):
    return {table: hashlib.sha256(repr(db.execute("SELECT * FROM " + table + " ORDER BY 1").fetchall()).encode()).hexdigest()
            for table in ("arm_attempts", "arm_events", "arm_control", "recording_history", "file_inventory")}


def timed(label, function, *args, **kwargs):
    start = time.perf_counter()
    result = function(*args, **kwargs)
    print(f"{label}: {time.perf_counter() - start:.3f}s")
    return result


def verify(root):
    engine = Engine(root)
    engine.initialize()
    with connect(engine.path, readonly=True) as db:
        before = digest(db)
    merge.similar_pairs.cache_clear()
    state = timed("state (cold candidate cache)", engine.snapshot)
    timed("state (warm candidate cache)", engine.snapshot)
    print("works", len(state["catalog"]["works"]), "candidates", len(state["duplicate_candidates"]), "state bytes", len(json.dumps(state)))
    print("frame works", state["frame_works"])
    pair = next(row for row in state["duplicate_candidates"] if row["recommended"])
    work, target = pair["source"]["id"], pair["target"]["id"]
    revision = timed("merge API", engine.mutate, Command(operation="merge", revision=state["revision"], run=state["run"], work=work, target=target))
    after = timed("state after merge", engine.snapshot)
    assert len(after["duplicate_candidates"]) < len(state["duplicate_candidates"]) and work not in after["catalog"]["works"]
    timed("unmerge API", engine.mutate, Command(operation="unmerge", revision=revision, run=after["run"], work=work))
    restored = engine.snapshot()
    assert len(restored["duplicate_candidates"]) == len(state["duplicate_candidates"])
    with connect(engine.path, readonly=True) as db:
        assert digest(db) == before
    print("ledger digests unchanged; no booking, recording, or network access")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))

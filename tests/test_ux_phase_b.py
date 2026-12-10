"""UX Phase B: display-only read models. Nothing here touches booking or recording code."""
import re
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from arms.demo import seed
from arms.sources import JST
from arms.webdata import (alternative_pairs, connections, library, pair_state, recording_lists, related_slot,
                          report_context, slot_tabs)

WEB = Path(__file__).resolve().parents[1] / "arms" / "web"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=JST)


def broadcast(pid, episode, decision, delta, channel="局A", **extra):
    start = NOW + delta
    return {"program_id": pid, "work_id": "syoboi:1", "name": f"作品 #{episode}", "channel": channel,
            "start_at": start.isoformat(), "end_at": (start + timedelta(minutes=30)).isoformat(),
            "classification": "anime", "decision": decision,
            "identity": {"title": "作品", "tid": "1", "season": "1", "episode": episode, "episodes": [episode],
                         "variant": "standard", "year": "2026"}} | extra


def attempt(row, state, **extra):
    start = datetime.fromisoformat(row["start_at"])
    return row | {"token": f"t{row['program_id']}", "state": state, "start_ms": int(start.timestamp() * 1000),
                  "end_ms": int((start + timedelta(minutes=30)).timestamp() * 1000)} | extra


def episodes(rows, attempts=(), recordings=(), tabs=None):
    return {e["number"]: e for e in library(rows, list(attempts), list(recordings), 2026, NOW, tabs or {})[0]["seasons"][0]["episodes"]}


def test_missing_episodes_are_split_into_four_kinds_with_next_slots():
    upcoming = broadcast(1, "1", "candidate", timedelta(days=2))
    missed = broadcast(2, "2", "started_or_past", timedelta(hours=-3))
    later = broadcast(3, "2", "candidate", timedelta(days=5), "局B")
    rerun_attempt = attempt(broadcast(4, "3", "started_or_past", timedelta(days=-2)), "waiting_rerun")
    rerun_next = broadcast(5, "3", "candidate", timedelta(days=9))
    failed = attempt(broadcast(6, "4", "started_or_past", timedelta(days=-1)), "failed")
    held = broadcast(7, "4", "reserved", timedelta(days=2), reserve_id=9)
    held_attempt = attempt(held, "reserved", reserve_id=9)
    in_progress = attempt(broadcast(8, "5", "reserved", timedelta(minutes=-10)), "recording")
    rows, attempts = [upcoming, missed, later, rerun_next, held], [rerun_attempt, failed, held_attempt, in_progress]
    tabs = slot_tabs(*recording_lists(attempts, rows, [], "", NOW, {}))
    result = episodes(rows, attempts, tabs=tabs)
    assert result["1"]["kind"] == "before_air" and result["1"]["next_slot"]["program_id"] == 1
    # A plain, unreserved candidate has its own row in 録画管理 (the 録画候補 tab), so the library can link to it.
    assert result["1"]["next_slot"]["tab"] == "candidates"
    assert result["2"]["kind"] == "missed"
    assert result["2"]["next_slot"]["program_id"] == 3 and result["2"]["next_slot"]["tab"] == "candidates"
    assert result["3"]["kind"] == "rerun_wait" and result["3"]["next_slot"]["program_id"] == 5
    assert result["4"]["kind"] == "alt_reserved" and result["4"]["next_slot"]["tab"] == "scheduled"
    assert "kind" not in result["5"]  # an ongoing recording is not "not recorded"


def test_candidates_are_listed_for_recording_management():
    candidate = broadcast(1, "1", "candidate", timedelta(days=2))
    held = broadcast(2, "2", "reserved", timedelta(days=2), reserve_id=5)
    fallback = broadcast(3, "2", "reserved", timedelta(days=3), reserve_id=5, fallback=True)
    scheduled, history, alternatives, candidates = recording_lists([], [candidate, held, fallback], [], "", NOW, {})
    assert [r["program_id"] for r in candidates] == [1]
    assert [r["program_id"] for r in scheduled] == [2] and [r["program_id"] for r in alternatives] == [3]
    assert slot_tabs(scheduled, history, alternatives, candidates) == {1: "candidates", 2: "scheduled", 3: "alternatives"}


def test_finished_episodes_carry_verification_proof():
    verified = attempt(broadcast(1, "1", "recorded", timedelta(days=-3)), "completed", integrity_verified=True)
    epg_only = attempt(broadcast(2, "2", "recorded", timedelta(days=-2)), "completed")
    archive = {"id": 9, "name": "作品 #3", "present": True, "status": "collected", "archive_metadata_valid": True,
               "identity": broadcast(3, "3", "x", timedelta(0))["identity"]}
    found = episodes([], [verified, epg_only], [archive])
    assert found["1"]["proof"]["integrity_verified"] is True
    assert found["2"]["proof"]["integrity_verified"] is None and found["2"]["proof"]["source"] is None
    assert found["3"]["proof"]["source"] == "archive"
    work = library([], [verified, epg_only], [archive], 2026, NOW, {})[0]
    assert work["collected"] == 3 and work["collected_unverified"] == 2
    # Several rows behind one episode: the strongest evidence wins.
    both = episodes([], [epg_only, attempt(broadcast(2, "2", "recorded", timedelta(days=-2)), "completed", ts_integrity_verified=True)])
    assert both["2"]["proof"]["ts_integrity_verified"] is True
    assert "proof" not in episodes([broadcast(5, "5", "candidate", timedelta(days=1))])["5"]


def test_recorded_episodes_have_no_missing_kind_and_counts_stay_the_same():
    rows = [broadcast(1, "1", "recorded", timedelta(days=-7)), broadcast(2, "2", "candidate", timedelta(days=2))]
    before = library(rows, [], [], 2026)[0]
    after = library(rows, [], [], 2026, NOW, {})[0]
    assert "kind" not in after["seasons"][0]["episodes"][0]
    assert after["missing_kinds"] == {"before_air": 1, "missed": 0, "rerun_wait": 0, "alt_reserved": 0}
    assert before["missing_kinds"] == {"before_air": 0, "missed": 0, "rerun_wait": 0, "alt_reserved": 0}
    for field in ("observed", "collected", "scheduled", "missing"):
        assert before[field] == after[field]


def test_pair_state_priority():
    assert pair_state(True, True) == "not_needed"
    assert pair_state(False, True) == "secured"
    assert pair_state(False, False) == "waiting"


def test_alternative_pairs_show_primary_and_state():
    primary = broadcast(10, "1", "reserved", timedelta(hours=4), reserve_id=11)
    waiting = broadcast(11, "1", "alternative", timedelta(days=2), "局B", primary_id=10)
    done = broadcast(20, "2", "recorded", timedelta(days=-1))
    unneeded = broadcast(21, "2", "alternative", timedelta(days=1), primary_id=20)
    held_primary = broadcast(30, "3", "reserved", timedelta(days=1), reserve_id=31)
    held = broadcast(31, "3", "alternative", timedelta(days=3), primary_id=30)
    attempts = [attempt(primary, "reserved", reserve_id=11), attempt(done, "completed", recorded_id=5),
                attempt(held_primary, "reserved", reserve_id=31), attempt(held, "reserved", reserve_id=32)]
    rows = [primary, waiting, done, unneeded, held_primary, held]
    tabs = slot_tabs(attempts, [], [waiting, unneeded, held])
    pairs = {r["program_id"]: r["pair"] for r in alternative_pairs([waiting, unneeded, held], rows, attempts, tabs)}
    assert pairs[11]["state"] == "waiting" and pairs[11]["primary"]["status"] == "reserved"
    assert pairs[11]["primary"]["reserve_id"] == 11 and pairs[11]["alternative_reserved"] is False
    assert pairs[21]["state"] == "not_needed" and pairs[21]["primary"]["status"] == "completed"
    assert pairs[31]["state"] == "secured" and pairs[31]["alternative_reserved"] is True


def test_alternative_without_findable_primary_is_not_guessed():
    orphan = broadcast(40, "1", "alternative", timedelta(days=2), primary_id=999)
    assert alternative_pairs([orphan], [orphan], [], {})[0]["pair"] is None


def test_related_slot_resolves_reservation_recording_and_unknown():
    primary = broadcast(10, "1", "reserved", timedelta(hours=4), reserve_id=11)
    selected = {10: primary}
    attempts = [attempt(primary, "reserved", reserve_id=11)]
    by_primary = related_slot(broadcast(11, "1", "alternative", timedelta(days=2), primary_id=10), selected, attempts, [], {10: "scheduled"}, {})
    assert (by_primary["program_id"], by_primary["reserve_id"], by_primary["tab"]) == (10, 11, "scheduled")
    fallback = related_slot(broadcast(12, "1", "reserved", timedelta(days=3), fallback=True, reserve_id=11), selected, attempts, [], {}, {})
    assert fallback["program_id"] == 10
    record = {"id": 5, "name": "作品 #0", "programId": 2, "channelId": 1, "startAt": int(NOW.timestamp() * 1000)}
    recorded = related_slot(broadcast(13, "0", "recorded", timedelta(days=-1), recorded_id=5), selected, attempts, [record], {}, {1: "局A"})
    assert recorded["recorded_id"] == 5 and recorded["channel"] == "局A"
    assert related_slot(broadcast(14, "9", "recorded", timedelta(days=-1)), selected, attempts, [], {}, {}) is None


def test_connection_failures_carry_a_cause(monkeypatch):
    def refuse(url, **kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("arms.webdata.httpx.get", refuse)
    down = connections.__wrapped__("http://epg.test", "http://mir.test", 1)
    assert down["mirakurun"] == {"ok": False, "reason": "unreachable"}
    assert down["epg"]["ok"] is False and down["epg"]["reason"] == "unreachable"

    def slow(url, **kwargs):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr("arms.webdata.httpx.get", slow)
    assert connections.__wrapped__("http://epg.test", "http://mir.test", 2)["mirakurun"]["reason"] == "timeout"

    def fine(url, **kwargs):
        return httpx.Response(200, json=[{"name": "T1", "types": ["GR"]}] if url.endswith("tuners") else {"version": "2"},
                              request=httpx.Request("GET", url))

    monkeypatch.setattr("arms.webdata.httpx.get", fine)
    up = connections.__wrapped__("http://epg.test", "http://mir.test", 3)
    assert up["mirakurun"] == {"ok": True, "reason": None} and up["epg"]["version"] == "2"
    assert up["tuners"][0]["name"] == "T1"


def test_demo_data_exercises_every_new_view(tmp_path, monkeypatch):
    monkeypatch.setenv("ARMS_DATA", str(tmp_path))
    monkeypatch.setattr("arms.webdata.connections", lambda *args: {})
    seed(tmp_path)
    works = {w["title"]: w for w in report_context(tmp_path, "library")["works"]}
    kinds = {e["kind"] for w in works.values() for s in w["seasons"] for e in s["episodes"] if "kind" in e}
    assert kinds == {"before_air", "missed", "rerun_wait", "alt_reserved"}
    # Every airing the library names as next/alternative is a row in 録画管理, and the link names the right tab.
    recordings = report_context(tmp_path, "recordings")
    listed = {tab: {r["program_id"] for r in recordings[tab]} for tab in ("scheduled", "history", "alternatives", "candidates")}
    slots = [e[name] for w in works.values() for s in w["seasons"] for e in s["episodes"] for name in ("next_slot", "alt_slot") if e.get(name)]
    assert slots and all(slot["tab"] in listed and slot["program_id"] in listed[slot["tab"]] for slot in slots)
    assert any(slot["tab"] == "candidates" for slot in slots)
    proofs = [e["proof"] for w in works.values() for s in w["seasons"] for e in s["episodes"] if "proof" in e]
    assert any(p["integrity_verified"] is True for p in proofs) and any(p["integrity_verified"] is None for p in proofs)

    pairs = {r["name"]: r["pair"] for r in report_context(tmp_path, "recordings")["alternatives"]}
    assert {p["state"] for p in pairs.values()} == {"waiting", "secured", "not_needed"}

    review = report_context(tmp_path, "review")
    targets = [r for r in review["duplicates"] if r["related_slot"]]
    assert targets and all(r["related_slot"]["start_at"] and r["related_slot"]["channel"] for r in targets)
    assert [r for r in review["duplicates"] if not r["related_slot"] and not r["related_file"]]
    primary_link = next(r["related_slot"] for r in targets if r["decision"] == "alternative" and r["primary_id"] == 1002)
    assert primary_link["tab"] == "scheduled" and primary_link["reserve_id"] == 701


def test_web_assets_load_the_shared_vocabulary():
    assert (WEB / "vocab.js").is_file()
    assert "/ui/assets/vocab.js" in (WEB / "index.html").read_text()
    assert "/ui/assets/vocab.js" in (WEB / "manage.html").read_text()
    # Internal evidence codes go through the dictionary, never straight into the page.
    manage = (WEB / "manage.js").read_text()
    assert ".evidence.join(" not in manage and "evidence?.join(" not in manage
    assert not re.search(r"\} B\b", manage)
    assert "録画する" not in manage
    app = (WEB / "app.js").read_text()
    assert "reasons[" not in app


def test_every_ledger_reason_has_a_japanese_label():
    """Ledger reasons are shown in the UI; a new code in the engine must get a label, not leak through raw."""
    vocab = (WEB / "vocab.js").read_text()
    root = WEB.parent
    codes = set()
    for path in sorted(root.glob("*.py")):
        source = path.read_text()
        codes |= set(re.findall(r'(?:save|update_entry)\([^\n]*?"[a-z_]+", "([a-z_]+)"', source))
        codes |= set(re.findall(r'legacy, reason = "[a-z]+", "([a-z_]+)"', source))
        codes |= set(re.findall(r'"recording_error_counters" if dropped else "([a-z_]+)"', source))
    codes |= {"playable_media_verified", "epgstation_recording", "reservation_status_observed", "encode_activity_observed",
              "qnap_encode_cancelled", "encoded_file_unverified", "recorded_result_missing_or_unobservable"}  # seen in real ledgers
    assert {"received_reserve_id", "ts_linked_waiting_for_encoding", "confirmed_recording_failure"} <= codes
    missing = sorted(code for code in codes if not re.search(rf"\b{code}\s*:", vocab))
    assert not missing, missing

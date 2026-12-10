import json
from types import SimpleNamespace

from arms.watch import episodes_view, final_report, verify_rebroadcast
from test_phase2 import END, NOW, make_slot, reserve_from


def scenario():
    primary = make_slot(100, 1)
    alt = make_slot(101, 2, END + 86400000)
    approval = {"run_id": 7, "plan": {"episodes": [{"primary": primary, "alternatives": [alt]}]}}
    completed = primary | {"token": "test", "directory": "ARM/test", "state": "completed", "reserve_id": 3,
                           "epg_drop_counts": {"dropCnt": 0},
                           "ts_bytes": 1000, "mp4_bytes": 500, "qnap_worker": {"elapsed_seconds": 15.0},
                           "media_details": {"ts": {"seconds": 1800}}}
    return approval, alt, completed


def test_rebroadcast_is_verified_against_live_epg_after_completed(tmp_path):
    approval, slot, completed = scenario()
    view = episodes_view(approval, [completed], [], END + 1)
    assert view[0]["alternatives"][0]["suppressed_after_completion"]
    epg = SimpleNamespace(read=lambda *a, **kw: {
        "channelId": slot["channel_id"], "startAt": slot["start_ms"], "name": slot["name"]
    })
    verify_rebroadcast(tmp_path, approval, epg, view, END + 1)
    assert view[0]["alternatives"][0]["epg_verified"]
    (tmp_path / "phase2-trial-observations.jsonl").write_text(json.dumps({"episodes": view}) + "\n")
    report = final_report(tmp_path, approval, [completed], [], slot["end_ms"])
    assert "収録完了後の代替抑止は確認済み" in report
    assert "1800 | 0 | 1000 / 500 | 15.0 | 確認済み" in report


def test_reserved_pair_detects_duplicate_and_does_not_claim_completion():
    approval, slot, completed = scenario()
    entry = completed | {"state": "reserved"}
    reservations = [reserve_from(entry, 3), reserve_from(slot | {"directory": "outside"}, 4)]
    result = episodes_view(approval, [entry], reservations, NOW)[0]
    assert result["duplicate_reservations"]
    assert not result["alternatives"][0]["suppressed_after_completion"]


def test_unbooked_report_writes_unconfirmed_fields(tmp_path):
    approval, _, _ = scenario()
    report = final_report(tmp_path, approval, [], [], END)
    assert "未予約" in report and "未確認" in report
    assert "試験運用 結果" in report
    assert "プレビュー実行ID 7" in report
    assert "Dry Run" not in report

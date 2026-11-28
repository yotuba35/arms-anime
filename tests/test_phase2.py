from dataclasses import asdict
from types import SimpleNamespace

import httpx
import pytest

from arms.booking import BookingAPI, blocked, entries, submit
from arms.identity import Identity
from arms.operation import approve, cancel_future, preflight, site, stop, sync
from arms.results import reconcile
from arms.sources import Epg, SourceError
from arms.storage import GIB, check, estimate, has_capacity, mount_for
from arms.store import connect, publish
from arms.trial import fingerprint, shortlist, slot_for

PROFILE = "Example HD"

@pytest.fixture(autouse=True)
def encoding_settings(monkeypatch):
    monkeypatch.setenv("ARMS_ENCODE_PROFILE", PROFILE)
    monkeypatch.setenv("ARMS_QNAP_ENABLED", "1")


NOW = 1_800_000_000_000
START = NOW + 14 * 3600 * 1000
END = START + 1800000
CAPACITY = {"ok": True, "free_bytes": 100 * GIB, "minimum_free_bytes": 2 * GIB}
CHANNELS = {1: {"channelType": "GR"}, 2: {"channelType": "BS"}, 3: {"channelType": "CS"}}


def pair(pid=100, channel=1, start=START, episode="3", decided="candidate"):
    title = f"宇宙旅 第{episode}話「星」"
    identity = Identity("宇宙旅", "宇宙旅", "", episode, "星", "standard", "2026", False,
                        tid="10", confidence="high", episodes=(episode,))
    program = {"id": pid, "channelId": channel, "startAt": start, "endAt": start + END - START,
               "name": title, "isFree": True}
    result = {"program_id": pid, "episode_group": pid, "channel": str(channel), "channel_type": CHANNELS[channel]["channelType"],
              "start_at": "start", "end_at": "end", "name": title, "identity": asdict(identity),
              "evidence": ["calendar_station_time_title"], "access": {"type": "free", "eligibility": "eligible"},
              "classification": "anime", "decision": decided}
    return result, program


def make_slot(*args, **kwargs):
    return slot_for(*pair(*args, **kwargs))


def reserve_from(entry, reserve_id=2, **kwargs):
    return {"id": reserve_id, "programId": entry["program_id"], "channelId": entry["channel_id"],
            "startAt": entry["start_ms"], "endAt": entry["end_ms"], "name": entry["name"],
            "directory": entry["directory"], **kwargs}


def fake_runtime(tmp_path, mode, storage=CAPACITY):
    return SimpleNamespace(root=tmp_path, mode=mode, storage=lambda: storage,
                           stopped=(tmp_path / "STOP_BOOKING").exists())


def fake_http(handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return client, Epg(client, "http://epg.test")


def test_reservation_api_payload_and_durable_intent(tmp_path):
    def handle(request):
        assert request.method == "POST" and request.url.path == "/api/reserves"
        import json
        payload = json.loads(request.content)
        assert entries(db)[0]["state"] == "submitting"
        assert payload["programId"] == 100 and not payload["allowEndLack"]
        assert payload["saveOption"]["directory"] == entries(db)[0]["directory"]
        assert payload["encodeOption"]["mode1"] == PROFILE
        assert payload["encodeOption"]["isDeleteOriginalAfterEncode"] is False
        return httpx.Response(201, json={"reserveId": 444})

    client, epg = fake_http(handle)
    with client, connect(tmp_path / "arm.sqlite") as db:
        entry = submit(db, BookingAPI(epg), make_slot(), "trial", NOW)
    assert (entry["state"], entry["reserve_id"]) == ("reserved", 444)


@pytest.mark.parametrize("committed", [False, True])
def test_post_timeout_reconciliation_never_resends_and_checks_ownership(tmp_path, committed):
    posted = []

    def handle(request):
        posted.append(request)
        raise httpx.ReadTimeout("timeout", request=request)

    client, epg = fake_http(handle)
    path = tmp_path / "arm.sqlite"
    with client, connect(path) as db:
        entry = submit(db, BookingAPI(epg), make_slot(), "trial", NOW)
    with connect(path) as db:
        found = reserve_from(entry) if committed else reserve_from(entry) | {"directory": "manual"}
        recovered = reconcile(db, [found], [], [], tmp_path, CAPACITY, NOW + 30)[0]
        assert recovered["state"] == ("reserved" if committed else "uncertain")
        assert blocked(make_slot(103, 2), entries(db))
        assert len(posted) == 1


def test_crash_window_and_reschedule_recovery(tmp_path):
    from arms.booking import insert

    path = tmp_path / "arm.sqlite"
    with connect(path) as db:
        entry = insert(db, make_slot(), "trial", NOW)
    moved = reserve_from(entry) | {"startAt": START + 300000, "endAt": END + 300000}
    with connect(path) as db:
        updated = reconcile(db, [moved], [], [], tmp_path, CAPACITY, NOW + 60000)[0]
        assert updated["start_ms"] == moved["startAt"] and updated["state"] == "reserved"
        assert "broadcast_time_changed" in {row[0] for row in db.execute("SELECT reason FROM arm_events")}
        assert blocked(make_slot(120, 2), entries(db))


def test_trial_limit_persists_across_restarts_even_with_inconclusive_results(tmp_path):
    def handle(request):
        raise httpx.ReadTimeout("timeout", request=request)

    client, epg = fake_http(handle)
    with client:
        for index in range(6):
            with connect(tmp_path / "arm.sqlite") as db:
                entry = submit(db, BookingAPI(epg), make_slot(100 + index, episode=str(index)), "trial", NOW)
                assert (entry is None) == (index == 5)
                assert len(entries(db)) == min(index + 1, 5)


def test_exact_approval_and_default_and_auto_gates(tmp_path, monkeypatch):
    def never(request):
        pytest.fail("mode gate issued a request")

    client, epg = fake_http(never)
    monkeypatch.delenv("ARM_ENABLE_AUTO", raising=False)
    with client, connect(tmp_path / "arm.sqlite") as db:
        manifest = {"episodes": [{"primary": make_slot(), "alternatives": []}], "site": site(epg),
                    "profile": PROFILE, "recording_root": "recorded"}
        run = publish(db, {"generated_at": "test", "mode": "dry_run", "trial_plan": manifest}, [], [], [])
        args = ([], {}, {}, "2.10.0")
        for mode, reason in (("dry-run", "dry_run"), ("trial", "trial_approval_missing_or_wrong_site"), ("auto", "auto_disabled")):
            result = sync(db, epg, epg, fake_runtime(tmp_path, mode), *args)
            assert result["gate"] == reason
        with pytest.raises(SourceError):
            approve(db, run, "bad")
        assert approve(db, run, fingerprint(manifest))["run_id"] == run
        with monkeypatch.context() as changed:
            changed.setenv("ARMS_ENCODE_PROFILE", "Different profile")
            result = sync(db, epg, epg, fake_runtime(tmp_path, "trial"), *args)
            assert result["gate"] == "trial_recording_configuration_changed"
        stop(tmp_path)
        result = sync(db, epg, epg, fake_runtime(tmp_path, "trial"), *args)
        assert result["gate"] == "emergency_stop" and entries(db) == []


def test_preflight_blocks_external_duplicate_and_low_space(tmp_path):
    row, program = pair()
    external = {"id": 5, "programId": 100, "channelId": 1, "startAt": START, "endAt": END, "name": row["name"]}
    reservations = [external]

    def handle(request):
        path = request.url.path
        answers = {"/api/schedules/detail/100": program, "/api/reserves": {"reserves": reservations, "total": len(reservations)},
                   "/api/recorded": {"records": [], "total": 0}, "/api/recording": {"records": [], "total": 0},
                   "/api/tuners": [{"types": ["GR"], "isAvailable": True, "isFree": True}]}
        assert request.method == "GET"
        return httpx.Response(200, json=answers[path])

    c, epg = fake_http(handle)
    with c:
        args = (make_slot(), program, {100: row}, {100: program}, CHANNELS, NOW)
        assert preflight(epg, epg, fake_runtime(tmp_path, "trial"), *args) == "broadcast_already_reserved"
        reservations.clear()
        assert preflight(epg, epg, fake_runtime(tmp_path, "trial", {"ok": False}), *args) == "storage_unavailable_or_low"


def test_trial_sync_uses_approved_alternative_then_is_idempotent(tmp_path, monkeypatch):
    primary, p1 = pair(100)
    alternative, p2 = pair(101, 2, START + 86400000, decided="alternative")
    alternative["episode_group"] = primary["episode_group"]
    p1_changed = p1 | {"startAt": START + 1800000}
    posts = []

    def handle(request):
        import json
        if request.method == "POST":
            posts.append(json.loads(request.content))
            return httpx.Response(201, json={"reserveId": 4})
        answers = {"/api/config": {"encode": [PROFILE], "recorded": ["recorded"]},
                   "/api/schedules/detail/100": p1_changed, "/api/schedules/detail/101": p2,
                   "/api/reserves": {"total": 0, "reserves": []}, "/api/tuners": [
                       {"types": ["BS", "CS"], "isAvailable": True, "isFree": True}
                   ], "/api/recorded": {"total": 0, "records": []}, "/api/recording": {"total": 0, "records": []}}
        return httpx.Response(200, json=answers[request.url.path])

    monkeypatch.setattr("arms.operation.utc_ms", lambda: NOW)
    c, epg = fake_http(handle)
    with c, connect(tmp_path / "arm.sqlite") as db:
        manifest = {"episodes": [{"primary": slot_for(primary, p1), "alternatives": [slot_for(alternative, p2)]}], "site": site(epg)}
        run = publish(db, {"generated_at": "test", "mode": "dry_run", "trial_plan": manifest}, [], [], [])
        approve(db, run, fingerprint(manifest))
        args = (epg, epg, fake_runtime(tmp_path, "trial"), [primary, alternative], {100: p1, 101: p2}, CHANNELS, "2.10.0")
        result = sync(db, *args)
        assert result["skipped"][100] == "slot_changed_since_approval_or_scan"
        assert result["submitted"][0]["program_id"] == 101
        assert sync(db, *args)["submitted"] == []
    assert len(posts) == 1


def test_recording_encoding_completed_and_missing_is_review(tmp_path, monkeypatch):
    from arms.booking import insert

    monkeypatch.setattr("arms.results.probe_media", lambda *_: True)
    with connect(tmp_path / "arm.sqlite") as db:
        entry = insert(db, make_slot(), "trial", NOW)
        reserve = reserve_from(entry)
        record = {"id": 7, "programId": 100, "channelId": 1, "startAt": START, "endAt": END, "name": entry["name"]}
        ts = {"path": entry["directory"] + "/source.m2ts", "size": 5, "media_kind": "recording_ts", "recorded_ids": [7]}
        mp4 = {"path": entry["directory"] + "/out.mp4", "size": 3, "media_kind": "encoded", "recorded_ids": [7]}
        scenarios = [
            ([reserve], [], [], "reserved"),
            ([reserve], [record | {"isRecording": True}], [ts], "recording"),
            ([], [record], [ts], "recorded"),
            ([], [record | {"isEncoding": True}], [ts], "encoding"),
            ([], [record], [ts, mp4], "completed"),
            ([], [record], [ts], "review"),
        ]
        for reserves, records, assets, expected in scenarios:
            instance = reconcile(db, reserves, records, assets, tmp_path, CAPACITY, END + 1000)[0]
            assert instance["state"] == expected
            if expected in {"completed", "review"}:
                assert blocked(make_slot(99, 2), entries(db))


def test_known_recording_failure_allows_alternative_only(tmp_path):
    from arms.booking import insert

    with connect(tmp_path / "arm.sqlite") as db:
        entry = insert(db, make_slot(), "trial", NOW)
        record = {"id": 7, "programId": 100, "channelId": 1, "startAt": START, "endAt": END, "name": entry["name"],
                  "dropLogFile": {"dropCnt": 2}}
        ts = {"path": entry["directory"] + "/source.m2ts", "size": 5, "media_kind": "recording_ts", "recorded_ids": [7]}
        assert reconcile(db, [], [record], [ts], tmp_path, CAPACITY, END + 1)[0]["state"] == "failed"
        assert reconcile(db, [], [record], [ts], tmp_path, CAPACITY, END + 2)[0]["state"] == "waiting_rerun"
        assert not blocked(make_slot(101, 2), entries(db))
        assert blocked(make_slot(), entries(db))


def test_nfs_mount_and_capacity_fail_closed(tmp_path):
    root = str(tmp_path)
    assert mount_for(root, [f"1 0 1:1 / / rw - overlay overlay rw",
                           f"2 1 1:2 / {root} ro - nfs 192.0.2.1:/TV ro"])[1:] == ("nfs", "192.0.2.1:/TV")
    assert check(tmp_path, GIB)["reason"] == "expected_nfs_not_mounted"
    need = estimate(START, END)["required_bytes"]
    assert not has_capacity({"ok": True, "free_bytes": need + GIB - 1, "minimum_free_bytes": GIB}, need)
    assert has_capacity(CAPACITY, need)


@pytest.mark.parametrize("foreign,recording", [(True, False), (False, True), (False, False)])
def test_explicit_cancel_only_owned_future_reservation(tmp_path, monkeypatch, foreign, recording):
    from arms.booking import insert, save

    deletes = []
    monkeypatch.setattr("arms.operation.utc_ms", lambda: NOW)
    with connect(tmp_path / "arm.sqlite") as db:
        row = insert(db, make_slot(), "trial", NOW)
        save(db, row, NOW, "reserved", "fixture", reserve_id=2)
        reserve = reserve_from(row) | ({"directory": "manual"} if foreign else {})

        def handle(request):
            if request.method == "DELETE":
                deletes.append(request)
                return httpx.Response(200, json={})
            data = {"/api/version": {"version": "2.10.0"}, "/api/reserves/2": reserve,
                    "/api/schedules/detail/100": pair()[1], "/api/recording": {
                        "records": [{"id": 1, "programId": 100}] if recording else [], "total": int(recording),
                    }}
            return httpx.Response(200, json=data[request.url.path])

        client, epg = fake_http(handle)
        with client:
            with pytest.raises(SourceError):
                cancel_future(db, epg, fake_runtime(tmp_path, "dry-run"), 2)
            stop(tmp_path)
            if foreign or recording:
                with pytest.raises(SourceError):
                    cancel_future(db, epg, fake_runtime(tmp_path, "dry-run"), 2)
            else:
                assert cancel_future(db, epg, fake_runtime(tmp_path, "dry-run"), 2)["state"] == "cancelled"
    assert len(deletes) == int(not foreign and not recording)


def test_trial_shortlist_filters_paid_openings_and_deduplicates_other_station():
    items = [pair(100), pair(101, 2, START + 1800000, decided="alternative"), pair(102, episode="8")]
    items[1][0]["episode_group"] = items[0][0]["episode_group"]
    items[2][0]["access"]["type"] = "free_opening"
    plan = shortlist([item[0] for item in items], {item[1]["id"]: item[1] for item in items},
                     [], [["GR"], ["BS", "CS"]], CHANNELS, NOW)
    assert len(plan["episodes"]) == 1 and plan["coverage"] == ["GR", "calendar", "other_station"]
    assert plan["episodes"][0]["alternatives"][0]["program_id"] == 101


def test_epg_only_strong_episode_requires_agreement_between_title_and_detail():
    row, raw = pair()
    row["identity"].update(tid="", confidence="medium", variant="リマスター")
    row["identity"]["subtitle"] = "星"
    raw.update(name="TVアニメ「宇宙旅」15周年リマスター　第3話", description="第3話「星」")
    assert slot_for(row, raw)["strength"] == "epg_only"
    assert slot_for(row, raw | {"description": "第4話「星」"})["strength"] is None


def test_media_integrity_with_real_ts_and_mp4(tmp_path):
    from subprocess import run

    from arms.storage import probe_media

    for filename, fmt in (("sample.ts", "mpegts"), ("sample.mp4", "mp4")):
        path = tmp_path / filename
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=96x64:rate=25",
             "-f", "lavfi", "-i", "sine=frequency=1000", "-t", "1", "-c:v", "mpeg2video",
             "-c:a", "aac", str(path)], check=True)
        asset = {"path": filename, "size": path.stat().st_size}
        assert probe_media(tmp_path, asset, 1, fmt)
        assert not probe_media(tmp_path, asset, 2, fmt)


def test_emergency_stop_after_intent_but_before_post(tmp_path):
    def never(request):
        pytest.fail("emergency stop issued a POST")

    client, epg = fake_http(never)
    with client, connect(tmp_path / "arm.sqlite") as db:
        result = submit(db, BookingAPI(epg), make_slot(), "trial", NOW, can_submit=lambda: False)
        assert result["state"] == "cancelled"
        assert len(entries(db)) == 1


def test_daemon_retries_with_exponential_backoff(monkeypatch):
    from arms.__main__ import daemon

    waits = []

    def unavailable(*args):
        raise SourceError("read timeout")

    def wait(seconds):
        waits.append(seconds)
        if len(waits) == 4:
            raise KeyboardInterrupt

    monkeypatch.setattr("arms.__main__.scan", unavailable)
    monkeypatch.setattr("arms.__main__.time.sleep", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon(SimpleNamespace(interval=900, no_calendar=False, mode="dry-run"))
    assert waits == [15, 30, 60, 120]

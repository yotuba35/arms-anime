import os
from datetime import datetime

import httpx
import pytest

from arms.channels import broadcast_access, inventory
from arms.identity import CalendarMatcher, identify, parse, same_episode, unresolved_reason
from arms.inventory import link_recordings, scan_nas
from arms.service import change_channel
from arms.simulation import coverage, simulate
from arms.sources import Calendar, JST
from arms.store import channel_policies, connect, latest_channels, publish

LENGTH = 1_800_000
EMPTY = CalendarMatcher([], [], {})
SLOT = int(datetime(2026, 11, 27, 22, tzinfo=JST).timestamp() * 1000)


@pytest.mark.parametrize("flag,name,subscription,access,eligibility", [
    (False, "番組", "unknown", "paid", "review"),
    (False, "番組", "unsubscribed", "paid", "excluded"),
    (False, "番組", "subscribed", "paid", "eligible"),
    (True, "番組", "unknown", "free", "eligible"),
    (True, "［無］番組", "unknown", "free_opening", "eligible"),
    (False, "［無］番組", "subscribed", "unknown", "review"),
    (None, "番組", "unknown", "unknown", "review"),
])
def test_paid_and_free_opening_have_distinct_access_policies(flag, name, subscription, access, eligibility):
    channel = {"reception": "available", "in_scope": True, "excluded": False,
               "subscription": subscription, "observed_paid": 0}
    result = broadcast_access({"isFree": flag, "name": name}, channel)
    assert (result["type"], result["eligibility"]) == (access, eligibility)


def test_channel_observations_preserve_contract_unknown_and_explicit_exclusion():
    channels = {7: {"id": 7, "channel": "30", "channelType": "CS", "serviceId": 10, "networkId": 7}}
    services = [{"id": 7, "serviceId": 10, "networkId": 7, "epgReady": True, "channel": {"type": "CS", "channel": "30"}}]
    programs = [{"channelId": 7, "isFree": True}, {"channelId": 7, "isFree": False}]
    observed = inventory(channels, services, programs, [["BS", "CS"]], {})[7]
    assert observed["reception"] == "available"
    assert observed["subscription"] == "unknown"
    assert broadcast_access(programs[0], observed)["type"] == "free_opening"
    assert inventory(channels, [], programs, [["CS"]], {})[7]["reception"] == "unknown"
    explicit = inventory(channels, services, programs, [["CS"]], {7: {"excluded": True}})[7]
    assert broadcast_access(programs[0], explicit)["eligibility"] == "excluded"


def test_operator_setting_backs_up_previous_state(tmp_path, monkeypatch):
    monkeypatch.setenv("ARMS_DATA", str(tmp_path))
    path = tmp_path / "arm.sqlite"
    with connect(path) as db:
        publish(db, {"phase": "1.1", "generated_at": "snapshot"}, [], [], [], [{"id": 42}])
    setting = change_channel(42, {"subscription": "subscribed"}, "test explicit confirmation")
    assert setting["policy"]["field_evidence"]["subscription"]["reason"] == "test explicit confirmation"
    assert latest_channels(path) == [{"id": 42}]
    with connect(path, readonly=True) as db:
        assert channel_policies(db)[42]["subscription"] == "subscribed"
    with connect(tmp_path / "channel-backups" / os.path.basename(setting["backup"]), readonly=True) as db:
        assert channel_policies(db) == {}


def broadcast(number, channel, offset=0, **extra):
    return {"id": number, "channelId": channel, "startAt": SLOT + offset, "endAt": SLOT + offset + LENGTH,
            "name": "宇宙旅 第3話「星」", "genre1": 7, "subGenre1": 0, **extra}


def test_same_episode_on_different_stations_with_calendar_slot_evidence():
    station = [{"ChID": str(i), "ChName": f"局{i}"} for i in (1, 2)]
    broadcasts = [{"TID": "41", "ChID": str(i), "StTime": f"2026-11-27 {21+i}:00:00",
                   "EdTime": f"2026-11-27 {21+i}:30:00", "Count": "3", "STSubTitle": "星"} for i in (1, 2)]
    matcher = CalendarMatcher(station, broadcasts, {"41": {"TID": "41", "Title": "宇宙旅", "Cat": "1"}})
    a = identify(broadcast(11, 1), "局1", matcher)[0]
    b = identify(broadcast(22, 2, 2 * LENGTH), "局2", matcher)[0]
    assert (a.tid, b.tid) == ("41", "41")
    assert same_episode(a, b, LENGTH, LENGTH)


@pytest.mark.parametrize("name,season,episode", [
    ("宇宙旅 シーズンⅢ ＃０９「星」", "3", "9"),
    ("宇宙旅 第二期 第二十六話「星」", "2", "26"),
    ("宇宙旅 Season IV Episode IX「星」", "4", "9"),
])
def test_season_and_episode_in_roman_and_kanji(name, season, episode):
    parsed = parse(name)
    assert (parsed.season, parsed.episode) == (season, episode)


def test_episode_and_subtitle_from_detail_lines():
    parsed = parse("宇宙旅", "今夜の作品\r\n第四十六話「星」")
    assert (parsed.episode, parsed.subtitle, parsed.episode_source) == ("46", "星", "epg_detail")
    conflicting = identify(broadcast(1, 1, description="第4話「星」"), "局", EMPTY)[0]
    assert conflicting.episode_conflict and conflicting.confidence == "low"


@pytest.mark.parametrize("later", [
    "宇宙旅(1999) 第3話「星」",
    "宇宙旅(2026) 第2期 第3話「星」",
    "宇宙旅(2026) 総集編 第3話「星」",
    "宇宙旅(2026) 特別編 第3話「星」",
])
def test_remakes_seasons_and_specials_stay_separate(later):
    a = identify(broadcast(1, 1, name="宇宙旅(2026) 第3話「星」"), "", EMPTY)[0]
    b = identify(broadcast(2, 1, name=later), "", EMPTY)[0]
    assert not same_episode(a, b, LENGTH, LENGTH)


def test_consecutive_episode_sets_and_unknown_episode():
    bundle = parse("宇宙旅 #5,6", "#5「星」#6「月」")
    assert bundle.bundled and bundle.episodes == ("5", "6")
    assert bundle.bundle_subtitles == (("5", "星"), ("6", "月"))
    assert parse("宇宙旅 第129～132話").episodes == ("129", "130", "131", "132")
    assert parse("宇宙旅 season2 7話～9話").episodes == ("7", "8", "9")
    identity, _, _ = identify(broadcast(1, 1, name="宇宙旅"), "", EMPTY)
    assert not identity.episode and identity.confidence == "low"
    assert unresolved_reason({"identity": vars(identity), "classification": "anime"}) == "episode_number_missing"


def test_calendar_connection_failure_retains_epg_identity(tmp_path):
    def offline(request):
        raise httpx.ConnectError("offline", request=request)

    with connect(tmp_path / "arm.sqlite") as db, httpx.Client(transport=httpx.MockTransport(offline)) as client:
        calendar = Calendar(client, db)
        assert calendar.lookup("ChLookup", "ChItem", 3600) == []
        assert calendar.sources["errors"][0]["message"] == "ConnectError"
    identity, classification, _ = identify(broadcast(1, 1), "局", EMPTY)
    assert identity.episode == "3" and classification == "anime"


def simulation_row(program_id, group_id):
    return {"program_id": program_id, "episode_group": group_id, "decision": "candidate",
            "identity": {"confidence": "high", "episode": str(group_id)}, "classification": "anime"}


def test_scarce_episode_uses_shared_tuner_first_and_moves_repeat():
    programs = {1: broadcast(1, 1), 2: broadcast(2, 2, 2 * LENGTH),
                3: broadcast(3, 2, 60_000), 4: broadcast(4, 3)}
    rows = [simulation_row(1, 1), simulation_row(2, 1), simulation_row(3, 2), simulation_row(4, 3)]
    channels = {1: {"channelType": "BS"}, 2: {"channelType": "CS"}, 3: {"channelType": "GR"}}
    result = simulate(rows, programs, [], [["BS", "CS"], ["GR"]], channels)
    assert result["before"]["groups"] == 2
    assert result["after"]["groups"] == 3 and result["after"]["proposal_conflicts"] == 0
    assert rows[0]["simulation"]["state"] == "alternate"
    assert rows[1]["simulation"]["state"] == "selected"


def test_existing_reservation_is_protected_and_remains_unchanged():
    reserve = broadcast(200, 2)
    original = dict(reserve)
    programs = {1: broadcast(1, 1), 2: broadcast(2, 2, 2 * LENGTH)}
    rows = [simulation_row(1, 1), simulation_row(2, 1)]
    channels = {1: {"channelType": "BS"}, 2: {"channelType": "CS"}}
    result = simulate(rows, programs, [reserve], [["BS", "CS"]], channels)
    assert result["existing_occupied_slots"] == 1 and reserve == original
    assert not rows[0]["simulation"]["available_against_existing"]
    assert rows[1]["simulation"]["state"] == "selected"


def test_qnap_native_ts_and_encoded_file_use_epg_type(tmp_path):
    for name in ("source.m2ts", "output.mp4", "unregistered.mp4"):
        (tmp_path / name).write_bytes(b"media")
    assets, _, _ = scan_nas(tmp_path)
    link_recordings(assets, [{"id": 1, "videoFiles": [
        {"filename": "source.m2ts", "size": 5, "type": "ts"},
        {"filename": "output.mp4", "size": 5, "type": "encoded"},
    ]}])
    assert {row["path"]: row["media_kind"] for row in assets} == {
        "source.m2ts": "recording_ts", "output.mp4": "encoded", "unregistered.mp4": "unverified_video",
    }


def test_episode_bundle_terminal_mark_does_not_hide_last_number():
    identity, _, _ = identify(broadcast(1, 1, name="宇宙旅 #9,10END", description="#9「星」#10「月」"),
                              "", EMPTY)
    assert identity.episodes == ("9", "10")
    assert identity.confidence == "medium" and not identity.episode_conflict


def test_coverage_counts_a_proven_episode_only_once_in_bundle_and_single():
    single = simulation_row(1, 1)
    single["identity"].update(tid="44", variant="standard", season="", subtitle="星", episode="1")
    bundle = simulation_row(2, 2)
    bundle["identity"].update(tid="44", variant="standard", season="", episodes=("1", "2"),
                              bundle_subtitles=[("1", "星"), ("2", "月")])
    assert coverage([single, bundle])["identified_episodes"] == 2

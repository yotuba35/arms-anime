import pytest

from arms.identity import CalendarMatcher, identify, parse, same_episode

EMPTY = CalendarMatcher([], [], {})
LENGTH = 1_800_000


def epg(name, genre=0, **fields):
    return {"id": 1, "name": name, "genre1": 7, "subGenre1": genre, **fields}


def test_epg_normalizes_episode_season_subtitle_and_marks():
    identity, classification, evidence = identify(epg("アニメ　星の館 第２期＃０３「未来」[再][字]"), "", EMPTY)
    assert classification == "anime"
    assert (identity.title, identity.season, identity.episode, identity.subtitle) == ("星の館 第2期", "2", "3", "未来")
    assert identity.confidence == "medium"
    assert "episode_label" in evidence


@pytest.mark.parametrize("name,genre,expected", [
    ("銀河戦隊", 2, "excluded"),
    ("声優バラエティ #1", 0, "excluded"),
    ("映画「星の館」", 1, "anime"),
    ("OVA 星の館", 0, "anime"),
    ("星の館 特別編", 0, "anime"),
    ("アニメ枠 未定", 15, "unknown"),
])
def test_classification(name, genre, expected):
    identity, classification, _ = identify(epg(name, genre), "", EMPTY)
    assert classification == expected
    if name.startswith("映画"):
        assert "星の館" in identity.title


def make_matcher():
    rows = [{"PID": "00", "TID": "42", "ChID": "9", "StTime": "2026-11-27 22:00:00",
             "EdTime": "2026-11-27 22:30:00", "Count": "3", "STSubTitle": "星"}]
    return CalendarMatcher([{"ChID": "9", "ChName": "例示局"}], rows,
                           {"42": {"TID": "42", "Title": "宇宙旅", "Cat": "1", "FirstYear": "2026"}})


def test_calendar_adds_episode_and_detects_anime_without_epg_genre():
    matcher = make_matcher()
    program = {"name": "宇宙旅", "startAt": matcher.time("2026-11-27 22:00:00"),
               "endAt": matcher.time("2026-11-27 22:30:00")}
    identity, classification, evidence = identify(program, "例示局", matcher)
    assert classification == "anime"
    assert (identity.tid, identity.episode, identity.subtitle, identity.confidence) == ("42", "3", "星", "high")
    assert "calendar_station_time_title" in evidence
    for changed in ({"name": "宇宙旅 第2期"}, {"name": "宇宙旅 #4"}, {"name": "宇宙旅 #3「別の話」"},
                    {"endAt": program["endAt"] + 500000}):
        assert not identify(program | changed, "例示局", matcher)[0].tid
    assert not identify(program, "別局", matcher)[0].tid


@pytest.mark.parametrize("other", [
    "宇宙旅(1999) #3「星」", "宇宙旅(2026) 第2期 #3「星」",
    "宇宙旅(2026) #3「空」", "宇宙旅(2026) 特別編 #3「星」",
    "宇宙旅(2026) #3-#4", "宇宙旅(2026) #3「星」[吹]",
])
def test_distinct_season_remake_special_bundle_and_version(other):
    a = identify(epg("宇宙旅(2026) #3「星」"), "", EMPTY)[0]
    b = identify(epg(other), "", EMPTY)[0]
    assert not same_episode(a, b, LENGTH, LENGTH)


def test_safe_epg_only_dedup_needs_edition_and_subtitle():
    a = identify(epg("宇宙旅(2026) #3「星」"), "", EMPTY)[0]
    b = identify(epg("宇宙旅（２０２６）＃３「星」[再]"), "", EMPTY)[0]
    assert same_episode(a, b, LENGTH, LENGTH)
    assert not same_episode(a, b, LENGTH, LENGTH * 2)
    a = identify(epg("宇宙旅 #3「星」"), "", EMPTY)[0]
    assert not same_episode(a, a, LENGTH, LENGTH)
    assert parse("宇宙旅 一挙 #3～#4").bundled


def test_chapter_label_and_quoted_series():
    identity = parse("TVアニメ「宇宙旅」 Chapter 22「星」")
    assert (identity.normalized_title, identity.episode, identity.subtitle) == ("宇宙旅", "22", "星")

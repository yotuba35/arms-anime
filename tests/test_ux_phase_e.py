"""UX Phase E: fast duplicate candidates, a merge that skips needless work, and programme-block names."""
import random
import time
from dataclasses import asdict
from datetime import datetime
from difflib import SequenceMatcher
from itertools import combinations

import pytest

from arms import admin_engine
from arms.admin_engine import Command, Engine
from arms.identity import is_frame_title, key, parse
from arms.merge import duplicate_candidates, similar_pairs
from arms.preferences import observe_catalog
from arms.sources import JST
from arms.store import connect, encode


def brute_force(titles):
    """The original all-pairs scan, kept as the reference the optimized search must reproduce."""
    found = []
    for (i, a), (j, b) in combinations(list(enumerate(titles)), 2):
        first, second = key(a[1]), key(b[1])
        exact = first == second
        ratio = SequenceMatcher(None, first, second).ratio()
        if not first or not second or not (exact or min(len(first), len(second)) >= 5 and ratio >= .86):
            continue
        found.append((i, j, round(ratio, 3), exact))
    return found


def synthetic_titles(count, seed=7):
    rng = random.Random(seed)
    stems = ["星降る港の夜話", "月灯り郵便航路", "北風楽団", "砂時計と渡り鳥", "ミント彗星観測部", "雲上灯台の手紙", "Battle Spirits", "ワンパンマン"]
    letters = "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん"
    titles = []
    for n in range(count):
        base = rng.choice(stems) if rng.random() < .25 else "".join(rng.choice(letters) for _ in range(rng.randint(3, 22)))
        suffix = rng.choice(["", "", "", " 2期", "！", " [字]", "　第3期", "２"])
        prefix = rng.choice(["epg:", "syoboi:", "manual:"])
        titles.append((f"{prefix}{n:04d}", base + suffix))
    return sorted(titles)


def test_similar_pairs_reproduces_the_all_pairs_scan():
    titles = tuple(synthetic_titles(260)) + (("epg:blank", "   "), ("epg:short-a", "ab"), ("epg:short-b", "ＡＢ"),
                                           ("epg:zw-a", "長い作品​タイトル"), ("epg:zw-b", "長い作品タイトル"),
                                           ("epg:sim-a", "長い作品タイトル！"))
    titles = tuple(sorted(titles))
    similar_pairs.cache_clear()
    assert list(similar_pairs(titles)) == brute_force(titles)
    assert any(exact for *_, exact in similar_pairs(titles)) and any(not exact for *_, exact in similar_pairs(titles))


def test_candidates_are_much_faster_and_cached_across_merges():
    titles = synthetic_titles(700)
    catalog = {"works": {work: {"title": title, "policy": None, "scope": None} for work, title in titles}}
    similar_pairs.cache_clear()
    start = time.perf_counter()
    first = duplicate_candidates(catalog, [], [], [])
    cold = time.perf_counter() - start
    # The all-pairs scan took about 5 seconds for 666 works; allow a wide margin for slow CI.
    assert cold < 2.0, cold
    start = time.perf_counter()
    second = duplicate_candidates(catalog, [], [], [])
    assert time.perf_counter() - start < cold and second == first
    assert similar_pairs.cache_info().hits >= 1
    # A policy change keeps (id, title) and reuses the pairs; only the summaries are rebuilt.
    catalog["works"][titles[0][0]]["policy"] = "favorite"
    assert similar_pairs.cache_info().currsize == 1
    assert len(duplicate_candidates(catalog, [], [], [])) == len(first)


SOURCE, TARGET = "epg:星降る港", "syoboi:123"


@pytest.fixture
def engine(tmp_path):
    engine = Engine(tmp_path)
    engine.initialize()
    with connect(engine.path) as db, db:
        db.executemany("INSERT INTO catalog_works(id,title) VALUES (?,?)", [(SOURCE, "星降る港"), (TARGET, "星降る港")])
        db.execute("INSERT INTO admin_config VALUES (1,0,?)", (encode({"settings": {}, "works": {}, "aliases": {}, "episodes": {}, "programs": {}, "titles": {}}),))
    return engine


def test_merge_between_catalog_works_does_not_read_every_broadcast(engine, monkeypatch):
    """The UI sends the scan run id with each command; a catalog-to-catalog merge must not load all rows for it."""
    def forbidden(*args, **kwargs):
        raise AssertionError("rows_for must not run for a merge between catalog works")
    monkeypatch.setattr(admin_engine, "rows_for", forbidden)
    revision = engine.snapshot()["revision"]
    assert engine.mutate(Command(operation="merge", revision=revision, run=5, work=SOURCE, target=TARGET)) == revision + 1
    assert engine.mutate(Command(operation="unmerge", revision=revision + 1, run=5, work=SOURCE)) == revision + 2


def test_merge_still_resolves_works_that_exist_only_in_the_scan(engine, monkeypatch):
    called = []
    monkeypatch.setattr(admin_engine, "rows_for", lambda db, run: called.append(run) or {})
    revision = engine.snapshot()["revision"]
    with pytest.raises(Exception):
        engine.mutate(Command(operation="merge", revision=revision, run=5, work="epg:scan-only", target=TARGET))
    assert called == [5]


@pytest.mark.parametrize("title", [
    "十月スタートアニメ", "10月スタート  アニメ", "１０月スタートアニメ", "4月期新アニメ", "[新]TVアニメ", "テレビアニメ", "劇場アニメ", "アニメ",
    "冬アニメ", "新番組紹介", "アニメ特番  生放送スペシャル", "恐怖コレクターPR番組  放送中!注目の新番組",
])
def test_block_names_and_generic_labels_are_not_works(title):
    assert is_frame_title(title)


@pytest.mark.parametrize("title", [
    "", None, "薬屋のひとりごと", "TVアニメ「カードファイト!! ヴァンガード」15周年リマスター", "アニメ　薬屋のひとりごと",
    "月曜アニメ劇場 ルパン三世", "ワンパンマン 全12話一挙放送", "10月のスープ", "冬のソナタ", "転生したらスライムだった件",
])
def test_real_titles_are_not_treated_as_blocks(title):
    assert not is_frame_title(title)


def assessment(title, tid=""):
    identity = asdict(parse(f"{title} #1")) | {"confidence": "high", "tid": tid, "title": title}
    return {"work_id": f"syoboi:{tid}" if tid else f"epg:{key(title)}", "classification": "anime", "identity": identity}


def test_detection_does_not_register_a_block_name_but_keeps_real_works(engine):
    items = [assessment("10月スタート  アニメ"), assessment("薬屋のひとりごと"), assessment("アニメ", tid="9")]
    with connect(engine.path) as db, db:
        db.execute("DELETE FROM catalog_works")
        observe_catalog(db, items, {}, datetime.now(JST).isoformat())
        works = {row[0] for row in db.execute("SELECT id FROM catalog_works")}
        seasons = {row[0] for row in db.execute("SELECT work_id FROM catalog_seasons")}
    assert works == {"epg:" + key("薬屋のひとりごと"), "syoboi:9"}
    assert seasons == works


def test_leftover_block_names_are_listed_for_the_library(engine):
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO catalog_works(id,title) VALUES ('epg:10月スタートアニメ','10月スタート  アニメ')")
    snapshot = engine.snapshot()
    assert snapshot["frame_works"] == ["epg:10月スタートアニメ"]
    assert SOURCE in snapshot["catalog"]["works"] and "epg:10月スタートアニメ" in snapshot["catalog"]["works"]


def broadcast(title, *, program_id, tid=""):
    """An assessed first episode that the EPG itself marks as a premiere."""
    item = assessment(title, tid=tid)
    item["identity"] |= {"episode": "1", "episodes": ["1"], "season": ""}
    now = datetime.now(JST)
    return item | {"name": f"{title} #1", "decision": "candidate", "evidence": [], "explicit_premiere": True, "program_id": program_id,
                   "start_at": (now.replace(microsecond=0)).isoformat(), "channel": "局A", "access": {"eligibility": "eligible"}}


def test_scan_catalog_then_premieres_survives_block_names(engine):
    """The scan runs observe_catalog and then observe_premieres on the same assessments (foreign keys are on)."""
    from arms.notices import observe_premieres

    rows = [broadcast("10月スタート  アニメ", program_id=1), broadcast("新番組紹介", program_id=2), broadcast("薬屋のひとりごと", program_id=3)]
    now = datetime.now(JST)
    with connect(engine.path) as db, db:
        db.execute("DELETE FROM catalog_works")
        observe_catalog(db, rows, {}, now.isoformat())
        observe_premieres(db, rows, ([], [], {}), now)
        observe_premieres(db, rows, ([], [], {}), now)  # the next scan repeats it
        works = {row[0] for row in db.execute("SELECT id FROM catalog_works")}
        premieres = {row[0] for row in db.execute("SELECT work FROM premieres")}
    assert works == {"epg:" + key("薬屋のひとりごと")}
    assert premieres == works


def test_every_premiere_work_is_in_the_catalog_for_mixed_inputs(engine):
    """Block names with and without a calendar id, mixed with real works, never leave a premiere without a catalog work."""
    from arms.notices import observe_premieres

    rows = [broadcast("テレビアニメ", program_id=1), broadcast("劇場アニメ", program_id=2, tid="7"), broadcast("星降る港の夜話", program_id=3)]
    titles = {"7": {"Title": "劇場アニメ", "Cat": "1", "FirstYear": "2026", "FirstMonth": "12"}}
    now = datetime.now(JST)
    with connect(engine.path) as db, db:
        db.execute("DELETE FROM catalog_works")
        observe_catalog(db, rows, titles, now.isoformat())
        observe_premieres(db, rows, ([], [], titles), now)
        orphans = db.execute("SELECT id FROM premieres WHERE work NOT IN (SELECT id FROM catalog_works)").fetchall()
        registered = {row[0] for row in db.execute("SELECT work FROM premieres")}
    assert not orphans
    assert "epg:" + key("テレビアニメ") not in registered and "epg:" + key("星降る港の夜話") in registered

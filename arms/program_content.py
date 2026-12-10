"""Archive EPG text under the exact airing and its identified work."""
import json
import re
import unicodedata

from .identity import serialized_work_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS program_content (
    program_id INTEGER NOT NULL,
    starts_at TEXT NOT NULL,
    work TEXT NOT NULL,
    season TEXT NOT NULL,
    edition_year TEXT NOT NULL,
    variant TEXT NOT NULL,
    tid TEXT NOT NULL,
    brief TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (program_id, starts_at)
);
CREATE INDEX IF NOT EXISTS program_content_by_work ON program_content(work, starts_at DESC);
"""

GENRES = ("ニュース・報道", "スポーツ", "情報・ワイドショー", "ドラマ", "音楽", "バラエティ",
          "映画", "アニメ・特撮", "ドキュメンタリー・教養", "劇場・公演", "趣味・教育", "福祉")
ANIME_GENRES = {0: "国内アニメ", 1: "海外アニメ", 2: "特撮"}
INTRO = {"作品紹介", "作品概要", "作品情報", "シリーズ紹介", "シリーズ概要"}
STORY = {"番組内容", "今回の番組内容", "あらすじ", "今回のあらすじ", "ストーリー", "番組概要", "番組詳細"}
CREDITS = re.compile(r"^(?:出演|声の出演|声優|キャスト|スタッフ|原作|監督|演出|脚本|制作|製作|音楽|主題歌)")
PROMOTION = re.compile(r"^(?:番組ホームページ|ホームページ|公式(?:サイト|ホームページ|SNS|X|Twitter)|配信情報|おしらせ|お知らせ|関連情報)$", re.I)
MARKED_HEADING = re.compile(r"^[◇◆▽▼■]\s*([^：:]{1,40})(?:[：:]\s*(.*))?$")
BRACKETED_HEADING = re.compile(r"^【([^】]{1,40})】\s*(.*)$")


def plain(value):
    if not isinstance(value, str):
        return ""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = "".join(char for char in value if char in "\n\t" or not unicodedata.category(char).startswith("C"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.strip() for line in value.split("\n"))).strip()


def kind_for(heading):
    key = unicodedata.normalize("NFKC", heading).strip()
    if PROMOTION.fullmatch(key):
        return "promotion"
    if key in INTRO:
        return "intro"
    if re.sub(r"[\s0-9]+$", "", key) in STORY:
        return "story"
    if CREDITS.search(key):
        return "credits"
    return None


def sections(description, extended):
    parts = []
    heading, kind, lines = "番組詳細", "detail", []
    for line in [*plain(extended).splitlines(), None]:
        match = (MARKED_HEADING.match(line) or BRACKETED_HEADING.match(line)) if line else None
        named = kind_for(match[1]) if match else kind_for(line) if line and len(line) <= 12 else None
        # Preserve bracketed cast roles as text within a credits section.
        if line is not None and not (named or match and line[0] in "◇◆▽▼■"):
            lines.append(line)
            continue
        text = plain("\n".join(lines))
        if text and kind != "promotion":
            parts.append({"label": heading, "kind": kind, "text": text})
        if line is not None:
            heading, kind = (match[1] if match else line), named or "detail"
            lines = [match[2]] if match and match[2] else []
    base = re.sub(r"\s+", "", description)
    seen = set()
    out = []
    for part in parts:
        key = re.sub(r"\s+", "", part["text"])
        if key not in seen and (key != base or part["kind"] == "intro"):
            seen.add(key)
            out.append(part)
    return out


def genres(row):
    result = []
    for i in range(1, 4):
        category, subgenre = row.get(f"genre{i}"), row.get(f"subGenre{i}")
        if type(category) is not int or not 0 <= category < len(GENRES):
            continue
        label = ANIME_GENRES.get(subgenre, GENRES[category]) if category == 7 else GENRES[category]
        if label not in result:
            result.append(label)
    return result


def linked(identity):
    return bool((identity.get("confidence") in {"high", "medium"} or identity.get("tid") or identity.get("master_id"))
                and not identity.get("episode_conflict"))


def pack(row, identity, channel, source):
    description = plain(row.get("description"))
    parts = sections(description, row.get("extended"))
    genre = genres(row)
    if not (description or parts or genre):
        return None
    story = next((part["text"] for part in parts if part["kind"] == "story"), "")
    intro = next((part["text"] for part in parts if part["kind"] == "intro"), "")
    episodes = list(identity.get("episodes") or ([identity["episode"]] if identity.get("episode") else []))
    return {
        "source": source, "description": description, "sections": parts, "genres": genre,
        "brief": intro or description or story, "brief_kind": "intro" if intro else "broadcast",
        "season": str(identity.get("season") or ""), "year": str(identity.get("year") or ""),
        "variant": identity.get("variant") or "standard", "episodes": episodes,
        "subtitle": identity.get("subtitle") or "", "channel": channel, "title": identity.get("title"),
    }


def observe(db, assessments, programs, recordings, attempts, aliases):
    """Consume already-fetched schedule rows and the existing recording inventory."""
    from .sources import jst

    def persist(program_id, starts_at, work, identity, content):
        if not content or not program_id or not starts_at or not work:
            return False
        db.execute("""
            INSERT INTO program_content VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(program_id, starts_at) DO UPDATE SET work=excluded.work,season=excluded.season,
                edition_year=excluded.edition_year,variant=excluded.variant,tid=excluded.tid,
                brief=excluded.brief,payload=excluded.payload
            WHERE program_content.work <> excluded.work OR program_content.season <> excluded.season
                OR program_content.edition_year <> excluded.edition_year OR program_content.variant <> excluded.variant
                OR program_content.tid <> excluded.tid
                OR ((excluded.brief <> '' OR program_content.brief = '')
                AND program_content.payload <> excluded.payload
                AND NOT (json_extract(program_content.payload,'$.source')='EPGStation 番組表'
                         AND json_extract(excluded.payload,'$.source')='EPGStation 録画履歴'))
        """, (program_id, starts_at, aliases.get(work, work), content["season"], content["year"],
              content["variant"], str(identity.get("tid") or ""), content["brief"],
              json.dumps(content, ensure_ascii=False)))
        return True

    stats = {"anime_airings": 0, "description_present": 0, "extended_present": 0,
             "linked_overview": 0, "reused_recording_overviews": 0}
    owned = {row["recorded_id"]: row for row in attempts if row.get("recorded_id") is not None}
    for row in recordings:
        program_id = row.get("programId")
        started = row.get("startAt")
        if not program_id or not started:
            continue
        identity = row.get("identity") or {}
        attempt = owned.get(row.get("id"))
        if attempt and attempt.get("program_id") == program_id and linked(attempt.get("identity") or {}):
            identity = attempt["identity"]
        elif row.get("classification") != "anime" or not linked(identity):
            continue
        content = pack(row, identity, row.get("channel"), "EPGStation 録画履歴")
        if persist(program_id, jst(started).isoformat(), serialized_work_id(identity), identity, content) and content["brief"]:
            stats["reused_recording_overviews"] += 1
    for assessment in assessments:
        identity = assessment["identity"]
        if assessment["classification"] == "excluded":
            db.execute("DELETE FROM program_content WHERE program_id=? AND starts_at=?",
                       (assessment["program_id"], assessment["start_at"]))
        if assessment["classification"] != "anime":
            continue
        stats["anime_airings"] += 1
        row = programs[assessment["program_id"]]
        stats["description_present"] += bool(plain(row.get("description")))
        stats["extended_present"] += bool(plain(row.get("extended")))
        if not linked(identity):
            continue
        content = pack(row, identity, assessment["channel"], "EPGStation 番組表")
        if not content:
            db.execute("DELETE FROM program_content WHERE program_id=? AND starts_at=? AND work<>?",
                       (assessment["program_id"], assessment["start_at"],
                        aliases.get(assessment["work_id"], assessment["work_id"])))
        if persist(assessment["program_id"], assessment["start_at"], assessment["work_id"], identity, content) and content["brief"]:
            stats["linked_overview"] += 1
    return stats


def summaries(db, now):
    rows = db.execute("""
        WITH ranked AS (
            SELECT work, starts_at, brief, payload,
                   row_number() OVER (PARTITION BY work ORDER BY
                       json_extract(payload,'$.brief_kind')='intro' DESC,
                       starts_at >= ? DESC, CASE WHEN starts_at >= ? THEN starts_at END,
                       starts_at DESC, program_id DESC) AS rank
            FROM program_content WHERE brief <> ''
        ), editions AS (
            SELECT work, count(DISTINCT nullif(season,'')) seasons, count(DISTINCT nullif(edition_year,'')) years,
                   count(DISTINCT variant) variants, count(DISTINCT nullif(tid,'')) tids
            FROM program_content GROUP BY work
        )
        SELECT ranked.work, starts_at, brief, payload, max(seasons,years,variants,tids)>1
        FROM ranked JOIN editions USING (work) WHERE rank=1
    """, (now, now))
    return {work: {"ambiguous": True} if ambiguous else
            {key: data[key] for key in ("brief_kind", "episodes", "season", "subtitle", "genres", "source", "channel")}
            | {"brief": brief, "start_at": start}
            for work, start, brief, raw, ambiguous in rows if (data := json.loads(raw))}


def details(db, works, offset):
    if not works:
        return {"rows": [], "next": None}
    page_size = 12
    placeholders = ",".join("?" for _ in works)
    rows = list(db.execute(f"""
        SELECT program_id, starts_at, payload FROM program_content
        WHERE work IN ({placeholders}) ORDER BY starts_at DESC, program_id DESC LIMIT ? OFFSET ?
    """, (*works, page_size + 1, offset)))
    return {"rows": [json.loads(raw) | {"program_id": program, "start_at": starts_at}
                     for program, starts_at, raw in rows[:page_size]],
            "next": offset + page_size if len(rows) > page_size else None}


def notice_overview(db, program_id, start, work, aliases):
    if not program_id or not start:
        return {}
    row = db.execute("SELECT work,brief,payload FROM program_content WHERE program_id=? AND starts_at=?",
                     (program_id, start)).fetchone()
    if not row or not row[1] or aliases.get(row[0], row[0]) != work:
        return {}
    data = json.loads(row[2])
    label = "作品紹介" if data["brief_kind"] == "intro" else (
        "第" + "・".join(data["episodes"]) + "話の番組概要" if data["episodes"] else "番組概要")
    snippet = " ".join(row[1].split())
    return {"epg_overview": snippet if len(snippet) <= 500 else snippet[:499]+"…",
            "epg_overview_label": label, "epg_genres": data["genres"]}

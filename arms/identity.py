"""Conservative identification, with evidence retained per broadcast."""
import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from .config import setting
from .sources import JST

MARK = re.compile(r"[\[【](?:再|新|終|字|二|多|解|デ|無|初|吹|映|手|生|4K|HDR|CC|SS|S|5\.1)[\]】]")
NUM = r"(?:[0-9]{1,5}(?:\.\d+)?|[〇零一二三四五六七八九十百千]{1,8}|[IVXLCDM]{1,12})"
END_BOUNDARY = r"(?=(?:END\b)|[^\w.]|$)"
EPISODE = re.compile(
    rf"#\s*(?P<hash>{NUM}){END_BOUNDARY}|第\s*(?P<jp>{NUM})\s*(?:話|回|夜)"
    rf"|(?:^|\s)(?:episode|chapter|ep\.|score|作戦)\s*(?P<en>{NUM})(?![\w.])", re.I
)
QUOTED = re.compile(r"「([^」]+)」|『([^』]+)』")
SEASON = re.compile(
    rf"(?:第?\s*({NUM})\s*(?:期|シーズン|シリーズ)|(?:season|シーズン|part|パート)\s*({NUM})(?![\w.]))",
    re.I,
)
ROMAN = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
JAPANESE_DIGITS = dict(zip("〇零一二三四五六七八九", (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9)))
ROMAN_DIGITS = dict(zip("IVXLCDM", (1, 5, 10, 50, 100, 500, 1000)))
UNITS = {"十": 10, "百": 100, "千": 1000}
YEAR = re.compile(r"[（(]((?:19|20)\d\d)(?:年(?:版|制作)?)?[）)]")
VARIANTS = {
    "movie": r"劇場版|アニメ映画|映画版|^映画[ :「『]",
    "special": r"特別編|特別篇|番外編|総集編|特別版|特別放送|ダイジェスト|(?:^|\s)SP(?:\s|$)",
    "ova": r"\bOVA\b|\bOAD\b",
    "edited": r"再編集|ディレクターズカット|完全版|短縮版|新編集|ノーカット|リマスター|修正版",
    "dubbed": r"吹替|吹き替え",
    "subtitled": r"字幕版|字幕スーパー",
}
MULTI = re.compile(r"(?:#|第)\s*\d+(?:\.\d+)?(?:話)?\s*(?:[~〜～～\-・&,、/]|と)\s*(?:#|第)?\s*\d|一挙|連続放送|(?:#\s*\d+.*){2}")
INFO = re.compile(r"アニメ(?:情報|紹介)番組|声優バラエティ|^劇場版公開記念|番宣|放送直前(?:特番|SP)", re.I)
ANIME_WORD = re.compile(r"^(?:TV)?アニメ(?:\s|[「『])|^劇場版アニメ|^アニメ映画|テレビアニメ|劇場(?:版)?アニメ|長編アニメ|アニメーション映画|アニメ作品")
@lru_cache(maxsize=4)
def station_ids(raw):
    if not raw:
        return {}
    try:
        pairs = json.loads(raw)
        return {int(channel): str(station) for channel, station in pairs.items()}
    except (AttributeError, TypeError, ValueError):
        return {}


def normalize(value):
    return re.sub(r"[\u200b\ufeff]", "", unicodedata.normalize("NFKC", value or "")).strip()


def key(value):
    return re.sub(r"\s+", "", normalize(value).casefold())


# Programme-block names and generic labels ("10月スタートアニメ", "新番組"), not works with episodes of their own.
FRAME_TITLE = re.compile(
    r"^(?:\d{1,2}|[一二三四五六七八九十]{1,3})月(?:期|スタート|開始|放送開始)?(?:の)?(?:新)?(?:tv|テレビ)?アニメ"
    r"|^(?:春|夏|秋|冬|今期|新)(?:の|期)?(?:新)?(?:tv|テレビ)?アニメ(?:枠|特集|一覧|情報)?$"
    r"|^(?:tv|テレビ|劇場|劇場版|新)?アニメ(?:枠|番組|特番|特集|スペシャル)?$"
    r"|^アニメ(?:特番|特集|ラインナップ)|新番組|pr番組")


def is_frame_title(title):
    """True when a title names a programme block or is a generic label rather than a work."""
    text = key(MARK.sub("", normalize(title)))
    return bool(text) and bool(FRAME_TITLE.search(text))


def number(match):
    return next(group for group in match.groups() if group is not None) if match else ""


@dataclass
class Identity:
    title: str
    normalized_title: str
    season: str
    episode: str
    subtitle: str
    variant: str
    year: str
    bundled: bool
    tid: str = ""
    confidence: str = "low"
    episodes: tuple = ()
    episode_source: str = ""
    subtitle_source: str = ""
    episode_conflict: bool = False
    synopsis_hash: str = ""
    bundle_subtitles: tuple = ()
    master_id: str = ""



def canonical_number(text):
    text = normalize(text)
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        whole, dot, fraction = text.partition(".")
        return str(int(whole)) + (dot + fraction if fraction else "")
    upper = text.upper()
    if upper and ROMAN.fullmatch(upper):
        values = [ROMAN_DIGITS[char] for char in upper]
        return str(sum(-value if i + 1 < len(values) and value < values[i + 1] else value
                       for i, value in enumerate(values)))
    if not text or any(char not in JAPANESE_DIGITS and char not in UNITS for char in text):
        return ""
    if all(char in JAPANESE_DIGITS for char in text):
        return str(int("".join(str(JAPANESE_DIGITS[char]) for char in text)))
    total, pending, previous = 0, None, 10000
    for char in text:
        if char in UNITS:
            unit = UNITS[char]
            if unit >= previous:
                return ""
            total += (1 if pending is None else pending) * unit
            previous, pending = unit, None
        elif pending is not None:
            return ""
        else:
            pending = JAPANESE_DIGITS[char]
    return str(total + (pending or 0))


def season_info(title):
    # Remove only a terminal season label, leaving other edition qualifiers in the name.
    match = SEASON.search(title)
    roman = re.search(r"(?<=[^\x00-\x7f ])\s*([IVX]+)$|\s+([IVX]+)$", title)
    if not match and roman and len(title[:roman.start()].strip()) >= 3:
        match = roman
    season = canonical_number(number(match))
    if season and not title[match.end():].strip(" )】」』"):
        base = title[:match.start()].rstrip(" (【")
        return season, f"{key(base)}|season:{season}"
    return season, key(title)


def episode_span(text, start_only=False):
    match = EPISODE.match(text) if start_only else EPISODE.search(text)
    range_first = re.search(rf"(?:第)?({NUM})\s*話?\s*[~〜～]\s*(?:第)?({NUM})\s*話", text)
    if range_first and (not start_only or range_first.start() == 0) and (not match or range_first.start() <= match.start()):
        left, right = map(canonical_number, range_first.groups())
        if left.isdecimal() and right.isdecimal() and 0 < int(right) - int(left) <= 100:
            return range_first.start(), range_first.end(), tuple(str(i) for i in range(int(left), int(right) + 1))
    if not match:
        return None
    value = canonical_number(number(match))
    if not value:
        return None
    numbers = [value]
    end = match.end()
    while additional := re.match(rf"\s*([~〜～,、&・/\-]|と)\s*(?:#|第)?\s*({NUM})(?:話)?{END_BOUNDARY}", text[end:], re.I):
        operator, raw = additional.groups()
        other = canonical_number(raw)
        if not other:
            break
        if operator in "~〜～-" and numbers[-1].isdecimal() and other.isdecimal() and 0 < int(other) - int(numbers[-1]) <= 100:
            numbers.extend(str(i) for i in range(int(numbers[-1]) + 1, int(other) + 1))
        elif operator in "~〜～-":
            # Unknown or implausibly long span. Keep the multi-episode marker without inventing coverage.
            return match.start(), end + additional.end(), ()
        else:
            numbers.append(other)
        end += additional.end()
    return match.start(), end, tuple(dict.fromkeys(numbers))


def detail_identity(description, extended, expected):
    numbers, subtitles, unquoted = [], {}, ""
    for line in (normalize(description) + "\n" + normalize(extended)).splitlines():
        line = re.sub(r"^(?:【(?:番組内容|あらすじ|話数)】|[◇■]\s*)", "", line.strip())
        if not line:
            continue
        remainder = line
        while span := episode_span(remainder, start_only=True):
            _, end, episodes = span
            remainder = remainder[end:].strip(" :・")
            if re.match(r"^(?:では|まで|の(?:放送|振り返り)|は(?:こちら|以下)|から|を(?:放送後|ご覧))", remainder):
                break
            numbers.extend(episodes)
            quote = QUOTED.match(remainder)
            if len(episodes) == 1 and quote:
                subtitles[episodes[0]] = number(quote)
                remainder = remainder[quote.end():].lstrip()
            elif len(episodes) == 1 and 0 < len(remainder) <= 40 and not re.search(r"[。…]|^(?:は|では|から)", remainder):
                unquoted = remainder
        if len(expected) == 1 and expected[0] not in subtitles and line.startswith(("「", "『")):
            quote = QUOTED.match(line)
            if quote and line[quote.end():].strip() and not line[quote.end():].lstrip().startswith(("と", "の", "ー", "—")):
                subtitles[expected[0]] = number(quote)
    return tuple(dict.fromkeys(numbers)), subtitles, unquoted


def parse(name, description="", extended=""):
    raw = normalize((name or "").replace("\u3000", "  "))
    text = MARK.sub("", raw).strip()
    text = re.sub(r"^(?:アニメA[・: ]+|<アニメギルド>\s*|プチプチ・アニメ\s+|(?:TV)?アニメ\s*[:：]?\s+(?!$)|(?:TV)?アニメ(?=[「『]))", "", text, flags=re.I)
    text = re.sub(r"^(?:再放送[ :]+|[【〔](?:再放送|新番組|最終回)[】〕]\s*)|\s+AnichU$", "", text, flags=re.I)
    if text.startswith(("「", "『")) and (quoted := QUOTED.match(text)):
        text = number(quoted) + " " + text[quoted.end():]
    text = re.sub(r"[【\[]\s*(?:ANIMAZING!+|ノイタミナ|アニメイズム|アニメギルド|アニメA|NUMAnimation)\s*[】\]]", " ", text, flags=re.I).strip()
    variant_text = text + (" 吹替" if "[吹]" in raw else "")
    markers = [key(m.group()) for pattern in VARIANTS.values()
               for m in re.finditer(pattern, variant_text, re.I)]
    variant = "|".join(sorted(set(markers))) or "standard"
    title, subtitle, episodes = text, "", ()
    span = episode_span(text)
    if span is None:
        position = re.search(r"\((\d{1,3})\)(?=\s*[^\d]|$)", text)
        if position and position.start() > 0 and not re.search(r"「|『", text[:position.start()]):
            span = position.start(), position.end(), (canonical_number(position[1]),)
    if span is None:
        # Plain spaced numbers need a separate subtitle, as in BS日テレ listings.
        position = re.search(r"\s{2,}(\d{1,3})\s{2,}(?=\S)", text)
        if position:
            span = position.start(), position.end(), (canonical_number(position[1]),)
    source = ""
    if span and span[0] > 0:
        start, end, episodes = span
        title = text[:start]
        tail = re.sub(r"^\s*(?:END\b|完$)", "", text[end:], flags=re.I).strip(" :・▼▽")
        subtitle = number(QUOTED.match(tail)) or tail
        source = "epg_title"
    elif quote := QUOTED.search(text):
        title, subtitle = text[:quote.start()], number(quote)

    title = title.strip(" :・▼▽")
    if key(title) in {"映画", "劇場版", "アニメ映画"} and subtitle:
        title, subtitle = f"{title} {subtitle}", ""
    subtitle = subtitle.strip("「」『』 ")
    subtitle_source = "epg_title" if subtitle else ""
    detail, subtitles, unquoted = detail_identity(description, extended, episodes)
    conflict = bool(episodes and detail and not set(detail).issubset(episodes))
    if not episodes and detail:
        episodes, source = detail, "epg_detail"
    bundled = bool(MULTI.search(text) or len(episodes) > 1 or span and not span[2])
    if bundled:
        subtitle, subtitle_source = "", ""
    elif len(episodes) == 1 and not conflict and not subtitle:
        subtitle = subtitles.get(episodes[0]) or (unquoted if detail else "")
        subtitle_source = "epg_detail" if subtitle else ""
    if subtitle and episodes and subtitles.get(episodes[0]) and key(subtitle) != key(subtitles[episodes[0]]):
        # A quoted fragment of a synopsis is weaker than a subtitle in the title.
        if detail:
            conflict = True
    season, normalized_title = season_info(title)
    synopsis = key(description)
    fingerprints = (tuple((episode, key(subtitles[episode])) for episode in episodes if episode in subtitles)
                    if bundled else ())
    return Identity(title, normalized_title, season, episodes[0] if episodes else "", subtitle, variant,
                    number(YEAR.search(title)), bundled, episodes=episodes, episode_source=source,
                    subtitle_source=subtitle_source, episode_conflict=conflict,
                    synopsis_hash=hashlib.sha256(synopsis.encode()).hexdigest() if len(synopsis) >= 38 else "",
                    bundle_subtitles=fingerprints)


class CalendarMatcher:
    def __init__(self, channels, broadcasts, titles):
        self.channel_names = {row["ChID"]: {key(row.get("ChName")), key(row.get("ChiEPGName"))} - {""}
                              for row in channels}
        self.by_time = defaultdict(list)
        for row in broadcasts:
            title = titles.get(row["TID"])
            if not title:
                continue
            try:
                start = self.time(row["StTime"])
                end = self.time(row["EdTime"])
            except ValueError:
                continue
            self.by_time[start // 60000].append((row, title, start, end))

    @staticmethod
    def time(value):
        return int(datetime.fromisoformat(value).replace(tzinfo=JST).timestamp() * 1000)

    def match(self, program, identity, station):
        if not identity.normalized_title or not program.get("startAt") or not program.get("endAt"):
            return None, "no_calendar_match"
        station_key = key(station)
        station_alias = station_ids(setting("STATION_IDS")).get(program.get("channelId"))
        found = []
        diagnostic = 0
        start, end = program["startAt"], program["endAt"]
        for minute in range((start - 120000) // 60000, (start + 120000) // 60000 + 1):
            for row, title, cal_start, cal_end in self.by_time.get(minute, []):
                if abs(start - cal_start) > 120000:
                    continue
                if row["ChID"] != station_alias and station_key not in self.channel_names.get(row["ChID"], set()):
                    continue
                diagnostic = max(diagnostic, 1)
                if abs(end - cal_end) > 120000:
                    continue
                diagnostic = max(diagnostic, 2)
                canonical = normalize(title.get("Title"))
                names = {season_info(normalize(title.get(field)))[1] for field in ("Title", "ShortTitle")} - {""}
                if identity.normalized_title not in names:
                    continue
                diagnostic = max(diagnostic, 3)
                canonical_season = season_info(canonical)[0]
                if identity.season and identity.season != canonical_season:
                    continue
                if identity.year and title.get("FirstYear") and identity.year != title["FirstYear"]:
                    continue
                count = canonical_number(row.get("Count"))
                diagnostic = max(diagnostic, 4)
                if identity.episode and count and (identity.episode != count or identity.bundled):
                    continue
                diagnostic = max(diagnostic, 5)
                cal_subtitle = row.get("SubTitle") or row.get("STSubTitle")
                if identity.subtitle_source == "epg_title" and cal_subtitle and key(identity.subtitle) != key(cal_subtitle):
                    continue
                found.append((row, title))
        matches = {(row["TID"], row.get("Count")) for row, _ in found}
        if len(matches) != 1:
            if found:
                return None, "ambiguous_calendar_match"
            misses = ("calendar_no_station_and_time", "calendar_duration_mismatch", "calendar_title_mismatch",
                      "calendar_edition_mismatch", "calendar_episode_mismatch", "calendar_subtitle_mismatch")
            return None, misses[diagnostic]
        return found[0], "calendar_station_time_title"


def identify(program, station, calendar):
    identity = parse(program.get("name"), program.get("description"), program.get("extended"))
    genres = {program.get(f"subGenre{i}") for i in range(1, 4) if program.get(f"genre{i}") == 7}
    matched, reason = calendar.match(program, identity, station)
    evidence = [reason]
    category = ""
    if matched:
        broadcast, title = matched
        category = title.get("Cat", "")
        identity.tid = title["TID"]
        official = normalize(title.get("Title"))
        if official:
            identity.title = official
            identity.normalized_title = season_info(official)[1]
        identity.year = identity.year or title.get("FirstYear", "")
        identity.season = identity.season or season_info(normalize(title.get("Title")))[0]
        count = canonical_number(broadcast.get("Count"))
        if count and not identity.episodes:
            identity.episode = count
            identity.episodes = (count,)
            identity.episode_source = "calendar"
        cal_subtitle = broadcast.get("SubTitle") or broadcast.get("STSubTitle")
        if cal_subtitle and not identity.bundled and identity.subtitle_source != "epg_title":
            identity.subtitle = cal_subtitle
            identity.subtitle_source = "calendar"
        if MULTI.search(normalize(broadcast.get("SubTitle"))) or broadcast.get("Count") and not count:
            identity.bundled = True
        if category == "7" and identity.variant == "standard":
            identity.variant = "ova"
    name = normalize(program.get("name"))
    description = normalize(program.get("description"))
    if genres:
        evidence.append(f"epg_genre:{','.join(sorted(str(x) for x in genres))}")
    if identity.episode:
        evidence.extend(["episode_label", f"episode_source:{identity.episode_source}"])
    if identity.subtitle:
        evidence.extend(["subtitle", f"subtitle_source:{identity.subtitle_source}"])
    if category in {"4", "5"} or (2 in genres and not genres & {0, 1} and category not in {"1", "7", "10"}) or INFO.search(MARK.sub("", name).strip()):
        return identity, "excluded", evidence + ["tokusatsu_or_anime_information"]
    animation_text = bool(ANIME_WORD.search(name + " " + description))
    if animation_text:
        evidence.append("animation_text")
    anime = bool(genres & {0, 1} or category in {"1", "7", "10"} or animation_text)
    film_candidate = (category == "8" or bool(re.match(r"^劇場版[ 「『]", MARK.sub("", name).strip()))
                      and any(program.get(f"genre{i}") == 6 for i in range(1, 4)))
    if film_candidate and not anime:
        evidence.append("theatrical_film_animation_unverified")
    if identity.bundled:
        evidence.append("multiple_episodes")
    if identity.episode_conflict:
        evidence.append("epg_episode_or_subtitle_conflict")
    elif identity.bundled:
        if len(identity.episodes) > 1 and len(identity.bundle_subtitles) == len(identity.episodes):
            identity.confidence = "medium"
    elif identity.episode and identity.tid and identity.variant == "standard":
        identity.confidence = "high"
    elif identity.episode and identity.subtitle:
        identity.confidence = "medium"
    if hasattr(calendar, "correct"):
        identity = calendar.correct(program, identity)
        if identity.master_id:
            evidence.append("operator_work_master")
    return identity, "anime" if anime else "unknown" if 15 in genres or film_candidate else "other", evidence


def work_id(identity):
    if identity.master_id:
        return identity.master_id
    return f"syoboi:{identity.tid}" if identity.tid else f"epg:{identity.normalized_title}"


def serialized_work_id(identity):
    if identity.get("master_id"):
        return identity["master_id"]
    if identity.get("tid"):
        return f"syoboi:{identity['tid']}"
    if identity.get("normalized_title"):
        return f"epg:{identity['normalized_title']}"
    return None


def same_episode(a, b, length_a, length_b):
    if (a.confidence == "low" or b.confidence == "low" or a.episode_conflict or b.episode_conflict
            or not a.episodes or set(a.episodes) != set(b.episodes) or a.bundled != b.bundled):
        return False
    if a.variant != b.variant or a.season != b.season or abs(length_a - length_b) > 120000:
        return False
    if a.year and b.year and a.year != b.year:
        return False
    if a.subtitle and b.subtitle and key(a.subtitle) != key(b.subtitle):
        return False
    if a.bundled and (not a.bundle_subtitles or dict(a.bundle_subtitles) != dict(b.bundle_subtitles)):
        return False
    if a.master_id or b.master_id:
        return work_id(a) == work_id(b)
    if a.tid and b.tid:
        return a.tid == b.tid
    if a.normalized_title != b.normalized_title:
        return False
    if not (a.subtitle and b.subtitle or a.bundled):
        return False
    return bool(a.year and a.year == b.year or a.synopsis_hash and a.synopsis_hash == b.synopsis_hash)


def unresolved_reason(row):
    identity = row["identity"]
    if row["classification"] == "unknown":
        return "anime_type_unconfirmed"
    if identity.get("episode_conflict"):
        return "epg_episode_or_subtitle_conflict"
    if identity["bundled"]:
        return "bundle_missing_number_or_subtitle"
    if identity["episode"]:
        return "episode_missing_corroboration"
    return "episode_number_missing"

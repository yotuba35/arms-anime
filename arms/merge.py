"""Reversible work aliases and read projections; recording ledgers stay untouched."""
from copy import deepcopy
from difflib import SequenceMatcher
from collections import Counter
from functools import lru_cache
import json
from datetime import datetime
from .sources import JST

from .identity import key, serialized_work_id


def canonical(work, aliases):
    seen = set()
    while work in aliases and work not in seen:
        seen.add(work)
        work = aliases[work]
    return work


def project_rows(rows, policy, catalog):
    aliases = policy.get("aliases", {})
    out = []
    for original in rows:
        row = dict(original)
        identity = dict(row.get("identity") or {})
        work = row.get("work_id") or serialized_work_id(identity)
        target = canonical(work, aliases)
        if target:
            row["work_id"] = target
            identity["master_id"] = target
            title = policy.get("works", {}).get(target, {}).get("title") or catalog.get("works", {}).get(target, {}).get("title")
            if title:
                identity["title"] = title
                # Names of broadcasts are evidence; only merged display names change.
                if target != work:
                    row["name"] = title
            row["identity"] = identity
        out.append(row)
    return out


def effective_policy(policy):
    result = dict(policy)
    result["works"] = deepcopy(policy.get("works", {}))
    result["episodes"] = dict(policy.get("episodes", {}))
    aliases = policy.get("aliases", {})
    for source in sorted(aliases):
        target = canonical(source, aliases)
        for field, value in policy.get("works", {}).get(source, {}).items():
            if field == "title":
                continue
            result["works"].setdefault(target, {}).setdefault(field, value)
    for signature, included in policy.get("episodes", {}).items():
        work, season, episode = json.loads(signature)
        target = canonical(work, aliases)
        signature = json.dumps([target, season, episode], ensure_ascii=False, separators=(",", ":"))
        result["episodes"].setdefault(signature, included)
    return result


def duplicate_candidates(catalog, broadcasts, history, episodes):
    works = {work: dict(entry, id=work, episodes=set(), collected=set(), latest=None)
             for work, entry in catalog["works"].items()}
    for row in episodes:
        if row["work"] in works:
            works[row["work"]]["episodes"].add((row.get("season") or "", row["number"]))
    for row in history:
        work = works.setdefault(row["work"], dict(id=row["work"], title=row["title"], episodes=set(), collected=set(), latest=None))
        ep = (row.get("season") or "", row.get("episode"))
        if ep[1]:
            work["episodes"].add(ep)
            if row.get("status") in {"success", "recorded", "collected", "completed"}:
                work["collected"].add(ep)
        if row.get("start"):
            stamp = row["start"]
            stamp = datetime.fromtimestamp(stamp / 1000, JST).isoformat() if isinstance(stamp, (int, float)) else stamp
            work["latest"] = max(work["latest"] or "", stamp)
    for row in broadcasts:
        work = works.get(row.get("work_id"))
        if work:
            identity = row.get("identity") or {}
            for ep in identity.get("episodes") or [identity.get("episode")]:
                if ep:
                    work["episodes"].add((identity.get("season") or "", ep))
            if row.get("start_at"):
                work["latest"] = max(work["latest"] or "", row["start_at"])
    candidates = []
    def summary(row):
        return {**{k: row.get(k) for k in ("id", "title", "policy", "scope", "latest")},
                "episodes": len(row["episodes"]), "collected": len(row["collected"])}
    ordered = sorted(works.values(), key=lambda r: r["id"])
    for i, j, similarity, exact in similar_pairs(tuple((row["id"], row["title"]) for row in ordered)):
        a, b = ordered[i], ordered[j]
        source, target = (b, a) if a["id"].startswith("syoboi:") and not b["id"].startswith("syoboi:") else (a, b)
        candidates.append({"source": summary(source), "target": summary(target),
                           "reason": "同名" if exact else "類似名（別作品・続編の可能性あり）",
                           "similarity": similarity, "exact": exact,
                           "recommended": exact and source["id"].startswith("epg:") and target["id"].startswith("syoboi:")})
    return sorted(candidates, key=lambda r: (-r["similarity"], r["target"]["title"]))


@lru_cache(maxsize=2)
def similar_pairs(titles):
    """Index pairs (i < j) of normalized-equal or >=0.86 similar titles, in the order of an all-pairs scan.

    Depends only on (id, title), so a merge or policy change reuses the cached result. Instead of
    SequenceMatcher on every pair, equal titles are grouped by hash, and similar ones are narrowed
    by the length bound 2*min/(la+lb) before the exact ratio is evaluated.
    """
    keys = [key(title) for _, title in titles]
    groups = {}
    for index, text in enumerate(keys):
        if text:
            groups.setdefault(text, []).append(index)
    exact = {(i, j) for members in groups.values() for n, i in enumerate(members) for j in members[n + 1:]}
    found = []
    by_length = sorted((index for index, text in enumerate(keys) if len(text) >= 5), key=lambda index: len(keys[index]))
    letters = {index: Counter(keys[index]) for index in by_length}
    for position, j in enumerate(by_length):
        for i in by_length[:position]:
            total = len(keys[i]) + len(keys[j])
            # ratio <= 2*min(len)/total, and <= the shared-character count bound; both are exact upper bounds.
            if 2 * len(keys[i]) < .86 * total or 2 * sum((letters[i] & letters[j]).values()) < .86 * total:
                continue
            first, second = (i, j) if i < j else (j, i)
            if (first, second) in exact:
                continue
            # SequenceMatcher is order-sensitive: score each pair the way the id-ordered scan would.
            ratio = SequenceMatcher(None, keys[first], keys[second]).ratio()
            if ratio >= .86:
                found.append((first, second, round(ratio, 3), False))
    for first, second in exact:
        found.append((first, second, round(SequenceMatcher(None, keys[first], keys[second]).ratio(), 3), True))
    return tuple(sorted(found, key=lambda row: row[:2]))

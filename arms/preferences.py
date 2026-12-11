"""Catalog observations and recording preferences stored alongside the booking ledger."""
import json

from .identity import is_frame_title, work_id

POLICIES = ("favorite", "priority", "record", "automatic", "low", "exclude")
RANK = {"favorite": 0, "priority": 1, "record": 2, "automatic": 3, "low": 4}
SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_series (id TEXT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS catalog_works (
  id TEXT PRIMARY KEY, series_id TEXT REFERENCES catalog_series(id), title TEXT NOT NULL,
  policy TEXT, scope TEXT, generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS series_preferences (
  series_id TEXT PRIMARY KEY REFERENCES catalog_series(id), policy TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_seasons (
  work_id TEXT REFERENCES catalog_works(id), season TEXT NOT NULL,
  PRIMARY KEY(work_id, season)
);
CREATE TABLE IF NOT EXISTS catalog_episodes (
  work_id TEXT NOT NULL, season TEXT NOT NULL, episode TEXT NOT NULL,
  subtitle TEXT, PRIMARY KEY(work_id, season, episode),
  FOREIGN KEY(work_id, season) REFERENCES catalog_seasons(work_id, season)
);
CREATE TABLE IF NOT EXISTS catalog_observations (
  work_id TEXT REFERENCES catalog_works(id), source TEXT NOT NULL, payload TEXT NOT NULL,
  updated TEXT NOT NULL, PRIMARY KEY(work_id, source)
);
CREATE TABLE IF NOT EXISTS attribute_preferences (
  kind TEXT NOT NULL, value TEXT NOT NULL, policy TEXT NOT NULL, PRIMARY KEY(kind, value)
);
"""


def load_catalog(db, *, raw=False):
    works = {key: {"title": title, "series": series, "policy": policy, "scope": scope, "generation": generation}
             for key, series, title, policy, scope, generation in db.execute(
                 "SELECT id, series_id, title, policy, scope, generation FROM catalog_works")}
    observations = {}
    for work, source, payload, updated in db.execute(
        "SELECT work_id,source,payload,updated FROM catalog_observations"
    ):
        observations.setdefault(work, {})[source] = json.loads(payload) | {"updated": updated}
    if not raw:
        from .policy import load
        from .merge import canonical
        _, legacy = load(db)
        aliases = legacy["aliases"]
        original = dict(works)
        for source in sorted(aliases):
            target = canonical(source, aliases)
            if source not in original or target not in works:
                continue
            for field in ("policy", "scope", "series"):
                if works[target].get(field) is None:
                    works[target][field] = original[source].get(field)
            target_obs = observations.setdefault(target, {})
            for provider, data in list(observations.get(source, {}).items()):
                if provider not in target_obs:
                    target_obs[provider] = data
                else:
                    # Keep provider payloads, and combine facts even when both sides have the same provider.
                    target_obs[provider + ":" + source] = data
                    target_obs[provider] = target_obs[provider] | {"facts": [*target_obs[provider].get("facts", []), *data.get("facts", [])]}
        works = {work: entry for work, entry in works.items() if canonical(work, aliases) == work}
        observations = {work: entry for work, entry in observations.items() if canonical(work, aliases) == work}
    return {"works": works, "observations": observations,
            "series": {key: {"title": title, "policy": policy} for key, title, policy in db.execute(
                "SELECT s.id,s.title,p.policy FROM catalog_series s LEFT JOIN series_preferences p ON s.id=p.series_id")},
            "attributes": {kind + ":" + value: policy for kind, value, policy in db.execute(
                "SELECT kind,value,policy FROM attribute_preferences")}}


def resolution(policy, identity, explicit=None):
    catalog = policy.get("catalog", {})
    work = work_id(identity)
    entry = catalog.get("works", {}).get(work, {})
    scope = entry.get("scope")
    if explicit is False:
        return "exclude", "episode_excluded"
    if explicit is True:
        return "record", "episode_record"
    if scope == "first" and (identity.episode != "1" or identity.confidence == "low" or identity.bundled):
        return "exclude", "first_episode_only"
    value, reason = work_preference(policy, work)
    return (value or "automatic", reason)


def work_preference(policy, work):
    from .merge import canonical, effective_policy
    work = canonical(work, policy.get("aliases", {}))
    policy = effective_policy(policy)
    catalog = policy.get("catalog", {})
    entry = catalog.get("works", {}).get(work, {})
    individual = entry.get("policy")
    if individual in POLICIES and individual != "automatic":
        return individual, "work_preference"
    if individual is None:
        legacy = policy["works"].get(work, {}).get("included")
        if legacy is not None:
            return ("record" if legacy else "exclude"), "legacy_work_policy"
    series = catalog.get("series", {}).get(entry.get("series"), {}).get("policy")
    if series in POLICIES and series != "automatic":
        return series, "series_preference"
    attrs = catalog.get("attributes", {})
    matches = []
    values = {}
    for observation in catalog.get("observations", {}).get(work, {}).values():
        for fact in observation.get("facts", ()):
            if fact.get("confidence") == "high":
                values.setdefault(fact["kind"], set()).add(fact["value"])
    for kind, labels in values.items():
        if kind == "age" and len(labels) != 1:
            continue
        matches.extend(attrs.get(f"{kind}:{label}") for label in labels)
    if "exclude" in matches:
        return "exclude", "attribute_preference"
    if "priority" in matches:
        return "priority", "attribute_preference"
    return None, "default_preference"


def observe_catalog(db, assessments, titles, updated):
    for item in assessments:
        if item["classification"] != "anime":
            continue
        work, identity = item["work_id"], item["identity"]
        if not identity.get("tid") and is_frame_title(identity["title"]):
            continue  # A block name or generic label is not kept as a work; the broadcast itself is judged as before.
        season = identity["season"] or ""
        db.execute("INSERT OR IGNORE INTO catalog_works(id,title) VALUES (?,?)", (work, identity["title"]))
        if identity["confidence"] != "low":
            db.execute("INSERT OR IGNORE INTO catalog_seasons VALUES (?,?)", (work, season))
            subtitles = dict(identity.get("bundle_subtitles") or ())
            db.executemany("INSERT OR IGNORE INTO catalog_episodes VALUES (?,?,?,?)",
                           [(work, season, episode, subtitles.get(episode, identity["subtitle"]))
                            for episode in identity["episodes"]])
    rows = {}
    for item in assessments:
        identity = item["identity"]
        tid = str(identity.get("tid") or "")
        if item["classification"] == "anime" and tid in titles:
            meta = titles[tid]
            rows[item["work_id"]] = {"id": tid, "title": meta.get("Title"), "alias": meta.get("ShortTitle"),
                                     "category": meta.get("Cat"), "year": meta.get("FirstYear"),
                                     "month": meta.get("FirstMonth"), "facts": []}
    db.executemany("INSERT INTO catalog_observations VALUES (?,'syoboi',?,?) ON CONFLICT(work_id,source) "
                   "DO UPDATE SET payload=excluded.payload,updated=excluded.updated",
                   [(work, json.dumps(row, ensure_ascii=False), updated) for work, row in rows.items()])

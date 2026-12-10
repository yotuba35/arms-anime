"""Persistent operator policy applied to each engine scan."""
import json
from copy import deepcopy
from datetime import datetime
from dataclasses import replace

from .identity import canonical_number, key, normalize, work_id
from .preferences import resolution

DEFAULT = {"settings": {}, "works": {}, "aliases": {}, "episodes": {}, "programs": {}, "titles": {}}


def load(db):
    row = db.execute("SELECT revision, payload FROM admin_config WHERE id=1").fetchone()
    # Never hand out the module-level nested dicts: callers edit the policy in place.
    return (row[0], deepcopy(DEFAULT) | json.loads(row[1])) if row else (0, deepcopy(DEFAULT))


class WorkCatalog:
    def __init__(self, calendar, policy):
        self.calendar = calendar
        from .merge import effective_policy
        self.policy = effective_policy(policy)

    def match(self, *args):
        return self.calendar.match(*args)

    def correct(self, program, identity):
        pid = program.get("programId", program.get("id"))
        original = work_id(identity)
        raw = key(program.get("name"))
        correction = self.policy["titles"].get(raw, {}) | self.policy["programs"].get(str(pid), {})
        target = correction.get("work_id", self.policy["aliases"].get(original, original))
        master = self.policy["works"].get(target, {})
        if not correction and target == original and not master.get("title"):
            return identity
        title = (correction.get("title") or master.get("title")
                 or (self.policy.get("catalog", {}).get("works", {}).get(target, {}).get("title") if target != original else None)
                 or identity.title)
        episode = correction.get("episode")
        result = replace(identity, title=title, normalized_title=key(title), master_id=target,
                         season=correction.get("season", identity.season),
                         subtitle=correction.get("subtitle", identity.subtitle))
        if episode is not None:
            number = canonical_number(episode)
            result = replace(result, episode=number, episodes=(number,) if number else (),
                             episode_source="operator", bundled=False, bundle_subtitles=(),
                             episode_conflict=False, confidence="high" if number else "low")
        return result


def decision(policy, program, identity, channel):
    settings = policy["settings"]
    if settings.get("CHANNEL_TYPES") and channel not in settings["CHANNEL_TYPES"]:
        return "broadcast_type_excluded"
    work = work_id(identity)
    episode = episode_key(work, identity.season, identity.episode)
    if resolution(policy, identity, policy["episodes"].get(episode))[0] == "exclude":
        return "operator_scope_excluded"
    if settings.get("UNKNOWN_EPISODES") == "review" and not identity.episode:
        return "episode_number_review"
    if settings.get("NEW_ONLY") and identity.year.isdigit() and int(identity.year) < datetime.now().year:
        return "older_work_excluded"
    if settings.get("RERUNS") == "exclude" and ("[再]" in normalize(program.get("name")) or program.get("isRepeat") is True):
        return "rerun_excluded"
    return None


def episode_key(work, season, episode):
    return json.dumps([work, season, episode], ensure_ascii=False, separators=(",", ":"))


# An answer to a Discord conflict question. It only changes how two specific broadcasts are ranked.
OVERRIDE_RANK = -1


def conflict_overrides(policy):
    """Map program id -> "priority" | "alternate" from saved Discord conflict answers."""
    result = {}
    # A program can appear in several answers; the most recent answer wins.
    for entry in sorted(((policy or {}).get("conflicts") or {}).values(), key=lambda row: row.get("at", 0)):
        first, second, choice = entry.get("a"), entry.get("b"), entry.get("choice")
        if choice == "a":
            result[first] = "priority"
        elif choice == "b":
            result[second] = "priority"
        elif choice == "both":
            result[first] = result[second] = "alternate"
    return result

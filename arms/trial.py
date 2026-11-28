"""Deterministic shortlist, exact approval manifest, and booking candidate identity."""
import hashlib
import json
from collections import defaultdict

from .booking import TRIAL_LIMIT, related
from .config import encode_profile
from .identity import key, parse
from .planner import conflict
from .storage import estimate

MIN_LEAD = 10 * 60 * 1000
PLAN_LEAD = 12 * 60 * 60 * 1000
REBROADCAST_GAP = 2 * 60 * 60 * 1000
MARGIN = 60 * 1000
TRIAL_HORIZON = 5 * 86400000


def high_identity(row, program):
    identity = row["identity"]
    if not identity["episode"] or identity["bundled"] or identity.get("episode_conflict"):
        return None
    if identity["confidence"] == "high" and identity["tid"]:
        return "calendar"
    if identity["tid"] or not identity["subtitle"] or identity["variant"] not in {"standard", "リマスター"}:
        return None
    title = parse(program["name"])
    detail = parse(title.title, program.get("description"), program.get("extended"))
    if (title.episode == detail.episode == identity["episode"] and detail.episode_source == "epg_detail"
            and key(detail.subtitle) == key(identity["subtitle"])
            and (not title.subtitle or key(title.subtitle) == key(detail.subtitle))):
        return "epg_only"
    return None


def slot_for(row, program):
    return {
        "program_id": program["id"], "channel_id": program["channelId"],
        "name": row["name"], "channel": row["channel"], "channel_type": row["channel_type"],
        "start_at": row["start_at"], "end_at": row["end_at"], "start_ms": program["startAt"], "end_ms": program["endAt"],
        "identity": row["identity"], "evidence": row["evidence"], "access": row["access"]["type"],
        "strength": high_identity(row, program), "estimate": estimate(program["startAt"], program["endAt"]),
    }


def trial_allowed(slot):
    return slot["access"] == "free" and slot["strength"] in {"calendar", "epg_only"}


def fingerprint(plan):
    return hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def padded(row):
    return {**row, "startAt": row["startAt"] - MARGIN, "endAt": row["endAt"] + MARGIN}


def shortlist(rows, programs, occupied, tuners, channels, now):
    groups = defaultdict(list)
    if not tuners:
        return {"profile": encode_profile(), "episodes": [], "coverage": [], "available_groups": 0}
    for row in rows:
        group = row.get("episode_group")
        if group is None or row["decision"] not in {"candidate", "alternative"} or row["classification"] != "anime":
            continue
        program = programs[row["program_id"]]
        if not now + PLAN_LEAD <= program["startAt"] <= now + TRIAL_HORIZON:
            continue
        slot = slot_for(row, program)
        if trial_allowed(slot) and not conflict(padded(program), [padded(row) for row in occupied], tuners, channels):
            groups[group].append(slot)
    choices = sorted((sorted(slots, key=lambda slot: (slot["start_ms"], slot["program_id"])) for slots in groups.values()),
                     key=lambda slots: (slots[0]["start_ms"], slots[0]["program_id"]))
    selected, coverage, taken = [], set(), [padded(row) for row in occupied]
    available = len(choices)
    while choices and len(selected) < TRIAL_LIMIT:
        feasible = []
        for slots in choices:
            primary = next((slot for slot in slots if not conflict(padded(programs[slot["program_id"]]), taken, tuners, channels)), None)
            if not primary or any(related(primary, entry["primary"]) for entry in selected):
                continue
            tags = {primary["channel_type"], primary["strength"]}
            if any(alt["channel_id"] != primary["channel_id"] for alt in slots):
                tags.add("other_station")
            if any(alt["channel_id"] != primary["channel_id"]
                   and alt["start_ms"] >= primary["end_ms"] + REBROADCAST_GAP for alt in slots):
                tags.add("later_rebroadcast")
            feasible.append((slots, primary, tags))
        if not feasible:
            break
        slots, primary, tags = min(feasible, key=lambda item: (-len(item[2] - coverage), item[1]["start_ms"]))
        choices.remove(slots)
        taken.append(padded(programs[primary["program_id"]]))
        coverage.update(tags)
        selected.append({"primary": primary, "alternatives": [slot for slot in slots if slot is not primary]})
    return {"profile": encode_profile(), "episodes": selected, "coverage": sorted(coverage), "available_groups": available}

"""Dry Run tuner allocation. All existing reservations are immutable inputs."""
from collections import defaultdict

from .identity import key
from .planner import conflict


def coverage(rows):
    # Unresolved groups remain visible without claiming an identified episode.
    groups = defaultdict(list)
    for row in rows:
        groups[row.get("episode_group", row["program_id"])].append(row)
    known = set()
    unresolved = 0
    for group_id, members in groups.items():
        identities = [row["identity"] for row in members
                      if row["classification"] == "anime" and row["identity"]["confidence"] != "low"]
        if not identities:
            unresolved += 1
            continue
        identity = max(identities, key=lambda candidate: (bool(candidate.get("tid")), bool(candidate.get("year"))))
        episodes = identity.get("episodes") or ([identity["episode"]] if identity["episode"] else [])
        if not episodes:
            unresolved += 1
            continue
        edition = identity.get("tid")
        if not edition and identity.get("year") and identity.get("normalized_title"):
            edition = (identity["normalized_title"], identity["year"])
        subtitles = dict(identity.get("bundle_subtitles") or ())
        for episode in episodes:
            subtitle = key(subtitles.get(episode) or identity.get("subtitle"))
            token = (edition, identity.get("season"), identity.get("variant"), episode, subtitle)
            # Comparable titles, editions and subtitles can link a bundle position to a single airing.
            known.add(token if edition and subtitle else (group_id, episode))
    return {"groups": len(groups), "identified_episodes": len(known), "unresolved_groups": unresolved,
            "episode_estimate": len(known) + unresolved}


def simulate(rows, programs, occupied, tuners, channels):
    groups = defaultdict(list)
    for row in rows:
        if row["decision"] in {"candidate", "alternative"}:
            groups[row["episode_group"]].append(row)
    demand = coverage(row for group in groups.values() for row in group)
    if tuners is None:
        return {"status": "tuners_unavailable", "demand": demand}

    def order(row):
        program = programs[row["program_id"]]
        return program["startAt"], program["id"]

    groups = {group_id: sorted(options, key=order) for group_id, options in groups.items()}
    first_slots = sorted((options[0] for options in groups.values()), key=order)

    def available(row, taken):
        return not conflict(programs[row["program_id"]], taken, tuners, channels)

    def allocate(options_per_group):
        chosen = []
        taken = list(occupied)
        for options in options_per_group:
            choice = next((row for row in options if available(row, taken)), None)
            if choice is not None:
                chosen.append(choice)
                taken.append(programs[choice["program_id"]])
        return chosen

    before = allocate(([row] for row in first_slots))
    possible = {group_id: [row for row in options if available(row, occupied)]
                for group_id, options in groups.items()}
    prioritized = sorted((options for options in possible.values() if options),
                         key=lambda options: (len(options), order(options[0])))
    after = allocate(prioritized)
    # Retain the baseline allocation if its feasible coverage is greater.
    def score(selected):
        totals = coverage(selected)
        return totals["episode_estimate"], totals["identified_episodes"], totals["groups"]

    strategy = "scarcity_then_next_feasible"
    if score(after) < score(before):
        after, strategy = before, "chronological_baseline_retained"
    initial = [programs[row["program_id"]] for row in first_slots]
    before_conflicts = sum(not available(row, occupied + [other for other in initial if other["id"] != row["program_id"]])
                           for row in first_slots)
    final = [programs[row["program_id"]] for row in after]
    after_conflicts = sum(not available(row, occupied + [other for other in final if other["id"] != row["program_id"]])
                          for row in after)
    selected = {row["episode_group"]: row["program_id"] for row in after}
    for options in groups.values():
        for row in options:
            chosen_id = selected.get(row["episode_group"])
            state = "selected" if row["program_id"] == chosen_id else "alternate" if chosen_id else "unallocated"
            row["simulation"] = {"state": state, "selected_program_id": chosen_id,
                                 "available_against_existing": row in possible[row["episode_group"]]}

    return {
        "status": "dry_run", "strategy": strategy, "demand": demand,
        "existing_occupied_slots": len(occupied),
        "before": {"proposal_conflicts": before_conflicts, "unallocated": len(groups) - len(before), **coverage(before)},
        "after": {"proposal_conflicts": after_conflicts, "unallocated": len(groups) - len(after), **coverage(after)},
        "selected_alternatives": sum(row != groups[group_id][0]["program_id"] for group_id, row in selected.items()),
    }

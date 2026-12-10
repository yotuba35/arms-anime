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


def contentions(groups, after, programs, occupied, tuners, channels, rank, order):
    """List candidates whose first airing lost its tuner to another selected candidate.

    Read-only description for Discord confirmation. It never changes the allocation.
    """
    selected = {row["episode_group"]: row for row in after}
    pairs = []
    for group_id, options in groups.items():
        first, chosen = options[0], selected.get(group_id)
        if chosen is first:
            continue
        others = [row for key, row in selected.items() if key != group_id]
        program = programs[first["program_id"]]
        # Existing reservations are immutable, so only a candidate-versus-candidate clash can be asked about.
        if conflict(program, occupied, tuners, channels):
            continue
        taken = occupied + [programs[row["program_id"]] for row in others]
        if not conflict(program, taken, tuners, channels):
            continue
        blockers = [row for row in others if not conflict(
            program, occupied + [programs[other["program_id"]] for other in others if other is not row], tuners, channels)]
        if not blockers:
            continue
        keeper = min(blockers, key=lambda row: (rank(row), order(row)))
        pairs.append({"displaced": first["program_id"], "keeper": keeper["program_id"],
                      "outcome": "alternate" if chosen else "unallocated",
                      "fallback": chosen["program_id"] if chosen else None,
                      "displaced_alternatives": len(options) - 1,
                      "keeper_alternatives": len(groups[keeper["episode_group"]]) - 1})
    return sorted(pairs, key=lambda pair: (programs[pair["displaced"]]["startAt"], pair["displaced"]))


def simulate(rows, programs, occupied, tuners, channels, eligible=None, reason=None):
    groups = defaultdict(list)
    held = {}
    for row in rows:
        if row["decision"] in {"candidate", "alternative"}:
            why = eligible(row) if eligible else None
            if why:
                held[row["program_id"]] = why
                row["simulation"] = {"state": "unallocated", "reason": why}
            else:
                groups[row["episode_group"]].append(row)
    demand = coverage(row for group in groups.values() for row in group)
    if tuners is None:
        return {"status": "tuners_unavailable", "demand": demand, "selected": [], "held": held}

    def order(row):
        program = programs[row["program_id"]]
        return program["startAt"], program["id"]

    groups = {group_id: sorted(options, key=order) for group_id, options in groups.items()}
    first_slots = sorted((options[0] for options in groups.values()), key=order)

    def available(row, taken):
        return not conflict(programs[row["program_id"]], taken, tuners, channels)

    def rank(row):
        return row.get("preference", {}).get("rank", 3)

    def fits(row, taken, chosen):
        return (reason is None or reason(row, chosen) is None) and available(row, taken)

    def allocate(options_per_group):
        chosen = []
        taken = list(occupied)
        for options in options_per_group:
            choice = next((row for row in options if fits(row, taken, chosen)), None)
            if choice is not None:
                chosen.append(choice)
                taken.append(programs[choice["program_id"]])
        return chosen

    before = allocate(([row] for row in first_slots))
    possible = {group_id: [row for row in options if fits(row, occupied, [])]
                for group_id, options in groups.items()}
    prioritized = sorted((options for options in possible.values() if options),
                         key=lambda options: (min(map(rank, options)), len(options), order(options[0])))
    after = allocate(prioritized)
    # Retain the baseline allocation if its feasible coverage is greater.
    def score(selected):
        totals = coverage(selected)
        return (totals["episode_estimate"], totals["identified_episodes"],
                tuple(sum(rank(row) == priority for row in selected) for priority in range(-1, 5)),
                totals["groups"])

    strategy = "scarcity_then_next_feasible"
    if score(after) < score(before):
        after, strategy = before, "chronological_baseline_retained"
    # Try moving one allocation to an alternate to make room for an unallocated group.
    # Bound the search; the best complete feasible baseline is always retained.
    if len(prioritized) <= 40 and sum(map(len, prioritized)) <= 100:
        chosen_ids = {row["episode_group"] for row in after}
        for options in prioritized:
            if options[0]["episode_group"] in chosen_ids:
                continue
            if len(after) >= len(prioritized):
                break
            for previous in after:
                remaining = [row for row in after if row is not previous]
                candidates = allocate([[row] for row in remaining] + [
                    options, possible[previous["episode_group"]]])
                if len(candidates) == len(after) + 1 and score(candidates) > score(after):
                    after, strategy = candidates, "alternate_reallocation"
                    chosen_ids.add(options[0]["episode_group"])
                    break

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
            why = None
            if state == "unallocated":
                why = (reason(row, after) if reason else None) or "tuner_or_schedule_conflict"
                held[row["program_id"]] = why
            row["simulation"] = {"state": state, "selected_program_id": chosen_id, "reason": why,
                                 "available_against_existing": row in possible[row["episode_group"]]}

    fallback = {}
    if eligible is not None:
        for row in after:
            remaining = [item for item in after if item is not row]
            fixed = occupied + [programs[item["program_id"]] for item in remaining]
            fallback[row["program_id"]] = [
                alternative["program_id"] for alternative in possible[row["episode_group"]]
                if alternative is not row and fits(alternative, fixed, remaining)
            ]
    return {
        "status": "dry_run", "fallback": fallback, "strategy": strategy, "demand": demand, "held": held,
        "contentions": contentions(groups, after, programs, occupied, tuners, channels, rank, order),
        "selected": [row["program_id"] for row in sorted(after, key=lambda row: (
            rank(row), len(possible[row["episode_group"]]), order(row)))],
        "existing_occupied_slots": len(occupied),
        "before": {"proposal_conflicts": before_conflicts, "unallocated": len(groups) - len(before), **coverage(before)},
        "after": {"proposal_conflicts": after_conflicts, "unallocated": len(groups) - len(after), **coverage(after)},
        "selected_alternatives": sum(row != groups[group_id][0]["program_id"] for group_id, row in selected.items()),
    }

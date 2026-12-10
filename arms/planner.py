"""Describe possible recordings and contention without creating reservations."""
import re
from collections import Counter, defaultdict
from dataclasses import asdict

from .channels import broadcast_access
from .identity import identify, key, same_episode, work_id
from .sources import jst


def interval(row):
    return row["startAt"], row["endAt"]


def duration(row):
    start, end = interval(row)
    return end - start


def overlap(a, b):
    return a["startAt"] < b["endAt"] and b["startAt"] < a["endAt"]


def same_broadcast(program, record):
    return (program["id"] == record.get("programId") and program["channelId"] == record.get("channelId")
            and abs(program["startAt"] - (record.get("startAt") or 0)) <= 120000
            and abs(program["endAt"] - (record.get("endAt") or 0)) <= 120000
            and key(program.get("name")) == key(record.get("name")))


def record_status(record, linked):
    if record.get("isRecording"):
        return "recording"
    drop = record.get("dropLogFile") or record.get("dropLog") or {}
    if any(drop.get(field, 0) for field in ("dropCnt", "errorCnt", "scramblingCnt")):
        return "failed"
    if not linked:
        return "unverified"
    return "encoding" if record.get("isEncoding") else "recorded"


def enrich_inventory(records, assets, calendar, channels):
    asset_links = defaultdict(list)
    for asset in assets:
        if asset.get("name"):
            identity, _, evidence = identify(asset, asset.get("station", ""), calendar)
            asset["identity"] = asdict(identity)
            asset["classification"] = "identified" if identity.tid and identity.episode else "unclassified"
            asset["evidence"] = evidence
        else:
            asset["classification"] = "unclassified"
        for recorded_id in asset.get("recorded_ids", []):
            asset_links[recorded_id].append(asset)
    for record in records:
        linked = asset_links[record["id"]]
        identity, classification, evidence = identify(record, channels.get(record.get("channelId"), {}).get("name", ""), calendar)
        record.update(channel=channels.get(record.get("channelId"), {}).get("name"), identity=asdict(identity), evidence=evidence, status=record_status(record, linked),
                      file_paths=[asset["path"] for asset in linked], _identity=identity, classification=classification)
        for asset in linked:
            asset.update(identity=asdict(identity), evidence=evidence)
            if identity.tid and identity.episode or identity.episode and identity.subtitle:
                asset["classification"] = "identified"


def fits(types, tuners):
    if len(types) > len(tuners):
        return False
    if not types:
        return True
    kind, *rest = types
    return any(kind in tuner and fits(rest, tuners[:index] + tuners[index + 1:])
               for index, tuner in enumerate(tuners))


def conflict(program, others, tuners, channels):
    def channel_type(row):
        return channels.get(row["channelId"], {}).get("channelType")

    target = channel_type(program)
    if not target:
        return {"kind": "unknown_channel", "at": jst(program["startAt"]).isoformat()}
    # Overload in a disjoint tuner pool cannot interfere with this broadcast.
    pool = {target}
    while True:
        shared = pool.union(*(tuner for tuner in tuners if pool.intersection(tuner)))
        if shared == pool:
            break
        pool = shared
    related = [row for row in others if overlap(program, row) and channel_type(row) in pool | {None}]
    checkpoints = {program["startAt"], *(row["startAt"] for row in related if row["startAt"] > program["startAt"])}
    for time in sorted(checkpoints):
        active = [row for row in related if row["startAt"] <= time < row["endAt"]]
        types = [target, *(channel_type(row) for row in active)]
        if not all(types):
            return {"kind": "unknown_channel", "at": jst(time).isoformat()}
        if not fits(types, tuners):
            return {"kind": "tuner_capacity", "at": jst(time).isoformat(),
                    "types": dict(Counter(types)), "overlaps": [row["id"] for row in active]}
    return None


def occupied_slots(records, reserves):
    active = [row for row in reserves if not any(row.get(flag) for flag in ("isSkip", "isConflict", "isOverlap"))]
    active.extend(record for record in records if record.get("isRecording")
                  and not any(same_broadcast(record | {"id": record.get("programId")}, reserve) for reserve in active))
    return active


def assess(programs, records, assets, reserves, calendar, channels, tuners, now, channel_status=None):
    from .policy import OVERRIDE_RANK, conflict_overrides, decision as operator_decision, episode_key
    from .preferences import RANK, resolution

    policy = getattr(calendar, "policy", None)
    overrides = conflict_overrides(policy)
    rows, future_anime = [], []
    schedules = {row["id"]: row for row in programs}
    active = occupied_slots(records, reserves)
    held = [record for record in records if record["status"] in {"recorded", "recording", "encoding"}]
    failed = [record for record in records if record["status"] == "failed"]
    reservation_episodes = []
    for reserve in active:
        scheduled = schedules.get(reserve.get("programId"))
        if scheduled and same_broadcast(scheduled, reserve):
            station = channels[scheduled["channelId"]]["name"]
            reserved_identity, _, _ = identify(scheduled, station, calendar)
            reservation_episodes.append((reserve, reserved_identity))
    verified_archives = [asset for asset in assets if asset.get("archive_metadata_valid")
                         and asset.get("startAt") and asset.get("endAt") and asset["endAt"] > asset["startAt"]]
    for program in sorted(schedules.values(), key=lambda row: (row["startAt"], row["id"])):
        channel = channels[program["channelId"]]
        identity, classification, evidence = identify(program, channel["name"], calendar)
        assessment = {
            "program_id": program["id"], "name": program["name"], "channel": channel["name"],
            "channel_type": channel["channelType"], "channel_id": program["channelId"],
            "start_at": jst(program["startAt"]).isoformat(), "end_at": jst(program["endAt"]).isoformat(),
            "is_free": program.get("isFree"), "classification": classification, "identity": asdict(identity),
            "evidence": evidence, "work_id": work_id(identity), "decision": classification,
        }
        assessment["explicit_premiere"] = (program.get("isNew") is True or bool(
            re.search(r"(?:\[新\]|【新】|［新］)", program["name"])))
        if channel_status is not None:
            assessment["access"] = broadcast_access(program, channel_status[program["channelId"]])
        rows.append(assessment)
        if classification not in {"anime", "unknown"}:
            continue
        if program["startAt"] <= now:
            assessment["decision"] = "started_or_past"
            continue
        if policy:
            explicit = policy["episodes"].get(episode_key(work_id(identity), identity.season, identity.episode))
            preference, why = resolution(policy, identity, explicit)
            assessment["preference"] = {"value": preference, "reason": why, "rank": RANK.get(preference, 5)}
            # A saved answer to a Discord conflict question outranks every ordinary preference.
            if overrides.get(program["id"]) == "priority":
                assessment["preference"] = {"value": "priority", "reason": "conflict_choice_priority",
                                            "rank": OVERRIDE_RANK}
                evidence.append("conflict_choice_priority")
        if overrides.get(program["id"]) == "alternate":
            assessment["decision"] = "operator_excluded"
            evidence.append("conflict_choice_alternate")
            continue
        if policy and (reason := operator_decision(policy, program, identity, channel["channelType"])):
            assessment["decision"] = "operator_review" if reason == "episode_number_review" else "operator_excluded"
            evidence.append(reason)
            continue
        future_anime.append((program, identity, assessment))
        if assessment.get("access", {}).get("evidence", [None])[-1] == "subscription_unconfirmed":
            evidence.append("subscription_or_decryption_unverified")
        failed_ids = [record["id"] for record in failed
                      if same_broadcast(program, record)
                      or same_episode(identity, record["_identity"], duration(program), duration(record))]
        if failed_ids:
            assessment["failed_recording_ids"] = failed_ids
            evidence.append("failed_recording_retry_candidate")
        for record in held:
            if same_broadcast(program, record) or same_episode(identity, record["_identity"], duration(program), duration(record)):
                assessment.update(decision=record["status"], recorded_id=record["id"])
                evidence.append("existing_recording")
                break
        else:
            for asset in verified_archives:
                archive_identity, _, _ = identify(asset, asset.get("station", ""), calendar)
                if same_episode(identity, archive_identity, duration(program), duration(asset)):
                    assessment.update(decision="collected", file_path=asset["path"])
                    evidence.append("permanent_archive_metadata_and_size")
                    break
            else:
                for reserve in active:
                    if same_broadcast(program, reserve):
                        assessment.update(decision="reserved", reserve_id=reserve["id"])
                        evidence.append("same_broadcast_already_reserved")
                        break
                else:
                    assessment["decision"] = "candidate"
                    # Keep other airings available if the existing reservation fails.
                    for reserve, reserved_identity in reservation_episodes:
                        if same_episode(identity, reserved_identity, duration(program), duration(reserve)):
                            assessment.update(decision="reserved", reserve_id=reserve["id"], fallback=True)
                            evidence.append("episode_already_reserved_elsewhere")
                            break
    groupable = defaultdict(list)
    for program, identity, row in future_anime:
        if row["decision"] != "candidate":
            continue
        matching = [group for group in groupable[tuple(sorted(identity.episodes))]
                    if all(same_episode(identity, other_id, duration(program), duration(other_program))
                           for other_program, other_id, _ in group)]
        if len(matching) == 1:
            matching[0].append((program, identity, row))
        else:
            groupable[tuple(sorted(identity.episodes))].append([(program, identity, row)])

    primary = []
    for groups in groupable.values():
        for group in groups:
            eligible = []
            group_id = group[0][0]["id"]
            for program, identity, row in group:
                row["episode_group"] = group_id
                status = row.get("access", {}).get("eligibility", "eligible")
                if status == "eligible":
                    row["conflict_with_existing"] = conflict(program, active, tuners, channels) if tuners is not None else None
                    eligible.append((program, row))
                else:
                    row["decision"] = {"review": "access_review", "excluded": "channel_excluded"}[status]
            if not eligible:
                continue
            eligible.sort(key=lambda item: (bool(item[1]["conflict_with_existing"]), item[0].get("isFree") is False,
                                            item[0]["startAt"], item[0]["id"]))
            program, selected = eligible[0]
            selected["alternatives"] = [row["program_id"] for _, _, row in group if row is not selected]
            primary.append((program, selected))
            for _, row in eligible[1:]:
                row["decision"] = "alternative"
            for _, _, row in group:
                if row is not selected:
                    row["primary_id"] = selected["program_id"]
                    row["evidence"].append("equivalent_episode_candidate")
    proposals = [program for program, _ in primary]
    if tuners is not None:
        for program, row in primary:
            row["conflict_if_all_selected"] = conflict(
                program, active + [other for other in proposals if other["id"] != program["id"]], tuners, channels
            )
    return rows

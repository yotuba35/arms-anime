"""Observed channel availability, operator settings and per-broadcast access."""
import re
from collections import Counter, defaultdict

from .identity import normalize

RECEPTION = ("auto", "available", "unavailable", "unknown")
SUBSCRIPTION = ("unknown", "subscribed", "unsubscribed")
FREE_MARK = re.compile(r"\[(?:無|無料)\]|【(?:無料|無料放送|無料開放)】|無料開放(?:デー|枠|放送)")


def inventory(epg_channels, mirakurun_services, programs, tuners, policies):
    mirakurun = {service["id"]: service for service in mirakurun_services}
    flags = defaultdict(Counter)
    for program in programs:
        flags[program["channelId"]][program.get("isFree")] += 1
    supported = set().union(*tuners) if tuners is not None else None
    result = {}
    for channel_id in sorted(epg_channels.keys() | mirakurun.keys()):
        epg = epg_channels.get(channel_id, {})
        service = mirakurun.get(channel_id, {})
        mirror = service.get("channel") or {}
        chan_type = epg.get("channelType") or mirror.get("type")
        policy = policies.get(channel_id, {})
        counts = flags[channel_id]
        reason = []
        in_scope = chan_type in {"GR", "BS", "CS"}
        identifiers_agree = bool(epg and service and epg.get("serviceId") == service.get("serviceId")
                                 and epg.get("networkId") == service.get("networkId")
                                 and chan_type == mirror.get("type")
                                 and str(epg.get("channel")) == str(mirror.get("channel")))
        if policy.get("reception", "auto") != "auto":
            reception = policy["reception"]
            reason.append("operator_reception")
        elif identifiers_agree and service.get("epgReady") is True and counts and supported is not None and chan_type in supported:
            reception = "available"
            reason.append("matching_epg_service_ready_and_tuner_supported")
        else:
            reception = "unknown"
        if counts and not identifiers_agree:
            reason.append("service_missing_or_identifiers_differ")
        if not epg:
            reason.append("not_in_epgstation")
        if not service:
            reason.append("not_in_mirakurun")
        if service.get("epgReady") is not True:
            reason.append("mirakurun_epg_not_ready")
        if not counts:
            reason.append("no_epg_programs")
        if supported is None or chan_type not in supported:
            reason.append("tuner_support_unverified_or_unavailable")
        if not in_scope:
            reason.append("out_of_scope_channel_type")

        subscription = policy.get("subscription", "unknown")
        reason.append("operator_subscription" if subscription != "unknown" else "subscription_unconfirmed")
        if policy.get("excluded"):
            reason.append("operator_excluded")
        result[channel_id] = {
            "id": channel_id, "name": epg.get("name") or service.get("name"),
            "type": chan_type, "physical_channel": epg.get("channel") or mirror.get("channel"),
            "in_epgstation": bool(epg), "in_mirakurun": bool(service), "epg_ready": service.get("epgReady"),
            "in_scope": in_scope, "reception": reception, "subscription": subscription,
            "excluded": policy.get("excluded", False), "viewing": policy.get("viewing", "unknown"), "policy": policy,
            "observed_free": counts[True], "observed_paid": counts[False], "observed_unknown": counts[None],
            "evidence": reason,
        }
    return result


def broadcast_access(program, channel):
    is_free = program.get("isFree")
    free_mark = bool(FREE_MARK.search(normalize(program.get("name"))))
    if is_free is True and (free_mark or channel["observed_paid"]):
        access = "free_opening"
        reason = "epg_free_flag_and_opening_mark" if free_mark else "epg_free_flag_on_mixed_service"
    elif is_free is True:
        access, reason = "free", "epg_free_flag"
    elif is_free is False and free_mark:
        access, reason = "unknown", "epg_flag_conflicts_with_opening_mark"
    elif is_free is False:
        access, reason = "paid", "epg_paid_flag"
    else:
        access, reason = "unknown", "epg_access_flag_missing"

    if channel["excluded"] or not channel["in_scope"]:
        status, gate = "excluded", "channel_excluded"
    elif channel["reception"] == "unavailable":
        status, gate = "excluded", "reception_unavailable"
    elif channel["reception"] != "available":
        status, gate = "review", "reception_unconfirmed"
    elif access == "unknown":
        status, gate = "review", "broadcast_access_unconfirmed"
    elif access == "paid" and channel["subscription"] != "subscribed":
        status = "review" if channel["subscription"] == "unknown" else "excluded"
        gate = "subscription_unconfirmed" if status == "review" else "operator_unsubscribed"
    else:
        status, gate = "eligible", "operator_subscribed" if access == "paid" else "free_access"
    return {"type": access, "eligibility": status, "evidence": [reason, gate]}

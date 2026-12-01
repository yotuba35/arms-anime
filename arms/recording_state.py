"""Separate recording quality from the state of the optional encode step."""

QUALITY_FAILURES = {"failed", "corrupt"}

RECORDING = {
    "submitting": "uncollected", "rejected": "uncollected", "cancelled": "uncollected",
    "reserved": "reserved", "recording": "recording", "completed": "success",
    "failed": "review", "waiting_rerun": "review",
}


def axes(entry):
    """Read either an updated ledger entry or an unreconciled legacy entry."""
    if "recording_state" not in entry:
        quality = "success" if entry.get("ts_integrity_verified") or entry.get("integrity_verified") else RECORDING.get(entry["state"], "review")
    else:
        quality = entry["recording_state"]
    return quality, entry.get("encoding_state", encoding_state(entry, entry.get("qnap_worker"), {}, False))


def encoding_state(entry, worker, record, mp4_verified):
    if mp4_verified:
        return "success"
    worker_state = (worker or {}).get("state")
    if worker_state in {"failed", "cancelled"}:
        return worker_state
    if record.get("isEncoding") or worker_state in {"working", "running", "encoding"}:
        return "running"
    if worker_state in {"queued", "waiting"}:
        return "queued"
    if "encode_profile" in entry and entry["encode_profile"] is None:
        return "not_applicable"
    return "not_started"


def retry_allowed(entry):
    return axes(entry)[0] in QUALITY_FAILURES

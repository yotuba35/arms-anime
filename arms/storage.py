"""Fail-closed NFS and media checks for the reservation loop."""
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

GIB = 1024 ** 3


def estimate(start, end):
    # 25 Mb/s TS plus margin for encoding output and workspace.
    ts_bytes = math.ceil((max(0, end - start) / 1000 + 120) * 25_000_000 / 8)
    return {"ts_bytes": ts_bytes, "workspace_and_output_bytes": math.ceil(ts_bytes * 1.5),
            "required_bytes": math.ceil(ts_bytes * 2.5)}


def mount_for(path, lines):
    value = str(Path(path).absolute())
    matches = []
    for line in lines:
        left, _, right = line.partition(" - ")
        fields, filesystem = left.split(), right.split()
        if len(fields) < 6 or len(filesystem) < 2:
            continue
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        if value == mount or value.startswith(mount.rstrip("/") + "/"):
            matches.append((len(mount), mount, filesystem[0], filesystem[1]))
    return max(reversed(matches), key=lambda row: row[0])[1:] if matches else None


def child_json(commands, timeout):
    # A stalled hard-mounted NFS process may remain in kernel I/O even after SIGKILL.
    process = None
    try:
        process = subprocess.Popen(commands, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        output, _ = process.communicate(timeout=timeout)
        return json.loads(output) if process.returncode == 0 else None
    except subprocess.TimeoutExpired:
        process.kill()
        process.stdout.close()
        return None
    except (OSError, ValueError):
        return None


def check(path, minimum, export=None, percent=0):
    mount = mount_for(path, Path("/proc/self/mountinfo").read_text().splitlines())
    if not mount or mount[0] != str(Path(path).absolute()) or mount[1] not in {"nfs", "nfs4"} or (export and not mount[2].endswith(":" + export)):
        return {"ok": False, "reason": "expected_nfs_not_mounted", "minimum_free_bytes": minimum}
    answer = child_json([sys.executable, "-c",
                         "import json, os, sys; p=sys.argv[1]; os.stat(p); s=os.statvfs(p); "
                         "print(json.dumps([s.f_bavail*s.f_frsize,s.f_blocks*s.f_frsize]))", str(path)], 8)
    if (not isinstance(answer, list) or len(answer) != 2
            or any(type(value) is not int or value < 0 for value in answer)):
        return {"ok": False, "reason": "nas_probe_failed", "minimum_free_bytes": minimum}
    free, total = answer
    minimum = max(minimum, (total * percent + 99) // 100)
    return {"ok": free >= minimum, "reason": "ok" if free >= minimum else "insufficient_free_space",
            "minimum_free_bytes": minimum, "free_bytes": free, "total_bytes": total, "filesystem": mount[1]}


def has_capacity(state, required):
    return state["ok"] and state["free_bytes"] - state["minimum_free_bytes"] >= required


def media_details(root, asset):
    path = Path(root) / asset["path"]
    output = child_json([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-show_entries", "format=format_name,duration,size:stream=codec_type",
        "-of", "json", str(path),
    ], 20)
    if not isinstance(output, dict):
        return None
    try:
        info = output["format"]
        return {"formats": info["format_name"].split(","), "bytes": int(info["size"]),
                "seconds": float(info["duration"]),
                "streams": sorted({kind for stream in output["streams"] if (kind := stream.get("codec_type"))})}
    except (KeyError, ValueError, TypeError):
        return None


def probe_media(root, asset, duration, form):
    info = media_details(root, asset)
    return bool(info and form in info["formats"] and info["bytes"] == asset["size"]
                and info["seconds"] >= duration * 0.95
                and {"video", "audio"} <= set(info["streams"]))


def trend(db, runtime, state, now, projected):
    """Observed used bytes, sampled once per JST day. Mount failures never become samples."""
    from .safety import jst_date, limits, storage_floor
    total, free = state.get("total_bytes"), state.get("free_bytes")
    if not runtime.nas or type(total) is not int or type(free) is not int or not (0 <= free <= total):
        return {}
    date = jst_date(now)
    with db:
        db.execute("INSERT INTO storage_samples VALUES (?,?,?,?) ON CONFLICT(day) DO UPDATE SET "
                   "total=excluded.total,used=excluded.used,observed=excluded.observed", (date,total,total - free,now))
    samples = db.execute("SELECT used,observed FROM storage_samples WHERE total=? ORDER BY day DESC LIMIT 8", (total,)).fetchall()
    result = {}
    if len(samples) >= 2:
        result["storage_daily_growth_bytes"] = samples[0][0] - samples[1][0]
    if len(samples) < 7:
        return result
    used, newest = samples[0]
    previous, oldest = samples[-1]
    if used <= previous or newest - oldest < 5 * 86400_000:
        return result
    floor = max(runtime.minimum, storage_floor(limits(), total))
    result["storage_forecast_days"] = round(max(0, free - projected - floor) * (newest - oldest)
                                            / ((used - previous) * 86400_000), 1)
    return result

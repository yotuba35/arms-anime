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


def check(path, minimum, export=None):
    mount = mount_for(path, Path("/proc/self/mountinfo").read_text().splitlines())
    if not mount or mount[0] != str(Path(path).absolute()) or mount[1] not in {"nfs", "nfs4"} or (export and not mount[2].endswith(":" + export)):
        return {"ok": False, "reason": "expected_nfs_not_mounted", "minimum_free_bytes": minimum}
    answer = child_json([sys.executable, "-c",
                         "import json, os, sys; p=sys.argv[1]; os.stat(p); s=os.statvfs(p); "
                         "print(json.dumps(s.f_bavail*s.f_frsize))", str(path)], 8)
    if not isinstance(answer, int) or answer < 0:
        return {"ok": False, "reason": "nas_probe_failed", "minimum_free_bytes": minimum}
    return {"ok": answer >= minimum, "reason": "ok" if answer >= minimum else "insufficient_free_space",
            "minimum_free_bytes": minimum, "free_bytes": answer, "filesystem": mount[1]}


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

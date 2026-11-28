"""Metadata-only inspection of the normal QNAP recording and permanent archive trees."""
import json
import os
import re
from datetime import datetime
from pathlib import Path, PurePosixPath

from .sources import JST

VIDEO_SUFFIXES = {".ts", ".m2ts", ".mp4", ".mkv", ".m4v", ".webm", ".avi", ".mov", ".mpg"}
FILENAME = re.compile(r"^(\d{4}年\d{2}月\d{2}日\d{2}時\d{2}分\d{2}秒)-(.*)$")


def file_identity(stat):
    return f"{stat.st_dev}:{stat.st_ino}" if stat.st_ino else ""


def timestamp(value):
    if isinstance(value, (int, float)):
        return int(value if value > 100000000000 else value * 1000)
    if isinstance(value, str):
        try:
            if value.isdecimal():
                return timestamp(int(value))
            dt = datetime.fromisoformat(value)
            return int((dt if dt.tzinfo else dt.replace(tzinfo=JST)).timestamp() * 1000)
        except (ValueError, OverflowError):
            pass
    return None


def file_metadata(path, archive, size):
    if archive and path.name == "video.mp4":
        sidecar = path.with_name("metadata.json")
        try:
            if not sidecar.is_symlink() and sidecar.stat().st_size <= 1024 * 1024:
                raw = json.loads(sidecar.read_text(encoding="utf-8"))
                info = raw["programme"]
                return dict(name=info["title"], description=info.get("description", ""),
                            startAt=timestamp(info.get("startAt")), endAt=timestamp(info.get("endAt")),
                            station=info.get("channel", ""), recorded_id=raw.get("recordedId"),
                            archive_metadata_valid=raw.get("bytes") == size and bool(raw.get("outputSha256")))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    match = FILENAME.match(path.stem)
    if match:
        try:
            start = datetime.strptime(match[1], "%Y年%m月%d日%H時%M分%S秒").replace(tzinfo=JST)
        except ValueError:
            return {}
        return dict(name=match[2], startAt=int(start.timestamp() * 1000))
    return {}


def scan_nas(root):
    assets, warnings, ignored = [], [], []
    try:
        entries = list(root.iterdir())
    except OSError as exc:
        return assets, [f"NAS: {type(exc).__name__}"], ignored
    if not entries:
        warnings.append("NAS root is empty; verify the mount")
    for entry in entries:
        archive = entry.name == ".permanent-tv"
        if entry.is_symlink():
            continue
        if (entry.name.startswith(".") and not archive):
            if entry.is_dir():
                ignored.append(entry.name)
            continue

        def walk_error(exc):
            warnings.append(f"NAS traversal: {type(exc).__name__}")

        paths = (Path(directory) / name
                 for directory, folders, names in os.walk(entry, onerror=walk_error)
                 for name in names if not name.startswith(".")) if entry.is_dir() else [entry]
        for path in paths:
            if path.suffix.lower() not in VIDEO_SUFFIXES:
                continue
            if archive and any(part.startswith(".") for part in path.relative_to(entry).parts):
                continue
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                stat = path.stat()
            except OSError as exc:
                warnings.append(f"NAS file: {type(exc).__name__}")
                continue
            assets.append({"path": path.relative_to(root).as_posix(), "size": stat.st_size,
                           "inode": file_identity(stat), "mtime_ns": stat.st_mtime_ns, "archive": archive,
                           "media_kind": "permanent_archive" if archive else "unverified_video",
                           **file_metadata(path, archive, stat.st_size)})
    return sorted(assets, key=lambda row: row["path"]), warnings, sorted(ignored)


def link_recordings(assets, records):
    by_path = {asset["path"]: asset for asset in assets}
    for record in records:
        for video in record.get("videoFiles", []):
            name = video.get("filename")
            if not name:
                continue
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts:
                continue
            # EPGStation 2.10 may expose only the basename. Require a unique size match.
            choices = [by_path.get(path.as_posix())] if len(path.parts) > 1 else [
                asset for asset in assets if not asset["archive"] and PurePosixPath(asset["path"]).name == name
            ]
            matches = [asset for asset in choices if asset and asset["size"] > 0 and asset["size"] == video.get("size")]
            if len(matches) == 1:
                asset = matches[0]
                if video.get("type") in {"ts", "encoded"}:
                    asset["media_kind"] = "encoded" if video["type"] == "encoded" else "recording_ts"
                if "recorded_ids" not in asset:
                    asset["recorded_ids"] = []
                if record["id"] not in asset["recorded_ids"]:
                    asset["recorded_ids"].append(record["id"])

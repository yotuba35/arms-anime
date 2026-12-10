"""Publish read-only ARMs snapshots without running the recorder or scheduler."""
import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkdtemp, NamedTemporaryFile

from .config import setting

SIDECARS = ("phase2-trial-progress.json", "phase2-trial-rebroadcast-proof.json", "PHASE-2-TRIAL.md", "STOP_BOOKING")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path, value):
    with NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(value, file)
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(source, root):
    active = root / "current"
    previous = active.resolve() if active.is_symlink() else None
    candidate = Path(mkdtemp(prefix="generation-", dir=root))
    try:
        with closing(sqlite3.connect((source / "arm.sqlite").as_uri() + "?mode=ro", uri=True, timeout=4)) as original:
            original.execute("BEGIN")
            signature = [list(original.execute(sql).fetchone()) for sql in (
                "SELECT max(id), max(created) FROM dry_runs",
                "SELECT max(id), count(*) FROM arm_events",
                "SELECT max(trial) FROM arm_control",
                "SELECT max(revision) FROM admin_config",
                "SELECT count(*), group_concat(settings) FROM channel_policy",
            )]
            if previous and json.loads((previous / "replica.json").read_text())["signature"] == signature:
                os.link(previous / "arm.sqlite", candidate / "arm.sqlite")
            else:
                with closing(sqlite3.connect(candidate / "arm.sqlite")) as replica:
                    deadline = time.monotonic() + 30

                    def progress(status, remaining, total):
                        if time.monotonic() > deadline:
                            raise TimeoutError("SQLite backup exceeded its time limit")

                    original.backup(replica, pages=1024, progress=progress, sleep=0.1)
                    replica.execute("PRAGMA journal_mode=DELETE")
                    if replica.execute("PRAGMA quick_check").fetchone() != ("ok",):
                        raise ValueError("replica failed SQLite quick_check")
        for name in SIDECARS:
            try:
                data = (source / name).read_bytes()
            except FileNotFoundError:
                continue
            if name.endswith(".json"):
                json.loads(data)
            with (candidate / name).open("wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
        updated = timestamp()
        atomic_json(candidate / "replica.json", {"updated_at": updated, "signature": signature})
        sync_dir(candidate)
        temp_pointer = root / ".current-next"
        temp_pointer.unlink(missing_ok=True)
        temp_pointer.symlink_to(candidate.name)
        temp_pointer.replace(active)
        sync_dir(root)
        return updated
    finally:
        if not active.is_symlink() or active.resolve() != candidate:
            shutil.rmtree(candidate)


def refresh(source, root):
    try:
        updated = publish(source, root)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        atomic_json(root / "replica-status.json", {"ok": False, "attempted_at": timestamp(), "error": type(exc).__name__})
        return False
    atomic_json(root / "replica-status.json", {"ok": True, "attempted_at": updated})
    active = (root / "current").resolve()
    # Keep old paths available for requests which resolved an earlier generation.
    for generation in root.glob("generation-*"):
        if generation != active and time.time() - generation.stat().st_mtime > 900:
            shutil.rmtree(generation)
    return True


def main():
    os.umask(0o077)
    source = Path(setting("REPLICA_SOURCE", "/source")).resolve()
    root = Path(setting("REPLICA_ROOT", "/replica")).resolve()
    interval = max(15, int(setting("REPLICA_INTERVAL", "60")))
    while True:
        began = time.monotonic()
        print(json.dumps({"updated_at": timestamp(), "ok": refresh(source, root)}), flush=True)
        time.sleep(max(1, interval - (time.monotonic() - began)))


if __name__ == "__main__":
    main()

"""ARMs-owned SQLite inventory and atomic publication of Dry Run snapshots."""
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .preferences import SCHEMA as CATALOG_SCHEMA
from .notices import SCHEMA as NOTICES_SCHEMA
from .program_content import SCHEMA as PROGRAM_CONTENT_SCHEMA

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_config (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calendar_cache (
    key TEXT PRIMARY KEY, fetched REAL NOT NULL, items TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_access (
    id INTEGER PRIMARY KEY, attempted REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_policy (
    channel_id INTEGER PRIMARY KEY, settings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arm_attempts (
    token TEXT PRIMARY KEY, mode TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arm_events (
    id INTEGER PRIMARY KEY, token TEXT NOT NULL REFERENCES arm_attempts(token),
    created INTEGER NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arm_control (
    id INTEGER PRIMARY KEY CHECK (id=1), trial TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dry_runs (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_assessments (
    run_id INTEGER NOT NULL REFERENCES dry_runs(id) ON DELETE CASCADE,
    channel_id INTEGER NOT NULL, assessment TEXT NOT NULL, PRIMARY KEY(run_id, channel_id)
);
CREATE TABLE IF NOT EXISTS broadcasts (
    run_id INTEGER NOT NULL REFERENCES dry_runs(id) ON DELETE CASCADE,
    program_id INTEGER NOT NULL, assessment TEXT NOT NULL, PRIMARY KEY(run_id, program_id)
);
CREATE TABLE IF NOT EXISTS recording_history (
    recorded_id INTEGER PRIMARY KEY, last_run INTEGER NOT NULL, metadata TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_inventory (
    path TEXT PRIMARY KEY, last_run INTEGER NOT NULL, metadata TEXT NOT NULL
);
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False)


@contextmanager
def connect(path, readonly=False):
    if readonly:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
    else:
        connection = sqlite3.connect(path, timeout=20)
    with closing(connection) as db:
        db.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript(SCHEMA)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript("BEGIN IMMEDIATE;\n" + CATALOG_SCHEMA + "\nPRAGMA user_version=1; COMMIT;")
            if version < 2:
                db.executescript("BEGIN IMMEDIATE;\n" + NOTICES_SCHEMA + "\nPRAGMA user_version=2; COMMIT;")
            if version < 3:
                db.executescript("BEGIN IMMEDIATE; CREATE TABLE IF NOT EXISTS storage_samples ("
                                 "day TEXT PRIMARY KEY,total INTEGER NOT NULL,used INTEGER NOT NULL,observed INTEGER NOT NULL);"
                                 "PRAGMA user_version=3; COMMIT;")
            if version < 4:
                db.executescript("BEGIN IMMEDIATE; CREATE TABLE IF NOT EXISTS notification_destinations ("
                                 "id TEXT PRIMARY KEY REFERENCES notification_outbox(id),"
                                 "guild TEXT NOT NULL, channel TEXT NOT NULL);"
                                 "PRAGMA user_version=4; COMMIT;")
            if version < 5:
                db.executescript("BEGIN IMMEDIATE;\n" + PROGRAM_CONTENT_SCHEMA + "\nPRAGMA user_version=5; COMMIT;")
        yield db


def publish(db, report, broadcasts, records, assets, channels=()):
    with db:
        run = db.execute("INSERT INTO dry_runs(created,report) VALUES (?,?)",
                         (report["generated_at"], encode(report))).lastrowid
        db.executemany("INSERT INTO broadcasts VALUES (?,?,?)",
                       [(run, row["program_id"], encode(row)) for row in broadcasts])
        db.executemany("INSERT INTO channel_assessments VALUES (?,?,?)",
                       [(run, row["id"], encode(row)) for row in channels])
        for table, column, key, rows in (("recording_history", "recorded_id", "id", records),
                                         ("file_inventory", "path", "path", assets)):
            db.executemany(
                f"INSERT INTO {table} VALUES (?,?,?) ON CONFLICT({column}) "
                "DO UPDATE SET last_run=excluded.last_run, metadata=excluded.metadata",
                [(row[key], run, encode(row)) for row in rows],
            )
        db.execute("DELETE FROM dry_runs WHERE id NOT IN (SELECT id FROM dry_runs ORDER BY id DESC LIMIT 12)")
    return run


def latest(path, details=False):
    with connect(path, readonly=True) as db, db:
        db.execute("BEGIN")
        current = db.execute("SELECT id, report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone()
        if current is None:
            return None
        run, report = current
        result = {"run_id": run, **json.loads(report)}
        if details:
            if result.get("phase") in {"1.1", "2"}:
                result["channel_inventory"] = read_channel_assessments(db, run)
            result["broadcasts"] = [json.loads(row[0]) for row in db.execute(
                "SELECT assessment FROM broadcasts WHERE run_id=? ORDER BY program_id", (run,)
            )]
            for key, table in (("recordings", "recording_history"), ("files", "file_inventory")):
                result[key] = [{"seen_in_latest_run": last_run == run, **json.loads(metadata)}
                               for last_run, metadata in db.execute(f"SELECT last_run, metadata FROM {table}")]
        return result


def copy_database(source, target):
    target = Path(target)
    with connect(Path(source), readonly=True) as src:
        # Exclusive creation protects an existing backup or database from replacement.
        with target.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
                if dst.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError("SQLite integrity check failed")
        except BaseException:
            target.unlink(missing_ok=True)
            raise


def channel_policies(db):
    return {channel_id: json.loads(settings) for channel_id, settings in
            db.execute("SELECT channel_id, settings FROM channel_policy")}


def save_channel_policy(db, channel_id, settings):
    with db:
        db.execute("INSERT INTO channel_policy VALUES (?,?) ON CONFLICT(channel_id) "
                   "DO UPDATE SET settings=excluded.settings", (channel_id, encode(settings)))


def read_channel_assessments(db, run):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT assessment FROM channel_assessments WHERE run_id=? ORDER BY channel_id", (run,)
    )]


def latest_channels(path):
    with connect(path, readonly=True) as db, db:
        db.execute("BEGIN")
        current = db.execute("SELECT id, report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone()
        if current is None or json.loads(current[1]).get("phase") not in {"1.1", "2"}:
            return []
        return read_channel_assessments(db, current[0])

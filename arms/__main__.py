import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from .config import VERSION, setting
from .booking import entries, events
from .channels import RECEPTION, SUBSCRIPTION
from .operation import MODES, Runtime, approve, cancel_future, event, get_approval, stop
from .service import DEFAULT_EPG, change_channel, data_dir, scan, scan_lock
from .sources import Epg, JST, SourceError
from .store import connect, copy_database, encode, latest, latest_channels


def arguments():
    parser = argparse.ArgumentParser(prog="arms")
    parser.add_argument("--version", action="version", version=f"ARMs {VERSION}")
    sub = parser.add_subparsers(dest="command")
    for name in ("scan", "daemon"):
        scan_args = sub.add_parser(name)
        scan_args.add_argument("--no-calendar", action="store_true", default=setting("CALENDAR_ENABLED", "1") == "0")
        scan_args.add_argument("--mode", choices=MODES, default="dry-run")
        if name == "daemon":
            scan_args.add_argument("--interval", default=setting("SCAN_INTERVAL", "900"), type=int)
    report_args = sub.add_parser("report", help="Read the latest completed scan")
    report_args.add_argument("--details", action="store_true")
    backup_args = sub.add_parser("backup", help="Copy the ARMs database to a new path")
    backup_args.add_argument("target")
    metadata = sub.add_parser("metadata", help="Link one catalog edition to a verified Wikidata item")
    metadata.add_argument("work")
    metadata.add_argument("wikidata")
    metadata.add_argument("year", type=int)
    metadata.add_argument("--refresh", action="store_true")
    sub.add_parser("channels", help="Read channel observations from the latest scan")
    channel = sub.add_parser("set-channel", help="Back up and change an ARMs-only channel setting")
    channel.add_argument("id", type=int)
    channel.add_argument("--reception", choices=RECEPTION)
    channel.add_argument("--subscription", choices=SUBSCRIPTION)
    channel.add_argument("--exclude", choices=("yes", "no"))
    channel.add_argument("--reason", required=True)
    for command, help_text in (("serve", "Show the read-only recording dashboard"),
                               ("manage", "Run the authenticated recorder management engine"),
                               ("demo", "Show the dashboard with temporary fictional data")):
        web = sub.add_parser(command, help=help_text)
        web.add_argument("--host", default="127.0.0.1")
        web.add_argument("--port", default=8080, type=int)
    migrate = sub.add_parser("migrate-legacy", help="Copy an ARM database into a new, stopped ARMs data directory")
    migrate.add_argument("source", type=Path)
    sub.add_parser("watch-trial", help="Monitor the approved Trial and publish its final report")
    approval = sub.add_parser("approve-trial", help="Record explicit approval of an exact Dry Run plan")
    approval.add_argument("run_id", type=int)
    approval.add_argument("fingerprint")
    sub.add_parser("stop-booking", help="Inhibit new ARMs reservations immediately")
    resume = sub.add_parser("resume-trial", help="Clear the ARMs stop marker for an approved Trial only")
    resume.add_argument("fingerprint")
    bookings = sub.add_parser("bookings", help="Read the ARMs-owned reservation ledger")
    bookings.add_argument("--events", action="store_true")
    cancel = sub.add_parser("cancel-booking", help="Cancel an owned future reservation while stopped")
    cancel.add_argument("reserve_id", type=int)
    return parser, parser.parse_args()


def daemon(args):
    if args.interval < 60:
        raise SourceError("interval must be at least 60 seconds")
    errors = 0
    while True:
        started = time.monotonic()
        try:
            result = scan(args.no_calendar, args.mode)
            event("scan_finished", run_id=result["run_id"], mode=args.mode, booking=result["booking"])
            errors = 0
            wait = max(0, args.interval - (time.monotonic() - started))
        except SourceError as exc:
            errors += 1
            wait = min(args.interval, 15 * 2 ** min(errors - 1, 8))
            event("scan_retry", mode=args.mode, reason=str(exc), wait_seconds=wait)
        time.sleep(wait)


def main():
    os.umask(0o077)
    parser, args = arguments()
    root = data_dir()
    db_path = root / "arm.sqlite"
    try:
        if args.command in {None, "scan"}:
            print(encode(scan(getattr(args, "no_calendar", setting("CALENDAR_ENABLED", "1") == "0"), getattr(args, "mode", "dry-run"))))
        elif args.command == "daemon":
            daemon(args)
        elif args.command == "report":
            print(encode(latest(db_path, args.details)))
        elif args.command == "backup":
            copy_database(db_path, args.target)
        elif args.command == "metadata":
            from .metadata import import_metadata
            print(encode(import_metadata(args.work, args.wikidata, args.year, args.refresh)))
        elif args.command == "channels":
            print(encode(latest_channels(db_path)))
        elif args.command == "set-channel":
            changes = {field: getattr(args, field) for field in ("reception", "subscription")
                       if getattr(args, field) is not None}
            if args.exclude is not None:
                changes["excluded"] = args.exclude == "yes"
            if not changes or not args.reason.strip():
                parser.error("set-channel requires at least one setting and a reason")
            print(encode(change_channel(args.id, changes, args.reason.strip())))
        elif args.command in {"serve", "manage", "demo"}:
            import uvicorn

            if args.command == "manage":
                from .admin_api import engine_lifespan
                from .api import app

                app.router.lifespan_context = engine_lifespan
                uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False)
            elif args.command == "serve":
                uvicorn.run("arms.api:app", host=args.host, port=args.port, proxy_headers=False)
            else:
                from .demo import seed

                with TemporaryDirectory(prefix="arms-demo-") as demo_root:
                    seed(Path(demo_root))
                    os.environ.update(ARMS_DATA=demo_root, ARMS_DEMO="1")
                    uvicorn.run("arms.api:app", host=args.host, port=args.port, proxy_headers=False)
        elif args.command == "migrate-legacy":
            with scan_lock(root):
                if db_path.exists():
                    raise SourceError("destination database already exists")
                stop(root)
                copy_database(args.source, db_path)
                try:
                    with connect(db_path) as db, db:
                        db.execute("DELETE FROM arm_control")
                except (sqlite3.Error, OSError):
                    for suffix in ("", "-wal", "-shm"):
                        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
                    raise
                print(encode({"database": str(db_path), "booking_stopped": True}))
        elif args.command == "watch-trial":
            from .watch import watch

            watch(max(60, int(setting("SCAN_INTERVAL", "900"))))
        elif args.command == "stop-booking":
            stop(root)
            event("booking_stop_set")
        elif args.command == "bookings":
            with connect(db_path, readonly=True) as db:
                print(encode({"attempts": entries(db), "events": events(db)} if args.events else entries(db)))
        elif args.command == "approve-trial":
            with scan_lock(root):
                timestamp = datetime.now(JST).strftime("%Y%m%dT%H%M%S%f")
                backup = root / f"pre-trial-approval-{timestamp}.sqlite"
                copy_database(db_path, backup)
                with connect(db_path) as db:
                    saved = approve(db, args.run_id, args.fingerprint)
                    print(encode({"run_id": saved["run_id"], "fingerprint": saved["digest"], "backup": str(backup)}))
        elif args.command == "resume-trial":
            with scan_lock(root), connect(db_path, readonly=True) as db:
                approved = get_approval(db)
                if not approved or approved["digest"] != args.fingerprint:
                    raise SourceError("matching approved Trial required")
                (root / "STOP_BOOKING").unlink(missing_ok=True)
                event("booking_stop_cleared_for_trial")
        elif args.command == "cancel-booking":
            with scan_lock(root), connect(db_path) as db, httpx.Client(timeout=12) as client:
                epg = Epg(client, setting("EPG_URL", DEFAULT_EPG), retries=2)
                print(encode(cancel_future(db, epg, Runtime(root), args.reserve_id)))
    except SourceError as exc:
        event("arm_error", reason=str(exc))
        return 1
    except (OSError, sqlite3.Error, ValueError) as exc:
        event("arms_error", reason=type(exc).__name__)
        return 1
    except KeyboardInterrupt:
        event("arm_interrupted")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

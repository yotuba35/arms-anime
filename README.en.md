![ARMs — Anime Recording & Media System](branding/banner.svg)

[日本語](README.md) · [Brand guide](BRAND.md) · [Release checklist](OSS-RELEASE-CHECKLIST.md)

**Less scheduling. More anime.**

**You can try the new v0.2.3 management UI in a separate test installation.** Try the fictional demo or start in Dry Run.

## About ARMs

ARMs is a personal hobby project born out of a desire to avoid missing anime episodes and recording duplicates.

I'm building the features I want, at my own pace. If you find it useful for your own recording setup, feel free to give it a try!

Bug reports, feature suggestions, and pull requests are welcome.

Anime Recording & Media System is a self-hosted recording manager for EPGStation and Mirakurun. It compares listings with your recording history and shows missing episodes, alternative broadcasts, and why a recording was marked as a duplicate.

## Available in this alpha

- EPG ingestion, episode identification, channel access policies, duplicate detection, and tuner conflict checks
- Optional Syoboi Calendar matching with an EPG-only fallback
- Read-only recording views and an authenticated five-screen management UI with light and dark themes
- Dry Run, explicitly approved Trial scheduling, and recording reconciliation. Booking writes are limited to EPGStation 2.10.0. Standard Compose runs Dry Run with Auto disabled.
- Optional read-only NFS inventory and compatible QNAP queue observation

## Try the fictional demo

```sh
docker build -t arms:0.3.2 .
docker run --rm -p 127.0.0.1:8212:8080 arms:0.3.2 demo --host 0.0.0.0
```

Open [http://127.0.0.1:8212](http://127.0.0.1:8212). The Japanese UI uses a temporary fictional database and needs no upstream services.

![ARMs desktop dashboard with fictional data](branding/demo-light.png)

[Mobile dark demo](branding/demo-dark.png)

## Connect to EPGStation

```sh
cp .env.example .env
# Set ARMS_EPG_URL and ARMS_MIRAKURUN_URL in .env.
docker compose up --build -d
docker compose logs scanner
docker compose exec scanner arms report
```

Use API base URLs that resolve from the containers. Join both ARMs services to the relevant shared Docker network if you use service names from another Compose project. For an API already reachable via the host gateway, use `host.docker.internal`. The dashboard listens on loopback and displays a read-only SQLite snapshot after the first successful scan. Allow access only from trusted clients because the UI displays recording metadata.

| Setting | Purpose |
| --- | --- |
| `ARMS_EPG_URL`, `ARMS_MIRAKURUN_URL` | API base URLs |
| `ARMS_SCAN_INTERVAL` | Scan interval in seconds, default 900, minimum 60 |
| `ARMS_CALENDAR_ENABLED` | Set to `0` to disable Syoboi Calendar |
| `ARMS_UI_PORT` | Loopback UI port, default 8212 |
| `ARMS_DATA` | CLI data directory, defaults to `data` on the host |
| `ARMS_STATION_IDS` | Optional JSON object mapping EPGStation channel IDs to Syoboi ChIDs |
| `ARMS_RECORDING_ROOT` | EPGStation recording destination name, CLI default `recorded` |

For optional NFS inventory, set `ARMS_STORAGE_PATH`, `ARMS_NAS_EXPORT`, and optionally `ARMS_MIN_FREE_GIB`, then start with `docker compose -f compose.yaml -f compose.storage.yaml up --build -d`. Set `ARMS_QNAP_ENABLED=1` for a compatible queue. Set `ARMS_ENCODE_PROFILE` to the name of a configured EPGStation encode profile to use it. ARMs retains the original TS.

## Migrate legacy ARM data

On Linux, install the CLI with `python3 -m venv .venv && .venv/bin/pip install .`. Use a dedicated virtual environment because the separate PyPI project named `arms` installs the same command. Start with a **SQLite backup** and use a separate destination.

```sh
export ARMS_DATA="$PWD/data"
.venv/bin/arms migrate-legacy /path/to/arm-backup.sqlite
.venv/bin/arms report
```

Migration preserves history, channel policies, and the booking ledger. It clears the legacy Trial approval, sets a booking stop marker, and refuses to overwrite a database. Move local settings to the corresponding `ARMS_…` variables. The CLI recognizes legacy keys when new keys are absent. Recreate custom encode and station mappings explicitly.

For Compose, build the scanner before the first startup. The container user needs read access to the backup.

```sh
docker compose build scanner
docker compose run --rm --no-deps \
  -v "$PWD/backups/arm-backup.sqlite:/tmp/legacy.sqlite:ro" \
  scanner migrate-legacy /tmp/legacy.sqlite
```

## Manage recordings in the browser

The management UI runs alongside the recording engine and requires an administrator password. The default Compose setup is still read-only. To run management in a separate Compose project, configure the EPG endpoints and put an `ARMS_ADMIN_PASSWORD` of at least 16 characters in your private local configuration.

```sh
docker compose -f compose.manage.yaml up --build -d
```

Open the [management UI](http://127.0.0.1:8212/manage) to configure channel and episode scope, correct matches, review recording candidates and results, and sync EPG data on demand. Dry Run is the default. Manual booking requires `ARMS_ADMIN_ALLOW_BOOKING=1` on the host. Auto additionally requires `ARMS_ENABLE_AUTO=1`. Use a single engine for live reservations. [Management and migration guide](MIGRATION.md)

Recording and transcoding have separate statuses. A verified TS or transcoded file protects the episode from duplicate recording. A failed or canceled encode alone does not trigger a new recording.

## Everyday recording management and Discord

Home, Works, Recordings, Review, and Settings cover the recording preview, collection status, and work or series policies. Explicit work policies take precedence. Automatic preferences inherit applicable series, genre, and audience settings. Every candidate still has to satisfy access, subscription, storage, tuner, and deduplication checks.

Discord is optional. You can configure premiere, recording, transcoding, storage, incident, and recovery notifications separately. Successful recordings and transcodes appear in the daily report when enabled. Immediate success notifications are off by default. Failures and alerts are sent after the next notification check. The daily report starts disabled and supports a local time and time zone. See the [Discord setup guide](docs/discord.md#english) for premieres, recording lists, health, alerts, and daily reports. The [v0.3.0 migration guide](docs/v0.3.0-migration.md#english) covers the database upgrade and rollback.

## Ideas for the future

These ideas are still unimplemented and may change as the project evolves.

- Jellyfin integration
- Known episode totals and external series metadata
- Poster artwork in the library

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [v0.3.0 draft release notes](docs/v0.3.0-release-notes.md) · [First release notes](RELEASE-NOTES.md) · [MIT license](LICENSE)

### Auto booking limits and worker monitoring

In the management UI, configure the booking horizon, count, recording time and estimated TS per JST start date, total pending and running jobs, and minimum NAS free space. The initial limits are 24 hours, two recordings, 60 minutes, 20 GB, two queued or running jobs, and the greater of 500 GB or 15% total free space. Manual approvals and Auto share a budget backed by the ARMs booking ledger. Requests with uncertain outcomes still count. Existing reservations are protected from automatic cancellation.

Add `compose.manage.monitor.yaml` to the management Compose stack and point `ARMS_WORKER_MONITOR_DIR` at the directory holding the worker status export. The running container must have read access. Mounting the directory read-only lets the engine see atomic replacements of `status.json`. Keep credentials outside this directory. Auto holds new reservations when monitoring is unavailable.

The status contract contains a timezone-aware ISO 8601 `checked_at`, `worker` (healthy value `running`), Boolean `nfs`, `vaapi_device` and `ok`, an `errors` array, integer `queue.pending` and `queue.working`, and integer `free_bytes`. Update the report every minute. Reports older than three minutes are stale. The engine also verifies capacity against the NAS mount during booking preflight.

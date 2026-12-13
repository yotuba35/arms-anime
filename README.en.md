![ARMs — Anime Recording & Media System](branding/banner.svg)

[日本語](README.md) · [Brand guide](BRAND.md) · [Release checklist](OSS-RELEASE-CHECKLIST.md)

**Less scheduling. More anime.**

**The version defined in the code is v0.3.2** (`arms/config.py`, `pyproject.toml`). `main` also contains the UX phases A–I (home dashboard, duplicate work merging, channel filters, login settings and more) that came after the latest release tag, `v0.3.2`. Try the fictional demo or start in Dry Run.

## About ARMs

ARMs is a personal hobby project born out of a desire to avoid missing anime episodes and recording duplicates.

I'm building the features I want, at my own pace. If you find it useful for your own recording setup, feel free to give it a try!

Bug reports, feature suggestions, and pull requests are welcome.

Anime Recording & Media System is a self-hosted recording manager for EPGStation and Mirakurun. It compares listings with your recording history and shows missing episodes, alternative broadcasts, and why a recording was marked as a duplicate.

## What is implemented

This list reflects what is in `main`.

**Decision and booking foundation**

- EPG ingestion, episode identification, channel access policies, duplicate detection, and tuner conflict checks
- Optional Syoboi Calendar matching with an EPG-only fallback
- Dry Run (preview), explicitly approved Trial scheduling, and recording reconciliation. Booking writes are limited to EPGStation 2.10.0. Standard Compose runs Dry Run with Auto disabled.
- Optional read-only NFS inventory and compatible QNAP queue observation

**Screens and operations**

- A read-only viewer (Dashboard, Library, Recordings, Review and deduplication, Trial, System: six screens) and a management UI (Home, Works, Recordings, Review, Settings: five tabs). Light and dark themes.
- The management Home is a dashboard: today's and tomorrow's recordings, items to review, recording results, storage, transcoding, recording server, and channel reception. Information that cannot be fetched is shown as unconfirmed, not guessed.
- A result view for "Recording preview": what would be booked and what is held back, with reasons. Nothing is written to EPGStation.
- Per-work and per-series recording policies, with bulk changes (confirmation and an operation history)
- Duplicate work candidates, merging, and undoing a merge (Works tab). Candidates are never merged automatically.
- Channel settings in the Settings tab: filters by type, subscription, reception, and enabled state, plus bulk selection of the visible channels
- Optional Discord integration (the bot is a separate service; see below)

**Administrator authentication**

- Administrator login (enabled by default). In Settings you can turn login on or off, register and delete user IDs, reset their passwords, change the password, and list or revoke signed-in sessions. Changing the password from Settings works only with registered users or when the shared password is supplied through `ARMS_ADMIN_PASSWORD_FILE`. It is unavailable when the shared password comes from the `ARMS_ADMIN_PASSWORD` environment variable, as in the default `compose.manage.yaml`. Changing the shared password also requires write access to the directory that holds that file (a single-file bind mount or a read-only secret cannot be replaced); registered users require write access to the data directory. See the Japanese-language notes for [UX Phase F](docs/ux-phase-f.md) and [UX Phase I](docs/ux-phase-i.md).

## Screens

| Screen | Entry | Contents |
| --- | --- | --- |
| Viewer | `/` | Dashboard / Library / Recordings / Review and deduplication / Trial / System (read-only) |
| Management UI | `/manage` | Home / Works / Recordings / Review / Settings (with the management Compose stack) |

The Settings tab includes channel settings, login, user management, password change, signed-in sessions, Discord and storage notifications, and engine settings.

## Try the fictional demo

```sh
docker build -t arms:0.3.2 .
docker run --rm -p 127.0.0.1:8212:8080 arms:0.3.2 demo --host 0.0.0.0
```

Open [http://127.0.0.1:8212](http://127.0.0.1:8212). The Japanese UI uses a temporary fictional database and needs no upstream services. The image tag `0.3.2` is a local build name chosen to match the version defined in the code.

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
| `ARMS_EPG_PUBLIC_URL` | Browser-reachable EPGStation URL for recording-library playback links; derived from `ARMS_EPG_URL` if unset |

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

The management UI runs alongside the recording engine. The default Compose setup is still read-only. To run management in a separate Compose project, configure the EPG endpoints and put an `ARMS_ADMIN_PASSWORD` of at least 16 characters in your private local configuration.

```sh
docker compose -f compose.manage.yaml up --build -d
```

Open the [management UI](http://127.0.0.1:8212/manage) to configure channel and episode scope, correct matches, review recording candidates and results, and sync EPG data on demand. Dry Run is the default. Manual booking requires `ARMS_ADMIN_ALLOW_BOOKING=1` on the host. Auto additionally requires `ARMS_ENABLE_AUTO=1`. Use a single engine for live reservations. [Management and migration guide](MIGRATION.md)

Recording and transcoding have separate statuses. A verified TS or transcoded file protects the episode from duplicate recording. A failed or canceled encode alone does not trigger a new recording.

### Login and users

- Login is enabled by default and uses the shared password (`ARMS_ADMIN_PASSWORD` or `ARMS_ADMIN_PASSWORD_FILE`).
- Registering a user ID and password under Settings → User management switches sign-in to ID plus password. Up to 20 users; every user is an administrator (role separation such as viewer or operator is not implemented). Passwords are 16–512 characters and only an scrypt hash is stored.
- Settings → Login can turn login off entirely. While it is off, anyone who can reach the management URL can operate it, so use it only on a trusted network. Host, Origin, and CSRF checks remain and a warning banner is shown. Booking still requires the host-side settings.
- Signed-in sessions can be listed and revoked individually. Sessions are held in memory and all expire on restart.
- Users and the login setting are stored in `admin-auth.json` in the data directory. For migration, recovery, and rollback, see [UX Phase I](docs/ux-phase-i.md) (Japanese).

## Everyday recording management and Discord

Home, Works, Recordings, Review, and Settings cover the recording preview, collection status, and work or series policies. Explicit work policies take precedence. Automatic preferences inherit applicable series, genre, and audience settings. Every candidate still has to satisfy access, subscription, storage, tuner, and deduplication checks.

### Merging duplicate works

Works with the same or similar names appear as "duplicate candidates" at the top of the Works tab. They are never merged automatically. Only a pair with the same name, from `epg:*` to `syoboi:*`, is recommended. Sequels and separate cours can also appear as candidates, so every other pair requires a confirmation dialog. A merge can be undone from the history in the same place. Recording and booking records are neither moved nor deleted; they are aggregated at display time. See [duplicate merging](docs/duplicate-merge-phase-d.md) (Japanese).

### Discord (optional)

Discord integration does not start by default. The bot is a separate service that needs `compose.manage.discord.yaml` and its own token and settings. Notification types are configured separately under Settings → Discord and storage notifications.

| Notification | Default |
| --- | --- |
| Premieres | On |
| Recording and transcoding success (immediate) | Off (collected in the daily report when it is enabled) |
| Recording and transcoding failures, storage, incidents and recovery | On |
| Daily report | Off (also needs host permission) |
| Morning recording schedule | Off (needs host permission) |
| Recording slot conflict question | Off |

Failure, storage, incident, and recovery notices are sent on the next notification check after the state is detected. See the [Discord setup guide](docs/discord.md#english) and the [morning schedule and conflict questions](docs/discord-phase-c2.md) (Japanese). The [v0.3.0 migration guide](docs/v0.3.0-migration.md#english) covers the database upgrade and rollback.

### Development notes by phase

These notes are written in Japanese: [E](docs/ux-phase-e.md) · [F](docs/ux-phase-f.md) · [G](docs/ux-phase-g.md) · [H](docs/ux-phase-h.md) · [I](docs/ux-phase-i.md)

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

# Uptime Kuma

Self-hosted HTTP/HTTPS, TLS certificate, and Docker container uptime monitoring exposed at `https://uptime.<domain>`.

## Architecture

- **uptime-kuma** (`louislam/uptime-kuma:2`): Runs behind Traefik (`internal-chain@file`, Tailscale-only). SQLite data lives in the Docker volume `nexus-uptime-kuma-data`; do not move it back to a macOS bind mount (SQLite over virtiofs corrupts).
- Docker container monitors use a Kuma Docker host of type **TCP** at `tcp://socket-proxy:2375`; the raw Docker socket is intentionally not mounted.
- The container also joins `nexus_auth`, `nexus_backrest`, `nexus_teslamate`, and `nexus_transmission` (static `192.168.158.9`) so HTTP monitors can resolve isolated services directly. Transmission's RPC whitelist includes that address.
- Uses `host.docker.internal:9210/health` to monitor HAVM (Home Assistant OS VM).

## Monitor naming and tags

Use a consistent name and tag for paired checks:

- `<Service> (App)` for HTTP/keyword monitors, tagged `App`.
- `<Service> (Container)` for Docker monitors, tagged `Container`.

This lets you filter the dashboard by tag and keeps the two failure modes
visually distinct. Monitor names and tags live in the Kuma SQLite database
(volume `nexus-uptime-kuma-data`), not in this repository.

## Backups

The live SQLite database is in the named volume `nexus-uptime-kuma-data`, so it
is **not** directly visible to Backrest. `backup-db.sh` uses SQLite's online
backup API inside the running container, verifies `PRAGMA integrity_check`,
and atomically writes a consistent copy to:

`${NEXUS_DATA_DIRECTORY}/Config/uptime-kuma-backup/kuma.db`

`infra.py` installs a daily job at 01:30 (LaunchAgent on macOS, crontab on
Linux), before Backrest's 02:00 local and 03:00 R2 snapshots, so the dump is
included in both repositories and, when `protondrive_sync_restic` is enabled,
the ProtonDrive restic mirror. The job is
removed automatically when `uptime-kuma` is not deployed. The backup file is
mode `0600`.

The pre-migration copy in `${NEXUS_DATA_DIRECTORY}/Config/uptime-kuma` is a
stale, corrupt bind-mount snapshot; do not restore it. Restore only
`Config/uptime-kuma-backup/kuma.db` into `/app/data/kuma.db` in the volume
with Kuma stopped.

Manual run:

```bash
services/uptime-kuma/backup-db.sh "${NEXUS_DATA_DIRECTORY:-$HOME/Data}"
```

Log: `~/Library/Logs/nexus/com.nexus.uptime-kuma-backup.log` (macOS).

## Secrets (`config/secrets.enc.yml`)

- `uptime_kuma_admin_user` / `uptime_kuma_admin_password`: Admin login credentials.
- `discord_webhook_url`: Synced automatically on deploy via `scripts/sync-monitoring-webhooks.py`.

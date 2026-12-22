# Backups - Backrest

Automated backup system using [Backrest](https://github.com/garethgeorge/backrest) as a web UI for [restic](https://restic.net/).

## Overview

- **Web UI** at `backups.<domain>` (Tailscale access only, auth disabled)
- **Dual repositories**: Local (3-day retention) + optional Cloudflare R2 (1-day retention)
- **Two data sources**: `/base_data` (service configs) and `/user_data` (large user data)
- **R2 cost control**: R2 only backs up `/base_data` (configs). Large user data (bookorbit books, foundryvtt worlds, sure data) stays local-only via `/user_data`

## Configuration

### Repositories

| Repo | Storage | Retention | Prune Schedule | Purpose |
|------|---------|-----------|----------------|---------|
| **local** | `/repos` → `${NEXUS_DATA_DIRECTORY}/Backups` | 3 daily | Sun 4:00 AM | Fast local recovery |
| **r2** | Cloudflare R2 via rclone | 1 daily | Sun 4:00 AM | Off-site disaster recovery |

R2 is optional — only active when `backups_r2_access_key` is configured. Both repos auto-initialize on first start. Both repos run automated weekly pruning to clean up unreferenced packfiles when unused data exceeds 10%.

### Backup Plans

| Plan | Schedule | Repo | Paths | Excludes | Purpose |
|------|----------|------|-------|----------|---------|
| **daily-local** | 2:00 AM | local | `/base_data`, `/user_data` | `/base_data/homeassistant/vm`, `/base_data/backrest`, `/user_data/bookorbit`, caches, `*.log` | Full backup of everything |
| **daily-r2** | 3:00 AM | r2 | `/base_data` only | `/base_data/homeassistant/vm`, `/base_data/backrest`, caches, `*.log` | Off-site configs only |

Uptime Kuma's live SQLite database is in a Docker volume, so
`services/uptime-kuma/backup-db.sh` exports a verified online backup to
`/base_data/uptime-kuma-backup/kuma.db` at 1:30 AM; both plans include that
file.

> [!NOTE]
> **Exclusions:**
> - **Home Assistant VM:** The 32GB raw virtual disk at `/base_data/homeassistant/vm/` is excluded. Native `.tar` backups are synced by `sync-backups.sh` to `/base_data/homeassistant/backups/`.
> - **Backrest Data & Caches:** `/base_data/backrest`, `/base_data/jellyfin/cache`, `/base_data/virtue/cache`, and Foundry container caches are excluded to prevent snapshot bloat.
> - **Raw Synced User Data:** `/user_data/bookorbit` is excluded because it is already synced directly to ProtonDrive as raw files via `nexus-protondrive-bookorbit-sync` without restic.
> - **Logs:** Ephemeral log files (`**/*.log`, `**/logs/**`, `**/log/**`) are excluded.

### Volume Mounts

| Container Path | Host Path | Description |
|----------------|-----------|-------------|
| `/base_data` (ro) | `Config/` | Service configurations and databases |
| `/user_data` (ro) | `$NEXUS_USERDATA_DIRECTORY` | Large user data (documents, books, etc.) |
| `/repos` | `Backups/` | Restic repository storage |

### Encryption

All repositories use `restic_password` from sops secrets. **Store this securely** — backups are unrecoverable without it.

## CLI Operations

All commands run inside the `backrest` container:

```bash
# List snapshots
docker exec backrest restic -r /repos snapshots

# Verify integrity
docker exec backrest restic -r /repos check

# Restore specific service
docker exec backrest restic -r /repos restore <snapshot_id> \
  --target /tmp/restore \
  --include /base_data/<service_name>

# Manual backup
docker exec backrest restic -r /repos backup /base_data /user_data

# Check R2 connectivity
docker exec backrest rclone ls r2:<bucket_name>

# Manual prune
docker exec backrest restic -r /repos forget --keep-last 3 --prune
```

The `nexus restore` CLI provides a higher-level interface — run `nexus restore --help` for options.

## Recovery

### Single Service

```bash
docker compose stop <service>
docker exec backrest restic -r /repos restore <snapshot_id> \
  --target /tmp/restore --include /base_data/<service>
docker cp backrest:/tmp/restore/base_data/<service> ${NEXUS_DATA_DIRECTORY}/Config/
docker compose up -d <service>
```

### Disaster Recovery (from R2)

1. Re-deploy Nexus infrastructure
2. Set `restic_password` in vault to original value
3. Configure R2 credentials (Terraform outputs)
4. Restore: `docker exec backrest restic -r rclone:r2:<bucket> restore latest --target /tmp/restore`

> **Note:** R2 backups only contain service configs (`/base_data`), not user data. The local restic repo (`/base_data` + `/user_data`, minus intentionally excluded paths) is mirrored to ProtonDrive `/Containers` when `protondrive_sync_restic` is enabled; `/user_data/bookorbit` and `/user_data/paperless` sync raw to ProtonDrive. Media libraries and other paths outside `Config` and `NEXUS_USERDATA_DIRECTORY` are not covered by Backrest.

## ProtonDrive Sync (Temporary)

> **Workaround** until migrated to rclone's ProtonDrive backend (added in rclone v1.64). Once migrated, replace with rclone remotes.

Daily rsync to a ProtonDrive-mounted directory while containers stay running; the restic repo mirror is opt-in. `--delete` keeps it a true mirror, so stale files and old restic snapshots/packs are pruned automatically.

| Job | Schedule | Source | Destination | Purpose |
|---------|----------|--------|-------------|---------|
| `nexus-protondrive-sync` | 3:30 AM | `Backups/` (restic repos) | `protondrive_sync_directory/Containers` | Restic repos mirrored (opt-in: `protondrive_sync_restic: true`) |
| `nexus-protondrive-bookorbit-sync` | 5:00 AM | `$NEXUS_USERDATA_DIRECTORY/bookorbit` | `protondrive_sync_directory/bookorbit` | Raw books, no restic dependency |

The raw data sync (bookorbit) means books are recoverable directly from ProtonDrive without needing restic at all.

**Enable:** Set `protondrive_sync_directory` to the root backup directory (e.g. `.../ProtonDrive/Backups`) and `nexus_userdata_directory` in vault. All sync jobs are installed/removed automatically on deploy (LaunchAgents on macOS, crontabs on Linux). Destination subdirectories are created automatically on first run. The restic repo sync requires `protondrive_sync_restic: true`; it is off by default because rsyncing a live restic repo is not a backup of record.

**Migrate to rclone:**
1. Add a ProtonDrive rclone remote (`rclone config`)
2. For restic repos: add a third repo in `config.json`
3. For raw data: replace crontabs with `rclone sync` tasks in PyInfra
4. Clear `protondrive_sync_directory` in vault — deploy removes all sync jobs
5. Delete `scripts/sync-to-protondrive.sh`

## Maintenance

- **Daily**: Automated backups at 2 AM (local), 3 AM (R2), 3:30 AM–5 AM (ProtonDrive rsync if enabled: restic repos at 3:30 with `protondrive_sync_restic`, bookorbit at 5:00)
- **Weekly**: Automated pruning at 6 AM Sunday on both repos; `nexus maintenance weekly` verifies backups exist

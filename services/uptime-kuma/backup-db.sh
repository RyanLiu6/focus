#!/usr/bin/env bash
# Write a consistent SQLite backup of Uptime Kuma into Config.
#
# Kuma's live database lives in the named Docker volume nexus-uptime-kuma-data
# (a macOS bind mount corrupts SQLite over virtiofs). This runs inside the
# container with sqlite3's online backup API, verifies integrity, and copies
# the result into ${NEXUS_DATA_DIRECTORY}/Config/uptime-kuma-backup/kuma.db so
# Backrest's snapshots and the ProtonDrive mirror include it.
#
# Scheduled daily at 01:30 by the LaunchAgent/crontab installed by infra.py.

set -euo pipefail
umask 077

if [[ "$(uname)" == "Darwin" ]]; then
    export PATH="/usr/local/bin:/opt/homebrew/bin:$HOME/.orbstack/bin:$HOME/.local/bin:$PATH"
fi

CONTAINER="${UPTIME_KUMA_CONTAINER:-uptime-kuma}"
DATA_DIR="${1:-${NEXUS_DATA_DIRECTORY:-$HOME/Data}}"
BACKUP_DIR="${DATA_DIR}/Config/uptime-kuma-backup"
BACKUP_FILE="${BACKUP_DIR}/kuma.db"
REMOTE_TMP="/tmp/nexus-kuma-backup-$$.db"
LOCAL_TMP="${BACKUP_FILE}.tmp.$$"

log() {
    printf '%s [uptime-kuma-backup] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

cleanup() {
    docker exec "$CONTAINER" rm -f "$REMOTE_TMP" >/dev/null 2>&1 || true
    rm -f "$LOCAL_TMP" 2>/dev/null || true
}
trap cleanup EXIT

if [[ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" != "true" ]]; then
    log "ERROR: container $CONTAINER is not running"
    exit 1
fi

mkdir -p "$BACKUP_DIR"

# SQLite's online backup API handles a live WAL database without stopping Kuma.
docker exec "$CONTAINER" sqlite3 /app/data/kuma.db \
    ".timeout 30000" ".backup '${REMOTE_TMP}'"

integrity="$(docker exec "$CONTAINER" sqlite3 "$REMOTE_TMP" 'PRAGMA integrity_check;')"
if [[ "$integrity" != "ok" ]]; then
    log "ERROR: backup integrity check failed: ${integrity:-empty result}"
    exit 1
fi

docker cp "$CONTAINER:${REMOTE_TMP}" "$LOCAL_TMP"
chmod 600 "$LOCAL_TMP"
mv -f -- "$LOCAL_TMP" "$BACKUP_FILE"
rm -f -- "${BACKUP_FILE}-wal" "${BACKUP_FILE}-shm"
log "Backed up Kuma SQLite database to $BACKUP_FILE"

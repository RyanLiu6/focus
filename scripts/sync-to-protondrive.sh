#!/usr/bin/env bash
# =============================================================================
# TEMPORARY WORKAROUND - ProtonDrive Backup via rsync
# =============================================================================
# Rsyncs a local directory to a ProtonDrive-mounted destination.
# Used for both restic backup repos and raw user data (bookorbit).
# This is a workaround until migrated to rclone's ProtonDrive backend.
#
# Migration to rclone:
#   1. Add a ProtonDrive rclone remote: rclone config
#   2. For restic repos: add a third repo in services/backups/config.json.j2
#   3. For raw data: add rclone sync tasks to the deploy tooling
#   4. Clear protondrive_sync_directory in vault — deploy removes the crontabs
#   5. Delete this script
#
# Usage: sync-to-protondrive.sh <source_dir> <dest_dir>
# Schedule: installed by infra.py (LaunchAgent on macOS, crontab on Linux).
#
# Failures fire a critical alert to Discord via DISCORD_WEBHOOK_URL
# (loaded from environment or repo root .env).
# =============================================================================

set -euo pipefail

# macOS launchd PATH is minimal; ensure Homebrew tools such as jq are available.
if [[ "$(uname)" == "Darwin" ]]; then
    export PATH="/usr/local/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/../.env"

SOURCE_DIR="${1:?Usage: sync-to-protondrive.sh <source_dir> <dest_dir>}"
DEST_DIR="${2:?Usage: sync-to-protondrive.sh <source_dir> <dest_dir>}"
TAG="$(basename "$SOURCE_DIR")"
LOCK_DIR="/tmp/nexus-protondrive-${TAG}.lock"
GLOBAL_LOCK_DIR="/tmp/nexus-protondrive-global.lock"
LOCK_OWNED=0
GLOBAL_LOCK_OWNED=0
if [[ -z "${DISCORD_WEBHOOK_URL:-}" && -f "$ENV_FILE" ]]; then
    DISCORD_WEBHOOK_URL="$(grep -E '^DISCORD_WEBHOOK_URL=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
fi
FAILURE_REASON=""

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [$TAG] $*"
}

lock_is_stale() {
    local lock_dir=$1
    local owner args
    owner="$(cat "$lock_dir/pid" 2>/dev/null || true)"
    if [ -n "$owner" ]; then
        if ! kill -0 "$owner" 2>/dev/null; then
            return 0
        fi
        # Guard against PID reuse: the owner must still be this script.
        args="$(ps -p "$owner" -o args= 2>/dev/null || true)"
        [[ "$args" == *sync-to-protondrive.sh* ]] && return 1
        return 0
    fi
    # Older locks (or a process between mkdir and writing its PID) have no
    # owner file; only reclaim them after five minutes.
    [ -n "$(find "$lock_dir" -maxdepth 0 -mmin +5 -print 2>/dev/null)" ]
}

try_acquire_lock() {
    local lock_dir=$1
    if mkdir "$lock_dir" 2>/dev/null; then
        echo "$$" > "$lock_dir/pid"
        return 0
    fi
    if lock_is_stale "$lock_dir"; then
        log "Removing stale lock: $lock_dir"
        rm -rf "$lock_dir"
        if mkdir "$lock_dir" 2>/dev/null; then
            echo "$$" > "$lock_dir/pid"
            return 0
        fi
    fi
    return 1
}

release_lock() {
    local lock_dir=$1
    local owner
    owner="$(cat "$lock_dir/pid" 2>/dev/null || true)"
    if [ "$owner" = "$$" ]; then
        rm -rf "$lock_dir"
    fi
}

fire_failed_alert() {
    local reason="$1"
    if [[ -z "${DISCORD_WEBHOOK_URL:-}" ]]; then
        log "WARNING: DISCORD_WEBHOOK_URL not set; skipping Discord alert"
        return 0
    fi

    local payload
    payload="$(jq -cn --arg title "🚨 ProtonDrive sync failed (${TAG})" --arg description "${reason}" \
        '{username:"Nexus Backup Sync", embeds:[{title:$title, description:$description, color:15158332}]}')"
    curl --silent --max-time 10 \
        --request POST "${DISCORD_WEBHOOK_URL}" \
        --header "Content-Type: application/json" \
        --data "${payload}" || log "WARNING: Failed to send Discord webhook alert"
}

on_exit() {
    local exit_code=$?
    set +e
    if [ "$LOCK_OWNED" -eq 1 ]; then
        release_lock "$LOCK_DIR"
    fi
    if [ "$GLOBAL_LOCK_OWNED" -eq 1 ]; then
        release_lock "$GLOBAL_LOCK_DIR"
    fi
    if [ $exit_code -ne 0 ]; then
        local reason="${FAILURE_REASON:-exited with code $exit_code}"
        log "FAILED: $reason"
        fire_failed_alert "$reason"
    fi
}

trap on_exit EXIT

if ! try_acquire_lock "$LOCK_DIR"; then
    log "Another sync is already running; skipping"
    exit 0
fi
LOCK_OWNED=1

# Serialize the two ProtonDrive jobs; concurrent FileProvider scans deadlock.
GLOBAL_WAIT=0
while ! try_acquire_lock "$GLOBAL_LOCK_DIR"; do
    if [ "$GLOBAL_WAIT" -ge 7200 ]; then
        FAILURE_REASON="timed out waiting for another ProtonDrive sync (global lock)"
        exit 1
    fi
    [ $((GLOBAL_WAIT % 300)) -eq 0 ] && log "Another ProtonDrive sync is running; waiting..."
    sleep 30
    GLOBAL_WAIT=$((GLOBAL_WAIT + 30))
done
GLOBAL_LOCK_OWNED=1

if [ ! -d "$SOURCE_DIR" ]; then
    FAILURE_REASON="source directory does not exist: $SOURCE_DIR"
    exit 1
fi

if ! mkdir -p "$DEST_DIR"; then
    FAILURE_REASON="could not create destination $DEST_DIR — is Proton Drive Bridge running and mounted?"
    exit 1
fi

# LaunchAgents cannot use the unsigned Homebrew rsync (TCC blocks it on
# protected volumes); the Apple-signed system rsync is permitted. -rlt is
# portable across both. --delete keeps the destination a mirror so stale
# snapshots, index files, and packs are pruned automatically.
RSYNC_BIN="/usr/bin/rsync"
if [ ! -x "$RSYNC_BIN" ]; then
    FAILURE_REASON="system rsync not found at $RSYNC_BIN"
    exit 1
fi

# Wall-clock limit per top-level entry. rsync's --timeout only covers socket
# I/O; a stalled Proton Drive FileProvider can block indefinitely. The watchdog
# runs rsync as a child of this script (not a separate timeout(1) process) so
# the script remains the TCC-responsible process for protected-volume access.
RSYNC_MAX_SECONDS="${RSYNC_MAX_SECONDS:-7200}"

run_rsync() {
    local out_file rsync_pid elapsed rc
    out_file="$(mktemp "${TMPDIR:-/tmp}/nexus-rsync.XXXXXX")"
    "$@" >"$out_file" 2>&1 &
    rsync_pid=$!
    elapsed=0
    while kill -0 "$rsync_pid" 2>/dev/null; do
        if [ "$elapsed" -ge "$RSYNC_MAX_SECONDS" ]; then
            log "WARNING: rsync exceeded ${RSYNC_MAX_SECONDS}s; terminating"
            pkill -TERM -P "$rsync_pid" 2>/dev/null || true
            kill -TERM "$rsync_pid" 2>/dev/null || true
            sleep 5
            pkill -KILL -P "$rsync_pid" 2>/dev/null || true
            kill -KILL "$rsync_pid" 2>/dev/null || true
            wait "$rsync_pid" 2>/dev/null || true
            cat "$out_file"
            rm -f "$out_file"
            return 124
        fi
        sleep 5
        elapsed=$((elapsed + 5))
    done
    wait "$rsync_pid"
    rc=$?
    cat "$out_file"
    rm -f "$out_file"
    return "$rc"
}

# The FileProvider path stays writable when the app is stopped, but writes
# stall and rsync eventually times out. Ensure Proton Drive is running.
if ! pgrep -f '/Proton Drive.app/Contents/MacOS/Proton Drive' >/dev/null; then
    log "Proton Drive app is not running; starting it"
    open -a "Proton Drive" 2>/dev/null || true
    for _ in $(seq 1 20); do
        pgrep -f '/Proton Drive.app/Contents/MacOS/Proton Drive' >/dev/null && break
        sleep 1
    done
fi
if ! pgrep -f '/Proton Drive.app/Contents/MacOS/Proton Drive' >/dev/null; then
    FAILURE_REASON="Proton Drive app is not running; open it and retry"
    exit 1
fi

log "Starting rsync: $SOURCE_DIR -> $DEST_DIR"

# Sync top-level entries separately. A single full-tree run can block for
# minutes in the ProtonDrive FileProvider; per-entry runs keep progress
# bounded and let one bad subtree fail without losing the rest.
sync_failures=0
rsync_out=""

set +e
while IFS= read -r -d '' entry; do
    name=$(basename "$entry")
    log "Syncing $name"
    # Do not wrap this in Homebrew's timeout: it would become the TCC
    # responsible process and the Apple-signed rsync would lose access.
    # --rsync-path forces the server to the same system rsync; otherwise PATH
    # launches Homebrew rsync, which hangs opening the FileProvider path.
    rsync_out=$(run_rsync "$RSYNC_BIN" --rsync-path="$RSYNC_BIN" \
        -rlt --whole-file --delete --timeout=1800 \
        --exclude='locks/**' \
        --exclude='.DS_Store' \
        --exclude='.nexus-last-sync' \
        "$entry" "$DEST_DIR/")
    rsync_code=$?
    if [ $rsync_code -ne 0 ] && [ $rsync_code -ne 24 ]; then
        log "WARNING: $name failed (exit $rsync_code): ${rsync_out:-no output}"
        sync_failures=$((sync_failures + 1))
    fi
done < <(find "$SOURCE_DIR" -mindepth 1 -maxdepth 1 -print0)
set -e

if [ $sync_failures -gt 0 ]; then
    FAILURE_REASON="$sync_failures top-level item(s) failed; last output: ${rsync_out:-none}"
    exit 1
fi

# --delete prunes within each top-level entry; remove entries that disappeared
# from the source as well so the mirror is complete.
while IFS= read -r -d '' dest_entry; do
    name=$(basename "$dest_entry")
    if [ ! -e "$SOURCE_DIR/$name" ] && [ ! -L "$SOURCE_DIR/$name" ]; then
        rm -rf -- "$dest_entry"
        log "Pruned stale entry: $name"
    fi
done < <(find "$DEST_DIR" -mindepth 1 -maxdepth 1 -print0)

log "Sync complete"

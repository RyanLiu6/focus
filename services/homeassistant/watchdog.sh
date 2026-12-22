#!/usr/bin/env bash
# watchdog.sh — Recover HAVM when the bridged VM loses LAN connectivity.
#
# Apple Virtualization's bridged network attachment does not reattach after the
# host NIC (en0) flaps: the HAVM process stays healthy (/health OK) but the
# guest becomes unreachable on the LAN. After FAIL_THRESHOLD consecutive failed
# probes, kickstart the HAVM LaunchAgent to rebuild the bridged NIC.
#
# Skips when the HAVM LaunchAgent is intentionally unloaded, and enforces a
# cooldown so a genuinely broken HA (or an in-progress HA update) is not
# restart-looped.
#
# Usage: Run every 60s via launchd (com.nexus.havm-watchdog.plist).

set -euo pipefail

HA_URL="http://192.168.50.161/"
HAVM_HEALTH_URL="http://127.0.0.1:9210/health"
LAUNCHD_LABEL="com.nexus.havm"

STATE_DIR="${HOME}/Library/Caches/com.nexus.havm-watchdog"
FAIL_FILE="${STATE_DIR}/consecutive-failures"
LAST_RESTART_FILE="${STATE_DIR}/last-restart"

FAIL_THRESHOLD=5       # ~5 minutes at a 60s StartInterval
RESTART_COOLDOWN=1800  # at most one kickstart per 30 minutes

log() { printf '%s [havm-watchdog] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

mkdir -p "$STATE_DIR"

# Any HTTP response (including 401/302) proves the guest network stack and HA
# frontend are reachable. Non-zero exit means connection refused/timeout.
if curl -sS -m 10 --output /dev/null "$HA_URL" 2>/dev/null; then
    printf '0\n' > "$FAIL_FILE"
    exit 0
fi

# If HAVM itself is unhealthy, launchd KeepAlive owns recovery; do not interfere.
if ! curl -fsS -m 5 "$HAVM_HEALTH_URL" 2>/dev/null | grep -q '^OK$'; then
    exit 0
fi

# Respect an intentionally stopped VM (com.nexus.havm unloaded).
if ! launchctl print "gui/$(id -u)/${LAUNCHD_LABEL}" >/dev/null 2>&1; then
    printf '0\n' > "$FAIL_FILE"
    exit 0
fi

failures=0
if [[ -f "$FAIL_FILE" ]]; then
    failures=$(<"$FAIL_FILE")
    [[ "$failures" =~ ^[0-9]+$ ]] || failures=0
fi
failures=$((failures + 1))
printf '%s\n' "$failures" > "$FAIL_FILE"

if (( failures < FAIL_THRESHOLD )); then
    log "HA unreachable at ${HA_URL} (${failures}/${FAIL_THRESHOLD})"
    exit 0
fi

now=$(date +%s)
if [[ -f "$LAST_RESTART_FILE" ]]; then
    last=$(<"$LAST_RESTART_FILE")
    [[ "$last" =~ ^[0-9]+$ ]] || last=0
    if (( now - last < RESTART_COOLDOWN )); then
        log "HA still unreachable; restart suppressed (cooldown $((RESTART_COOLDOWN - (now - last)))s remaining)"
        exit 0
    fi
fi

log "HA unreachable ${failures}x while HAVM /health is OK; kickstarting ${LAUNCHD_LABEL}"
printf '%s\n' "$now" > "$LAST_RESTART_FILE"
printf '0\n' > "$FAIL_FILE"
launchctl kickstart -k "gui/$(id -u)/${LAUNCHD_LABEL}"
log "kickstart issued"

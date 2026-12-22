# Home Assistant (HAVM)

Home Assistant OS running on Apple Silicon via [HAVM](https://github.com/IngmarStein/havm) (native Apple Virtualization framework).

## Architecture

- **Runtime:** Native macOS Virtualization framework (`VZVirtualMachine`) managed via HAVM.
- **Service Management:** LaunchAgent `com.nexus.havm` (`services/homeassistant/com.nexus.havm.plist` symlinked to `~/Library/LaunchAgents/com.nexus.havm.plist`).
- **VM Storage:** Stored in `${NEXUS_DATA_DIRECTORY}/Config/homeassistant/vm/haos.img` (excluded from Backrest).
- **Config:** `${NEXUS_DATA_DIRECTORY}/Config/homeassistant/config.yml`.
- **Reverse Proxy:** Traefik dynamic file rules in `services/traefik/rules/homeassistant.yml` (`Host(`ha.{{ env `NEXUS_DOMAIN` }}`)`).
- **Monitoring:** Uptime Kuma probes `http://host.docker.internal:9210/health` (served by HAVM's built-in metrics/health server). That endpoint stays healthy when the guest loses LAN connectivity, so `watchdog.sh` separately probes HA at `http://<HOME_ASSISTANT_IP>/` and kickstarts the VM when the bridged NIC goes stale (see **Network Watchdog** below).
- **Backup Sync:** Periodic SCP sync (`services/homeassistant/sync-backups.sh`) via LaunchAgent `com.nexus.havm-backup-sync` pulls `.tar` backups to `${NEXUS_DATA_DIRECTORY}/Config/homeassistant/backups/`, which Backrest includes in daily snapshots.

## Service Management

### HAVM Virtual Machine

```bash
# Link and activate VM service
ln -sf ~/dev/nexus/services/homeassistant/com.nexus.havm.plist ~/Library/LaunchAgents/
launchctl load -w ~/Library/LaunchAgents/com.nexus.havm.plist

# Stop VM service
launchctl unload -w ~/Library/LaunchAgents/com.nexus.havm.plist

# View VM logs
tail -f /opt/homebrew/var/log/havm.log
```

### Network Watchdog

Apple Virtualization's bridged NIC does not reattach after the host's `en0`
link flaps: HAVM stays healthy and the guest keeps running, but HA disappears
from the LAN. `watchdog.sh` probes `http://<HOME_ASSISTANT_IP>/` every 60s and, after
5 consecutive failed probes while HAVM `/health` is still OK, runs
`launchctl kickstart -k gui/$(id -u)/com.nexus.havm` to rebuild the VM's bridged
NIC. It skips when `com.nexus.havm` is intentionally unloaded and enforces a
30-minute cooldown to avoid restart loops. Kickstarting force-stops the guest
(the network is already unusable), so HA may lose up to a couple of minutes of
in-flight recorder writes.

```bash
# Link and activate watchdog LaunchAgent (runs every 60s)
ln -sf ~/dev/nexus/services/homeassistant/com.nexus.havm-watchdog.plist ~/Library/LaunchAgents/
launchctl load -w ~/Library/LaunchAgents/com.nexus.havm-watchdog.plist

# View watchdog logs
tail -f /opt/homebrew/var/log/havm-watchdog.log
```

### Automated Backup Sync

```bash
# Link and activate backup sync LaunchAgent (runs daily at 07:00)
ln -sf ~/dev/nexus/services/homeassistant/com.nexus.havm-backup-sync.plist ~/Library/LaunchAgents/
launchctl load -w ~/Library/LaunchAgents/com.nexus.havm-backup-sync.plist

# Manually trigger a backup sync
./sync-backups.sh

# View backup sync logs
tail -f /opt/homebrew/var/log/havm-backup-sync.log
```

## Backup & Recovery

1. **HAOS Native Backups:** Home Assistant creates automated application-consistent `.tar` backups (managed via **Settings > System > Backups**).
2. **Local Sync:** `sync-backups.sh` pulls new `.tar` files from `/mnt/data/supervisor/backup/` on the VM to `/Volumes/Data/Config/homeassistant/backups/` and retains the newest 5 archives.
3. **Offsite & Local Protection:** Backrest includes `/base_data/homeassistant/backups/` in both `daily-local` and `daily-r2` plans, while explicitly excluding the 32GB raw VM image (`/base_data/homeassistant/vm`).

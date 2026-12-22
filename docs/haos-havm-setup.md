# Home Assistant OS (HAOS) with HAVM on Apple Silicon

Running Home Assistant OS alongside Nexus on Apple Silicon using [HAVM (Home Assistant VM Runner)](https://github.com/IngmarStein/havm).

---

## Overview

Nexus orchestrates containerized services with Docker Compose and PyInfra. While core services run cleanly inside Docker, running a full smart home appliance—specifically **Home Assistant OS (HAOS)** with **Supervisor**, **Add-ons**, and **Matter-over-Thread**—faces networking limitations in containerized macOS Docker (due to Docker Desktop's VM network boundary blocking L2 multicast/mDNS and IPv6 Thread routing).

**HAVM** solves this by running HAOS directly on macOS using Apple's native **Virtualization framework** (`VZVirtualMachine`):
- **Zero-config headless CLI:** Auto-downloads, extracts, and provisions the official HAOS ARM64 image.
- **Background service:** Runs natively as a launchd background daemon via git-tracked LaunchAgent plists.
- **Bridged networking:** Directly bridges to `en0` with a stable MAC address, granting HAOS its own LAN IP with full mDNS and Matter/Thread support.
- **Metrics:** Local metrics endpoint on port 9210 for VM lifecycle, disk, and USB monitoring.
- **USB Passthrough (macOS 27+):** Dynamic accessory passthrough for Zigbee/Z-Wave/Thread coordinator dongles.

---

## Integration with Nexus Architecture

```
┌────────────────────────────────────────────────────────────────────────┐
│                        macOS Host (Apple Silicon)                      │
│                                                                        │
│   ┌────────────────────────────┐      ┌────────────────────────────┐   │
│   │ Docker Containers (Nexus)  │      │ HAVM (Native Virtualization)│   │
│   │                            │      │                            │   │
│   │  • Traefik (:80/:443)      │      │  • Home Assistant OS       │   │
│   │  • Uptime Kuma (:3001) ─────checks───> • havm Metrics (:9210)  │   │
│   │  • Pocket ID + Tinyauth    │      │  • Supervisor & Add-ons    │   │
│   │  • Glance                  │      │                            │   │
│   │  • Backrest (:9898)        │      │                            │   │
│   └─────────────┼──────────────┘      └─────────────┼──────────────┘   │
│                 │                                   │                  │
│       Traefik reverse-proxies                 VirtIO Bridge            │
│       https://ha.<domain>                           │                  │
│                 │                                   │                  │
│   ┌─────────────▼───────────────────────────────────▼──────────────┐   │
│   │                 Physical Network Interface (en0)               │   │
│   └────────────────────────────────┬───────────────────────────────┘   │
└────────────────────────────────────┼───────────────────────────────────┘
                                     ▼
                ┌────────────────────────────────────────┐
                │          Local Home LAN / Wi-Fi        │
                │  - Apple TV 4K / HomePod (Thread TBR)  │
                │  - Matter-over-Thread Smart Devices    │
                │  - mDNS / SSDP / HomeKit Multicast     │
                └────────────────────────────────────────┘
```

---

## Persistent Storage Layout

Like all Nexus containers whose state is stored in `${NEXUS_DATA_DIRECTORY}/Config/<service>`, HAVM's persistent virtio disk, configuration, and synced backups reside in `${NEXUS_DATA_DIRECTORY}/Config/homeassistant`:

```text
${NEXUS_DATA_DIRECTORY}/Config/homeassistant/
├── config.yml                   # HAVM VM configuration
├── backups/                     # Synced HAOS .tar backups (backed up by Backrest)
└── vm/                          # Excluded from Backrest backups (raw 32GB disk)
    ├── haos.img                 # Persistent raw disk image (VirtIO)
    ├── config.img               # Cloud-init FAT config disk (SSH keys, hostname)
    ├── NVRAM                    # EFI NVRAM variable store
    ├── MachineIdentifier        # Persisted hardware UUID
    └── havm.pid                 # Runtime PID
```

---

## Installation & Setup

### 1. Install HAVM via Homebrew

```bash
brew install ingmarstein/havm/havm
```

### 2. Configure HAVM

Create `${NEXUS_DATA_DIRECTORY}/Config/homeassistant/config.yml` (and track in `services/homeassistant/config.yml`):

```yaml
vm:
  cpu_count: 4
  memory_size: "4 GiB"
  disk_size: "32 GiB"

network:
  type: bridge
  interface: "en0"
  mac: "02:00:00:00:00:01"  # Fixed MAC for deterministic router DHCP reservations
  hostname: "homeassistant.local"

ssh:
  authorized_keys: "~/.ssh/ha_key.pub"  # Injected into HAOS for root debug SSH & backup sync on port 22222

metrics:
  enabled: true
  type: prometheus
  prometheus:
    port: 9210
    host: ["127.0.0.1", "<docker-bridge-gateway>"]  # Loopback + Docker bridge gateway only

logging:
  format: text
  level: info

shutdown:
  timeout_seconds: 90
```

### 3. Manage HAVM with Launchd

Nexus provides a git-tracked LaunchAgent in `services/homeassistant/com.nexus.havm.plist`:

```bash
# Link and activate the LaunchAgent
ln -sf ~/dev/nexus/services/homeassistant/com.nexus.havm.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.nexus.havm.plist
```

On first run, HAVM automatically downloads the latest stable HAOS `aarch64` release, decompresses the image into `${NEXUS_DATA_DIRECTORY}/Config/homeassistant/vm/haos.img`, and boots the VM.

---

## Backup Strategy

To prevent bloating your daily Backrest and Cloudflare R2 snapshots with a 32GB raw VM disk (`haos.img`), Nexus uses a dual-layer strategy:

1. **VM Disk Excluded from Backrest:**
   Backrest's plans (`daily-local` and `daily-r2`) explicitly exclude `/base_data/homeassistant/vm`.
2. **Automated Backup Sync (`sync-backups.sh`):**
   A script periodically pulls compact `.tar` backups from HAOS (`/mnt/data/supervisor/backup/`) over SSH port 22222 into `${NEXUS_DATA_DIRECTORY}/Config/homeassistant/backups/`.
3. **Automated via LaunchAgent:**
   Managed by `services/homeassistant/com.nexus.havm-backup-sync.plist` running daily at 07:00.

```bash
# Enable the backup sync LaunchAgent
ln -sf ~/dev/nexus/services/homeassistant/com.nexus.havm-backup-sync.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.nexus.havm-backup-sync.plist
```

### 4. Network Watchdog (Bridged NIC Recovery)

Apple Virtualization's bridged network attachment does not reattach after the
host NIC (`en0`) link flaps. The VM process stays running and `/health` stays
`OK`, but HA drops off the LAN. `services/homeassistant/watchdog.sh` probes
`http://<HOME_ASSISTANT_IP>/` every 60s and kickstarts `com.nexus.havm` after 5
consecutive failures while HAVM `/health` is still OK. It ignores an
intentionally unloaded VM and enforces a 30-minute restart cooldown.

```bash
ln -sf ~/dev/nexus/services/homeassistant/com.nexus.havm-watchdog.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.nexus.havm-watchdog.plist
```

### Backup encryption key

Automatic backups are encrypted (`protected: true`). The key is required to restore and is not stored in this repository.

1. In Home Assistant: **Settings → System → Backups → three-dot menu → Backup encryption key**.
2. Store the key in `config/secrets.enc.yml` as `ha_backup_password` (SOPS).
3. Do not rotate it without a tested restore; existing backups become unrecoverable.

### SSH key passphrase

The HAOS SSH key (`~/.ssh/ha_key`) is passphrase-protected. Store its passphrase in SOPS as `ha_ssh_key_passphrase`; `~/.ssh/ha-askpass.sh` reads it when the dedicated ssh-agent first loads the key. This is separate from `ha_backup_password`, which decrypts the HA backup archives.

### Security verification

Read-only checks are performed over `ssh ha`:

- `http.trusted_proxies` includes loopback, the Traefik Docker network, the host LAN, and Tailscale.
- `ip_ban_enabled` and `login_attempts_threshold` are set.
- MFA is not currently enrolled; a strong password is the accepted control.
- Direct LAN HTTP port 80 remains reachable on the HAOS VM; router/firewall control is an open item.
- Automatic backups are encrypted; the key must be stored in SOPS and tested.

Detailed results and addresses stay in the private docs workspace.

---

## Nexus Integrations

### 1. Traefik Reverse Proxy & SSL

Home Assistant is routed through Traefik using dynamic file configuration in `services/traefik/rules/homeassistant.yml`:

```yaml
http:
  routers:
    homeassistant:
      rule: "Host(`ha.{{ env `NEXUS_DOMAIN` }}`)"
      entryPoints:
        - "https"
      middlewares:
        - "internal-chain@file"
      service: "homeassistant"
      tls:
        certResolver: "certchallenge"

    homeassistant-http:
      rule: "Host(`ha.{{ env `NEXUS_DOMAIN` }}`)"
      entryPoints:
        - "http"
      middlewares:
        - "redirect-to-https@file"
      service: "homeassistant"

  services:
    homeassistant:
      loadBalancer:
        servers:
          - url: "http://<HOME_ASSISTANT_IP>:80"
        passHostHeader: true
```

> [!NOTE]
> - HAOS with Supervisor serves the HTTP frontend on port `80` by default.
> - The router uses Go template backticks (`` `NEXUS_DOMAIN` ``) so the host domain dynamically expands at runtime without committing private domains to source control.

**Home Assistant Reverse Proxy Configuration:**
In modern Home Assistant (2026+), reverse proxy settings are managed under **Settings > System > Network > Reverse Proxies** (persisted in `.storage/http`). Ensure `use_x_forwarded_for: true` is enabled with trusted proxies:
- `192.168.0.0/16` (Host LAN)
- `172.16.0.0/12` (Docker networks)
- `100.64.0.0/10` (Tailscale VPN)
- `127.0.0.1`

### 2. Uptime Kuma Health Monitoring

HAVM exposes a `/health` endpoint on port `9210` (configured via `metrics` in `services/homeassistant/config.yml`). Uptime Kuma monitors `http://host.docker.internal:9210/health` (keyword `OK`) and alerts Discord if the VM becomes unreachable.

### 3. Glance Dashboard

Home Assistant is displayed under the **Core** services category on Glance:
- Accessible directly via `https://ha.<domain>` over Tailscale.
- Handled natively by the Glance dashboard config:
  ```yaml
  - Core:
    - homeassistant:
        href: https://ha.<domain>
        description: Home automation platform
  ```

---

## Useful Commands

| Task | Command |
|------|---------|
| Check HAVM service status | `launchctl list \| grep havm` |
| View HAVM VM logs | `tail -f /opt/homebrew/var/log/havm.log` |
| View Backup Sync logs | `tail -f /opt/homebrew/var/log/havm-backup-sync.log` |
| View Watchdog logs | `tail -f /opt/homebrew/var/log/havm-watchdog.log` |
| Manually trigger backup sync | `~/dev/nexus/services/homeassistant/sync-backups.sh` |
| Check HAVM metrics | `curl -s http://localhost:9210/metrics` |
| Check VM health | `curl -s http://localhost:9210/health` |
| Restart VM cleanly | `launchctl unload ~/Library/LaunchAgents/com.nexus.havm.plist && launchctl load ~/Library/LaunchAgents/com.nexus.havm.plist` |
| Clean cached image archives | `havm cleanup` |

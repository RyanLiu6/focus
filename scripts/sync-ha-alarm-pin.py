#!/usr/bin/env python3
"""Sync the SOPS Alarmo human PIN into the Home Assistant Alarmo storage.

The SOPS key `homeassistant_alarm.pin` is authoritative. This script:
1. Decrypts the vault and validates the PIN.
2. Reads the Alarmo storage over SSH.
3. If the current hash already matches, exits without touching HA.
4. Otherwise stops HA, replaces the human user's hash, starts HA, and
   verifies the stored hash.

The PIN and its hash are never printed.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nexus.operations.alarm import (
    AlarmPinError,
    find_user,
    hash_pin,
    normalize_pin,
    pin_matches,
    update_user_pin,
)
from nexus.utils import read_vault

ROOT = Path(__file__).resolve().parent.parent
VAULT_PATH = ROOT / "config" / "secrets.enc.yml"
HA_HOST = os.environ.get("HA_HOST", "ha")
HA_CONFIG = "/mnt/data/supervisor/homeassistant"
STORAGE_PATH = f"{HA_CONFIG}/.storage/alarmo.storage"
USER_NAME = os.environ.get("HA_ALARM_USER", "Ryan")
CONTAINER = "homeassistant"


def _ssh(command: str, *, input_text: str | None = None) -> str:
    """Run a command on the HAOS host and return stdout."""
    result = subprocess.run(
        ["ssh", HA_HOST, command],
        input=input_text,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _read_remote(path: str) -> str:
    return _ssh(f"cat {shlex.quote(path)}")


def _write_remote(path: str, content: str) -> None:
    _ssh(f"umask 077; cat > {shlex.quote(path)}", input_text=content)


def _container_running() -> bool:
    try:
        result = _ssh(
            "docker ps --format '{{.Names}}'",
        )
    except subprocess.CalledProcessError:
        return False
    return CONTAINER in result.splitlines()


def _wait_for_container(running: bool, timeout: int = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _container_running() is running:
            return
        time.sleep(1)
    state = "running" if running else "stopped"
    raise RuntimeError(f"Home Assistant did not reach {state} within {timeout}s")


def _alarm_pin(vault: dict[str, Any]) -> str:
    try:
        pin = vault["homeassistant_alarm"]["pin"]
    except (KeyError, TypeError) as exc:
        raise AlarmPinError(
            "config/secrets.enc.yml is missing homeassistant_alarm.pin"
        ) from exc
    return normalize_pin(str(pin))


def sync() -> int:
    """Synchronize the SOPS PIN into Alarmo."""
    pin = _alarm_pin(read_vault(VAULT_PATH))
    storage: dict[str, Any] = json.loads(_read_remote(STORAGE_PATH))
    user = find_user(storage, name=USER_NAME)

    if pin_matches(pin, user.get("code", "")):
        print(f"Alarm PIN already matches SOPS for {USER_NAME}.")
        return 0

    pin_hash = hash_pin(pin)
    updated = update_user_pin(
        storage,
        name=USER_NAME,
        pin_hash=pin_hash,
        pin_length=len(pin),
    )
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    backup_path = f"{STORAGE_PATH}.bak-{timestamp}"

    _ssh(
        f"cp {shlex.quote(STORAGE_PATH)} {shlex.quote(backup_path)}",
    )
    _ssh("ha core stop")
    _wait_for_container(False)
    try:
        _write_remote(STORAGE_PATH, json.dumps(updated, indent=2) + "\n")
    except Exception:
        _ssh("ha core start")
        _wait_for_container(True)
        raise

    _ssh("ha core start")
    _wait_for_container(True)

    verify_storage: dict[str, Any] = json.loads(_read_remote(STORAGE_PATH))
    verify_user = find_user(verify_storage, user_id=user["user_id"])
    if verify_user.get("code") != pin_hash:
        raise RuntimeError("Alarm PIN hash verification failed after restart")

    print(
        f"Alarm PIN synced from SOPS for {USER_NAME} ({len(pin)} digits); "
        f"HA restarted. Backup: {backup_path}"
    )
    return 0


def main() -> int:
    """Run the sync and report errors without exposing secrets."""
    try:
        return sync()
    except (
        AlarmPinError,
        FileNotFoundError,
        json.JSONDecodeError,
        KeyError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"Alarm PIN sync failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

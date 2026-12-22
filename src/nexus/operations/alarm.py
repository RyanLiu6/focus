"""Alarmo PIN synchronization helpers."""

from __future__ import annotations

import base64
import binascii
import copy
from typing import Any, cast

import bcrypt

BCRYPT_ROUNDS = 10


class AlarmPinError(ValueError):
    """Raised when the Alarmo PIN configuration is invalid."""


def normalize_pin(pin: str) -> str:
    """Validate and return a 4-8 digit Alarmo PIN."""
    normalized = pin.strip()
    if not normalized.isdigit() or not 4 <= len(normalized) <= 8:
        raise AlarmPinError("Alarm PIN must be 4-8 digits")
    return normalized


def hash_pin(pin: str) -> str:
    """Hash a PIN the way Alarmo stores it (base64-encoded bcrypt)."""
    normalized = normalize_pin(pin)
    hashed = bcrypt.hashpw(
        normalized.encode("utf-8"),
        bcrypt.gensalt(rounds=BCRYPT_ROUNDS),
    )
    return base64.b64encode(hashed).decode("ascii")


def pin_matches(pin: str, stored_hash: str) -> bool:
    """Return True if the PIN matches the stored base64 bcrypt hash."""
    try:
        decoded = base64.b64decode(stored_hash)
        return bool(bcrypt.checkpw(pin.encode("utf-8"), decoded))
    except (binascii.Error, TypeError, ValueError):
        return False


def find_user(
    storage: dict[str, Any],
    *,
    name: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Return an Alarmo user selected by name or user ID."""
    users = cast(list[dict[str, Any]], storage.get("data", {}).get("users", []))
    for user in users:
        if name is not None and user.get("name") == name:
            return user
        if user_id is not None and user.get("user_id") == user_id:
            return user
    selector = f"name {name!r}" if name is not None else f"ID {user_id!r}"
    raise AlarmPinError(f"Alarmo user with {selector} not found")


def update_user_pin(
    storage: dict[str, Any],
    *,
    name: str,
    pin_hash: str,
    pin_length: int,
) -> dict[str, Any]:
    """Return a copy of Alarmo storage with the selected user's PIN changed."""
    updated = copy.deepcopy(storage)
    user = find_user(updated, name=name)
    user["code"] = pin_hash
    user["code_format"] = "number"
    user["code_length"] = pin_length
    return updated

"""Tests for Alarmo PIN synchronization helpers."""

from __future__ import annotations

import copy

import pytest

from nexus.operations.alarm import (
    AlarmPinError,
    find_user,
    hash_pin,
    normalize_pin,
    pin_matches,
    update_user_pin,
)


@pytest.fixture
def storage() -> dict:
    return {
        "data": {
            "users": [
                {
                    "user_id": "human",
                    "name": "Ryan",
                    "enabled": True,
                    "code": "old-human-hash",
                    "code_format": "number",
                    "code_length": 4,
                    "can_arm": True,
                    "can_disarm": True,
                },
                {
                    "user_id": "automation",
                    "name": "Automation 07:00",
                    "enabled": True,
                    "code": "automation-hash",
                    "code_format": "text",
                    "code_length": 32,
                    "can_arm": False,
                    "can_disarm": True,
                },
            ]
        }
    }


def test_normalize_pin_accepts_digits() -> None:
    assert normalize_pin(" 2326 ") == "2326"
    assert normalize_pin("12345678") == "12345678"


@pytest.mark.parametrize("pin", ["123", "123456789", "abcd", "", "12 34"])
def test_normalize_pin_rejects_invalid(pin: str) -> None:
    with pytest.raises(AlarmPinError):
        normalize_pin(pin)


def test_hash_pin_round_trip() -> None:
    hashed = hash_pin("2326")
    assert pin_matches("2326", hashed)
    assert not pin_matches("2327", hashed)
    assert not pin_matches("2326", "not-a-hash")


def test_update_user_pin_preserves_other_users(storage: dict) -> None:
    original = copy.deepcopy(storage)
    updated = update_user_pin(
        storage,
        name="Ryan",
        pin_hash="new-human-hash",
        pin_length=4,
    )

    human = find_user(updated, name="Ryan")
    automation = find_user(updated, name="Automation 07:00")
    assert human["code"] == "new-human-hash"
    assert human["code_format"] == "number"
    assert human["code_length"] == 4
    assert automation["code"] == "automation-hash"
    assert storage == original


def test_find_user_missing_raises(storage: dict) -> None:
    with pytest.raises(AlarmPinError):
        find_user(storage, name="Missing")

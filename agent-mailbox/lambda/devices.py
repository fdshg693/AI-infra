"""Devices and their tokens: ``<device name>.<256 random bits>``, stored as SHA-256 only."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from datetime import datetime

import store
from errors import ApiError

_TOKEN = re.compile(r"([a-z0-9][a-z0-9-]{0,39})\.[A-Za-z0-9_-]{43}")
LAST_USED_STEP_SECONDS = 3600


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _issue(name: str) -> str:
    return f"{name}.{secrets.token_urlsafe(32)}"


def authenticate(authorization: str) -> str:
    """The device of a ``Bearer`` token. Failures are not logged: anyone can cause them."""

    refused = ApiError(401, "unauthorized", "missing, unknown or revoked device token")
    scheme, _, token = authorization.partition(" ")
    match = _TOKEN.fullmatch(token)
    if scheme.lower() != "bearer" or not match:
        raise refused  # before DynamoDB is read
    device = store.get_device(match[1])
    known = (device or {}).get("token_hash", "")
    if not hmac.compare_digest(_hash(token), known) or device.get("revoked_at"):
        raise refused
    _touch(device)
    return device["name"]


def _touch(device: dict) -> None:
    """Record the last use, at most once an hour to save writes."""

    last = device.get("last_used_at")
    if last is None or time.time() - datetime.fromisoformat(last).timestamp() > (
        LAST_USED_STEP_SECONDS
    ):
        store.update_device(device["name"], last_used_at=store.timestamp())


def view(device: dict) -> dict:
    return {
        key: device.get(key)
        for key in ("name", "created_at", "token_issued_at", "last_used_at", "revoked_at")
    }


def listing() -> dict:
    return {"devices": [view(device) for device in store.list_devices()]}


def register(name: str) -> dict:
    token, now = _issue(name), store.timestamp()
    device = {
        "name": name,
        "token_hash": _hash(token),
        "created_at": now,
        "token_issued_at": now,
    }
    if not store.create_device(device):
        raise ApiError(409, "device_exists", "the device exists; reissue its token instead")
    return {"device": view(device), "token": token}


def _unknown() -> ApiError:
    return ApiError(404, "not_found", "no such device")


def reissue(name: str) -> dict:
    """A new token. The old one stops working, and a revoked device works again."""

    token = _issue(name)
    if not store.update_device(
        name, token_hash=_hash(token), token_issued_at=store.timestamp(), revoked_at=None
    ):
        raise _unknown()
    return {"device": {"name": name}, "token": token}


def revoke(name: str) -> dict:
    if not store.update_device(name, revoked_at=store.timestamp()):
        raise _unknown()
    return {"device": {"name": name}}


def require_active(name: str) -> None:
    """A typo in a target would otherwise wait forever for a device that does not exist."""

    device = store.get_device(name)
    if device is None or device.get("revoked_at"):
        raise ApiError(400, "unknown_device", "target.device: no such active device")

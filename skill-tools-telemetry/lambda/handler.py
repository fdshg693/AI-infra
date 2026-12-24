"""Ingest API for skill-tools telemetry: ``POST /v1/ingest`` behind a Lambda Function URL.

Everything that can be refused is refused before DynamoDB is touched, because a
conditional write is billed even when its condition fails. Refusals that anyone
can trigger in bulk are not logged, and request contents are never logged.

Responses (JSON):

- 202 ``{accepted, duplicate, rejected: [{index, id, error}]}``: every record of
  the batch is settled. Rejected records are invalid and must not be resent.
- 400 / 413: the request itself is malformed, has too many records, or is too large.
- 403: wrong ingest key. 404 / 405: wrong path / method.
- 429: the daily write limit is reached (Lambda itself also answers 429 when the
  reserved concurrency is used up, with another body). 500: storage error. Resend
  later; writes are idempotent.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import logging
import os
import re
import time
from datetime import UTC, datetime

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

PATH = "/v1/ingest"
SCHEMA_VERSION = 1
MAX_BODY_BYTES = 64 * 1024
MAX_RECORDS = 50
MAX_FB_BODY_BYTES = 32 * 1024
WRITE_UNIT_BYTES = 1024
MIN_AT = 1_704_067_200  # 2024-01-01T00:00:00Z
MAX_FUTURE_SECONDS = 86_400
DAY_SECONDS = 86_400
QUOTA_TTL_DAYS = 3

TABLE_NAME = os.environ["TABLE_NAME"]
INGEST_KEY = os.environ["INGEST_KEY"]
DAILY_WRITE_UNITS = int(os.environ["DAILY_WRITE_UNITS"])
EVENT_TTL_DAYS = int(os.environ["EVENT_TTL_DAYS"])

logger = logging.getLogger()
# Created at import: the init phase is the cheapest place for it. The timeouts
# keep one stuck call from using up the function timeout (5 s).
dynamodb = boto3.client(
    "dynamodb",
    config=Config(connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 2}),
)

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_EVENT_KINDS = ("skill", "hook", "template")
_FB_KINDS = ("skill", "tool", "workflow", "hook", "template")

# name -> (required, maximum UTF-8 bytes)
_COMMON_TEXT = {
    "user": (False, 256),
    "cli_version": (True, 64),
    "os": (True, 32),
    "python": (True, 16),
    "source": (False, 200),
}
_TYPE_TEXT = {
    "event": {
        "operation": (True, 32),
        "target": (True, 512),
        "version": (False, 64),
        "scope": (True, 32),
        "mode": (False, 32),
        "agent": (False, 64),
        "project": (False, 64),
    },
    "fb": {
        "target": (True, 512),
        "folder": (True, 256),
        "version": (False, 64),
        "installed_version": (False, 64),
        "title": (True, 1024),
        "body": (True, MAX_FB_BODY_BYTES),
    },
}
_KINDS = {"event": _EVENT_KINDS, "fb": _FB_KINDS}

# UTC day whose limit this execution environment has already seen reached.
_exhausted_day: str | None = None


class Invalid(Exception):
    """A record or request is invalid; the message names the field, never its value."""


def _text(record: dict, name: str, required: bool, limit: int) -> str | None:
    value = record.get(name)
    if value is None:
        if required:
            raise Invalid(f"{name}: required")
        return None
    if not isinstance(value, str) or (required and not value):
        raise Invalid(
            f"{name}: must be a non-empty string" if required else f"{name}: must be a string"
        )
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise Invalid(f"{name}: not valid Unicode") from None
    if size > limit:
        raise Invalid(f"{name}: longer than {limit} bytes")
    return value


def _uuid(record: dict, name: str) -> str:
    value = record.get(name)
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise Invalid(f"{name}: must be a lowercase UUID")
    return value


def build_item(record: object, now: float) -> dict:
    """Validate one record and return its DynamoDB item. Unknown fields are dropped."""

    if not isinstance(record, dict):
        raise Invalid("record: must be an object")
    schema = record.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise Invalid("schema: unsupported")
    record_id = _uuid(record, "id")
    install_id = _uuid(record, "install_id")
    record_type = record.get("type")
    if not isinstance(record_type, str) or record_type not in _TYPE_TEXT:
        raise Invalid("type: unsupported")
    kind = record.get("kind")
    if kind not in _KINDS[record_type]:
        raise Invalid("kind: unsupported")
    at = record.get("at")
    # The range check also refuses NaN and infinities.
    if (
        isinstance(at, bool)
        or not isinstance(at, (int, float))
        or not MIN_AT <= at <= now + MAX_FUTURE_SECONDS
    ):
        raise Invalid("at: out of range")
    at = int(at)

    item = {"schema": {"N": str(schema)}, "at": {"N": str(at)}, "received_at": {"N": str(int(now))}}
    texts = {"id": record_id, "install_id": install_id, "type": record_type, "kind": kind}
    for name, (required, limit) in (_COMMON_TEXT | _TYPE_TEXT[record_type]).items():
        value = _text(record, name, required, limit)
        if value is not None:
            texts[name] = value
    texts["pk"] = f"{record_type}#{texts['target']}"
    texts["sk"] = f"{datetime.fromtimestamp(at, UTC):%Y-%m-%dT%H:%M:%SZ}#{record_id}"
    item.update({name: {"S": value} for name, value in texts.items()})

    if record_type == "fb":
        truncated = record.get("body_truncated", False)
        if not isinstance(truncated, bool):
            raise Invalid("body_truncated: must be a boolean")
        item["body_truncated"] = {"BOOL": truncated}
    else:
        item["expires_at"] = {"N": str(int(now) + EVENT_TTL_DAYS * DAY_SECONDS)}
    return item


def write_units(item: dict) -> int:
    """DynamoDB write units of an item: 1 KB steps over names and values (rounded up)."""

    size = 0
    for name, typed in item.items():
        size += len(name.encode("utf-8"))
        # Numbers take at most 21 bytes, booleans 1.
        size += len(typed["S"].encode("utf-8")) if "S" in typed else 21
    return -(-size // WRITE_UNIT_BYTES)


def _is_conditional_failure(error: ClientError) -> bool:
    return error.response["Error"]["Code"] == "ConditionalCheckFailedException"


def reserve(units: int, now: float) -> bool:
    """Add ``units`` to the day's counter; False (nothing added) when that exceeds the limit."""

    global _exhausted_day
    day = f"{datetime.fromtimestamp(now, UTC):%Y-%m-%d}"
    if _exhausted_day == day:
        return False
    if units <= DAILY_WRITE_UNITS:
        try:
            dynamodb.update_item(
                TableName=TABLE_NAME,
                Key={"pk": {"S": f"quota#{day}"}, "sk": {"S": "write_units"}},
                UpdateExpression="SET expires_at = :expires ADD write_units :units",
                ConditionExpression="attribute_not_exists(write_units) OR write_units <= :room",
                ExpressionAttributeValues={
                    ":units": {"N": str(units)},
                    ":room": {"N": str(DAILY_WRITE_UNITS - units)},
                    ":expires": {"N": str(int(now) + QUOTA_TTL_DAYS * DAY_SECONDS)},
                },
            )
            return True
        except ClientError as error:
            if not _is_conditional_failure(error):
                raise
    _exhausted_day = day
    # At most once a day per execution environment.
    logger.warning("daily write limit reached")
    return False


def put(item: dict) -> bool:
    """Write an item once; False when the same record is already stored."""

    try:
        dynamodb.put_item(
            TableName=TABLE_NAME, Item=item, ConditionExpression="attribute_not_exists(pk)"
        )
    except ClientError as error:
        if _is_conditional_failure(error):
            return False
        raise
    return True


def _response(status: int, payload: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(payload),
    }


def _error(status: int, message: str) -> dict:
    return _response(status, {"error": message})


def _parse(raw: bytes) -> list:
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise Invalid("body: not valid JSON") from None
    records = payload.get("records") if isinstance(payload, dict) else None
    if not isinstance(records, list) or not records:
        raise Invalid("records: must be a non-empty array")
    if len(records) > MAX_RECORDS:
        raise Invalid(f"records: more than {MAX_RECORDS}")
    return records


def lambda_handler(event: dict, context: object) -> dict:
    if event.get("rawPath") != PATH:
        return _error(404, "not found")
    if event["requestContext"]["http"]["method"] != "POST":
        return _error(405, "method not allowed")
    # Function URLs lowercase header names.
    key = event.get("headers", {}).get("x-ingest-key", "")
    if not hmac.compare_digest(key.encode("utf-8", "replace"), INGEST_KEY.encode("utf-8")):
        return _error(403, "forbidden")

    try:
        body = event.get("body") or ""
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(body)
        else:
            raw = body.encode("utf-8")
    except (binascii.Error, UnicodeEncodeError):
        return _error(400, "body: cannot be decoded")
    if len(raw) > MAX_BODY_BYTES:
        return _error(413, f"body: larger than {MAX_BODY_BYTES} bytes")
    try:
        records = _parse(raw)
    except Invalid as error:
        return _error(400, str(error))

    now = time.time()
    items, rejected = [], []
    for index, record in enumerate(records):
        try:
            items.append(build_item(record, now))
        except Invalid as error:
            record_id = record.get("id") if isinstance(record, dict) else None
            valid_id = isinstance(record_id, str) and _UUID.fullmatch(record_id)
            rejected.append(
                {"index": index, "id": record_id if valid_id else None, "error": str(error)}
            )

    accepted = 0
    if items:
        try:
            if not reserve(sum(write_units(item) for item in items), now):
                return _error(429, "daily limit reached")
            accepted = sum(put(item) for item in items)
        except (BotoCoreError, ClientError) as error:
            # The type only: messages can quote request contents.
            logger.error("storage error: %s", type(error).__name__)
            return _error(500, "storage error")
        logger.info(
            "accepted=%d duplicate=%d rejected=%d",
            accepted,
            len(items) - accepted,
            len(rejected),
        )
    return _response(
        202, {"accepted": accepted, "duplicate": len(items) - accepted, "rejected": rejected}
    )

"""Receive OTLP/HTTP logs (``POST /v1/logs``, JSON) behind a Lambda Function URL and keep them in S3.

The body is stored exactly as received (gzip); ``scripts/`` interprets it when reading.
Refusals that anyone can trigger in bulk are not logged, and bodies and headers never are.

Responses follow OTLP/HTTP, where clients resend only after 429, 502, 503 and 504:

- 200 ``{}``: the body is stored, now or by an earlier delivery of the same body.
- 404 / 405 / 401 / 415 / 413 / 400: wrong path, method, token, format, size or JSON.
  Resending cannot help.
- 503: S3 failed even after the retries here. Lambda itself answers 429 when the reserved
  concurrency is used up, and 502 when this function crashes.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import logging
import os
from datetime import UTC, datetime

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

PATH = "/v1/logs"
MAX_BODY_BYTES = 2 * 1024 * 1024
CONFLICT_ATTEMPTS = 3

BUCKET_NAME = os.environ["BUCKET_NAME"]
TOKEN_SHA256S = os.environ["TOKEN_SHA256S"].split(",")

logger = logging.getLogger()
# Created at import: the init phase is the cheapest place for it. Codex does not resend, so
# short failures are retried here; the worst case stays below the function timeout (15 s).
s3 = boto3.client(
    "s3",
    config=Config(
        connect_timeout=1, read_timeout=2, retries={"mode": "standard", "total_max_attempts": 3}
    ),
)


def _response(status: int, payload: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(payload),
    }


def _error(status: int, message: str) -> dict:
    return _response(status, {"message": message})


def _authorized(header: str) -> bool:
    scheme, _, token = header.partition(" ")
    digest = hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
    # Compare with every hash, so the time does not tell which one matched.
    matches = [hmac.compare_digest(digest, known) for known in TOKEN_SHA256S]
    return scheme.lower() == "bearer" and any(matches)


def _is_json(headers: dict) -> bool:
    content_type = headers.get("content-type", "").partition(";")[0].strip().lower()
    encoding = headers.get("content-encoding", "identity").strip().lower()
    return content_type == "application/json" and encoding == "identity"


def store(raw: bytes) -> None:
    """Write the body once. The same body has the same key, so a resend adds nothing."""

    key = f"otlp/{datetime.now(UTC):%Y/%m/%d}/{hashlib.sha256(raw).hexdigest()}.json.gz"
    body = gzip.compress(raw, mtime=0)
    for attempt in range(1, CONFLICT_ATTEMPTS + 1):
        try:
            s3.put_object(
                Bucket=BUCKET_NAME,
                Key=key,
                Body=body,
                ContentType="application/gzip",
                IfNoneMatch="*",
            )
            return
        except ClientError as error:
            code = error.response["Error"]["Code"]
            if code == "PreconditionFailed":
                return
            # Another delivery of the same body is being written right now.
            if code != "ConditionalRequestConflict" or attempt == CONFLICT_ATTEMPTS:
                raise


def lambda_handler(event: dict, context: object) -> dict:
    if event.get("rawPath") != PATH:
        return _error(404, "not found")
    if event["requestContext"]["http"]["method"] != "POST":
        return _error(405, "method not allowed")
    # Function URLs lowercase header names.
    headers = event.get("headers", {})
    if not _authorized(headers.get("authorization", "")):
        return _error(401, "unauthorized")
    if not _is_json(headers):
        return _error(415, "only uncompressed application/json is supported")

    body = event.get("body") or ""
    try:
        raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode("utf-8")
    except ValueError:
        return _error(400, "body cannot be decoded")
    if len(raw) > MAX_BODY_BYTES:
        return _error(413, f"body is larger than {MAX_BODY_BYTES} bytes")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return _error(400, "body is not valid JSON")
    resource_logs = payload.get("resourceLogs") if isinstance(payload, dict) else None
    if not isinstance(resource_logs, list):
        return _error(400, "resourceLogs must be an array")

    try:
        store(raw)
    except (BotoCoreError, ClientError) as error:
        # The type only: messages can quote request contents.
        logger.error("storage error: %s", type(error).__name__)
        return _error(503, "storage error")
    logger.info("stored resource_logs=%d bytes=%d", len(resource_logs), len(raw))
    return _response(200, {})

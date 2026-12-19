"""DynamoDB access. One table; everything about a request shares its partition.

=================  ==============================  =====================================
pk                 sk                              index_pk / index_sk (index "lookup")
=================  ==============================  =====================================
``request#<id>``   ``meta``                        ``status#<status>`` / updated_at#id
``request#<id>``   ``message#<id>``                -
``request#<id>``   ``unread#<inbox>#<msg>#<repo>``  ``inbox#<inbox>`` / created_at#msg
``device``         ``<name>``                      -
=================  ==============================  =====================================

TTL deletes late, so a request past ``expires_at`` is treated as gone on every read.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config
from botocore.exceptions import ClientError

TABLE_NAME = os.environ["TABLE_NAME"]
INDEX_NAME = "lookup"

# Created at import: the init phase is the cheapest place for it.
client = boto3.client(
    "dynamodb",
    config=Config(connect_timeout=1, read_timeout=2, retries={"total_max_attempts": 3}),
)
_serialize = TypeSerializer().serialize
_deserialize = TypeDeserializer().deserialize


class Conflict(Exception):
    """Another write got in between. Read again and decide again."""


def timestamp() -> str:
    """Now, as fixed-width UTC text that sorts by time."""

    return f"{datetime.fromtimestamp(time.time(), UTC):%Y-%m-%dT%H:%M:%S.%fZ}"


def _plain(value: object) -> object:
    if isinstance(value, Decimal):
        return int(value)
    if isinstance(value, dict):
        return {name: _plain(inner) for name, inner in value.items()}
    return value


def _load(item: dict) -> dict:
    return {name: _plain(_deserialize(typed)) for name, typed in item.items()}


def _dump(item: dict) -> dict:
    return {name: _serialize(value) for name, value in item.items() if value is not None}


def is_live(request: dict) -> bool:
    return request.get("expires_at") is None or request["expires_at"] > time.time()


def _query(**arguments: object) -> Iterator[dict]:
    while True:
        page = client.query(TableName=TABLE_NAME, **arguments)
        yield from map(_load, page["Items"])
        if "LastEvaluatedKey" not in page:
            return
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _key(pk: str, sk: str) -> dict:
    return {"pk": {"S": pk}, "sk": {"S": sk}}


def _is(error: ClientError, code: str) -> bool:
    return error.response["Error"]["Code"] == code


# --- requests ---------------------------------------------------------------------------


def _meta_item(request: dict) -> dict:
    return _dump(
        request
        | {
            "pk": f"request#{request['id']}",
            "sk": "meta",
            "index_pk": f"status#{request['status']}",
            "index_sk": f"{request['updated_at']}#{request['id']}",
        }
    )


def partition(request_id: str) -> list[dict]:
    return list(
        _query(
            KeyConditionExpression="pk = :pk",
            ExpressionAttributeValues={":pk": {"S": f"request#{request_id}"}},
            ConsistentRead=True,
        )
    )


def get_request(request_id: str) -> dict | None:
    found = client.get_item(
        TableName=TABLE_NAME, Key=_key(f"request#{request_id}", "meta"), ConsistentRead=True
    )
    request = _load(found["Item"]) if "Item" in found else None
    return request if request and is_live(request) else None


def get_message(request_id: str, message_id: str) -> dict | None:
    found = client.get_item(
        TableName=TABLE_NAME,
        Key=_key(f"request#{request_id}", f"message#{message_id}"),
        ConsistentRead=True,
    )
    return _load(found["Item"]) if "Item" in found else None


def create_request(request: dict) -> bool:
    """False when the ID is already taken."""

    try:
        client.put_item(
            TableName=TABLE_NAME,
            Item=_meta_item(request | {"revision": 1}),
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as error:
        if _is(error, "ConditionalCheckFailedException"):
            return False
        raise
    return True


def commit(
    before: dict, after: dict, message: dict | None = None, unread: tuple[dict, ...] = ()
) -> None:
    """Replace ``before`` with ``after``, with its message and unread entries, or raise Conflict.

    ``revision`` changes on every write, so this is a compare-and-set of the whole request.
    """

    pk = f"request#{before['id']}"
    puts = [
        {
            "TableName": TABLE_NAME,
            "Item": _meta_item(after | {"revision": before["revision"] + 1}),
            "ConditionExpression": "revision = :revision AND #status = :status",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":revision": {"N": str(before["revision"])},
                ":status": {"S": before["status"]},
            },
        }
    ]
    if message:
        items = [message | {"pk": pk, "sk": f"message#{message['id']}"}]
        for entry in unread:
            items.append(
                entry
                | {
                    "pk": pk,
                    "sk": f"unread#{entry['inbox']}#{message['id']}#{entry['repo'] or ''}",
                    "index_pk": f"inbox#{entry['inbox']}",
                    "index_sk": f"{message['created_at']}#{message['id']}",
                }
            )
        puts += [
            {
                "TableName": TABLE_NAME,
                "Item": _dump(item),
                "ConditionExpression": "attribute_not_exists(pk)",
            }
            for item in items
        ]
    try:
        client.transact_write_items(TransactItems=[{"Put": put} for put in puts])
    except ClientError as error:
        reasons = {reason.get("Code") for reason in error.response.get("CancellationReasons", [])}
        if _is(error, "TransactionCanceledException") and reasons & {
            "ConditionalCheckFailed",
            "TransactionConflict",
        }:
            raise Conflict from None
        raise


def sync_expiry(request_id: str) -> None:
    """Give every item of the request the expiry of the request itself. Safe to repeat."""

    items = partition(request_id)
    meta = next((item for item in items if item["sk"] == "meta"), None)
    if meta is None:
        return
    wanted = meta.get("expires_at")
    for item in items:
        if item.get("expires_at") == wanted:
            continue
        change = (
            {"UpdateExpression": "REMOVE expires_at"}
            if wanted is None
            else {
                "UpdateExpression": "SET expires_at = :at",
                "ExpressionAttributeValues": {":at": {"N": str(wanted)}},
            }
        )
        try:
            client.update_item(
                TableName=TABLE_NAME,
                Key=_key(item["pk"], item["sk"]),
                ConditionExpression="attribute_exists(pk)",
                **change,
            )
        except ClientError as error:
            # An unread entry that was read meanwhile must not come back.
            if not _is(error, "ConditionalCheckFailedException"):
                raise


def delete_request(request_id: str) -> None:
    """Delete the request first: without it no reply can be added behind the sweep."""

    client.delete_item(TableName=TABLE_NAME, Key=_key(f"request#{request_id}", "meta"))
    delete_items(partition(request_id))


def delete_items(items: list[dict]) -> None:
    for item in items:
        client.delete_item(TableName=TABLE_NAME, Key=_key(item["pk"], item["sk"]))


def by_status(status: str, before: str | None = None) -> Iterator[dict]:
    """Requests without their body, latest change first. ``before`` is an ``index_sk``."""

    condition, values = "index_pk = :pk", {":pk": {"S": f"status#{status}"}}
    if before:
        condition += " AND index_sk < :before"
        values[":before"] = {"S": before}
    found = _query(
        IndexName=INDEX_NAME,
        KeyConditionExpression=condition,
        ExpressionAttributeValues=values,
        ScanIndexForward=False,
    )
    return filter(is_live, found)


def unread_in(inbox: str) -> list[dict]:
    """Unread entries of an inbox, oldest first."""

    return list(
        _query(
            IndexName=INDEX_NAME,
            KeyConditionExpression="index_pk = :pk",
            ExpressionAttributeValues={":pk": {"S": f"inbox#{inbox}"}},
        )
    )


def get_requests(request_ids: list[str]) -> dict[str, dict]:
    """Live requests by ID; missing and expired ones are left out."""

    found = {}
    for start in range(0, len(request_ids), 100):
        pending = {
            TABLE_NAME: {
                "Keys": [
                    _key(f"request#{request_id}", "meta")
                    for request_id in request_ids[start : start + 100]
                ]
            }
        }
        while pending:
            page = client.batch_get_item(RequestItems=pending)
            for item in map(_load, page["Responses"].get(TABLE_NAME, [])):
                if is_live(item):
                    found[item["id"]] = item
            pending = page.get("UnprocessedKeys")
    return found


# --- devices ----------------------------------------------------------------------------


def get_device(name: str) -> dict | None:
    found = client.get_item(TableName=TABLE_NAME, Key=_key("device", name))
    return _load(found["Item"]) if "Item" in found else None


def list_devices() -> list[dict]:
    return list(
        _query(
            KeyConditionExpression="pk = :pk",
            ExpressionAttributeValues={":pk": {"S": "device"}},
            ConsistentRead=True,
        )
    )


def create_device(device: dict) -> bool:
    """False when the name is already taken."""

    try:
        client.put_item(
            TableName=TABLE_NAME,
            Item=_dump(device | {"pk": "device", "sk": device["name"]}),
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as error:
        if _is(error, "ConditionalCheckFailedException"):
            return False
        raise
    return True


def update_device(name: str, **changes: str | None) -> bool:
    """Set attributes (None removes one). False when the device does not exist."""

    sets = [key for key, value in changes.items() if value is not None]
    removes = [key for key, value in changes.items() if value is None]
    expression = ""
    if sets:
        expression += "SET " + ", ".join(f"{key} = :{key}" for key in sets)
    if removes:
        expression += " REMOVE " + ", ".join(removes)
    values = {f":{key}": {"S": changes[key]} for key in sets}
    try:
        client.update_item(
            TableName=TABLE_NAME,
            Key=_key("device", name),
            UpdateExpression=expression.strip(),
            ConditionExpression="attribute_exists(pk)",
            **({"ExpressionAttributeValues": values} if values else {}),
        )
    except ClientError as error:
        if _is(error, "ConditionalCheckFailedException"):
            return False
        raise
    return True

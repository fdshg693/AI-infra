"""DynamoDB access. One table; everything about a request shares its partition.

=================  ==============================  =====================================
pk                 sk                              index_pk / index_sk (index "lookup")
=================  ==============================  =====================================
``request#<id>``   ``meta``                        ``status#<status>`` / updated_at#id
``request#<id>``   ``message#<id>``                -
``request#<id>``   ``notice``                      ``notice#<human|other>`` / from#msg
``issue#<id>``     ``meta``                        ``issue#<status>`` / updated_at#id
``issue#<id>``     ``request#<request id>``        -
``device``         ``<name>``                      -
=================  ==============================  =====================================

The notice is the unread last message of the request, if any: one at most, replaced together
with the request. ``from`` is the time from which it is shown.

A request belongs to one issue at most. Its ``issue_id``, the ``request#`` item of the issue and
the issue's ``member_count`` change in one transaction. That item has the expiry of the request.

TTL deletes late, so a request past ``expires_at`` is treated as gone on every read.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config
from botocore.exceptions import ClientError
from errors import busy

TABLE_NAME = os.environ["TABLE_NAME"]
INDEX_NAME = "lookup"
KEEP = object()  # for ``commit``: leave the notice as it is
MAX_ATTEMPTS = 5
MAX_MEMBERS = 200  # requests of one issue, to keep its detail below the limit of Lambda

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


def _items(pk: str) -> list[dict]:
    return list(
        _query(
            KeyConditionExpression="pk = :pk",
            ExpressionAttributeValues={":pk": {"S": pk}},
            ConsistentRead=True,
        )
    )


def _item(pk: str, sk: str) -> dict | None:
    found = client.get_item(TableName=TABLE_NAME, Key=_key(pk, sk), ConsistentRead=True)
    return _load(found["Item"]) if "Item" in found else None


def partition(request_id: str) -> list[dict]:
    return _items(f"request#{request_id}")


def get_request(request_id: str) -> dict | None:
    request = _item(f"request#{request_id}", "meta")
    return request if request and is_live(request) else None


def get_message(request_id: str, message_id: str) -> dict | None:
    return _item(f"request#{request_id}", f"message#{message_id}")


def get_notice(request_id: str) -> dict | None:
    return _item(f"request#{request_id}", "notice")


def _transact(changes: list[dict]) -> None:
    """All of the changes, or Conflict when a condition does not hold."""

    try:
        client.transact_write_items(TransactItems=changes)
    except ClientError as error:
        reasons = {reason.get("Code") for reason in error.response.get("CancellationReasons", [])}
        if _is(error, "TransactionCanceledException") and reasons & {
            "ConditionalCheckFailed",
            "TransactionConflict",
        }:
            raise Conflict from None
        raise


def create_request(request: dict) -> bool:
    """False when the ID is already taken. With an ``issue_id`` it joins the issue as well,
    and a taken ID, a missing issue and a full one are all a Conflict."""

    if request.get("issue_id"):
        put = {
            "TableName": TABLE_NAME,
            "Item": _meta_item(request | {"revision": 1}),
            "ConditionExpression": "attribute_not_exists(pk)",
        }
        _transact([{"Put": put}, *_join(request)])
        return True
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
    before: dict,
    after: dict,
    message: dict | None = None,
    notice: dict | object | None = KEEP,
    *,
    replace: bool = False,
    remove: str | None = None,
    notice_of: str | None = None,
) -> None:
    """Replace ``before`` with ``after``, add its message and replace the notice, or raise
    Conflict. ``notice`` None removes the notice.

    ``replace`` makes ``message`` replace an existing message instead of adding one.
    ``remove`` deletes the message of that ID, which must exist. ``notice_of`` writes the
    notice only while it still belongs to that message: the UI or a device may have read it
    outside any transaction, and an unconditional write would make it unread again.

    ``revision`` changes on every write, so this is a compare-and-set of the whole request.
    A changed ``issue_id`` moves the request between the issues in the same transaction.
    """

    pk = f"request#{before['id']}"
    changes = [
        {
            "Put": {
                "TableName": TABLE_NAME,
                "Item": _meta_item(after | {"revision": before["revision"] + 1}),
                "ConditionExpression": "revision = :revision AND #status = :status",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {
                    ":revision": {"N": str(before["revision"])},
                    ":status": {"S": before["status"]},
                },
            }
        }
    ]
    if message:
        changes.append(
            {
                "Put": {
                    "TableName": TABLE_NAME,
                    "Item": _dump(message | {"pk": pk, "sk": f"message#{message['id']}"}),
                    "ConditionExpression": (
                        "attribute_exists(pk)" if replace else "attribute_not_exists(pk)"
                    ),
                }
            }
        )
    if remove:
        changes.append(
            {
                "Delete": {
                    "TableName": TABLE_NAME,
                    "Key": _key(pk, f"message#{remove}"),
                    "ConditionExpression": "attribute_exists(pk)",
                }
            }
        )
    if notice is None:
        changes.append({"Delete": {"TableName": TABLE_NAME, "Key": _key(pk, "notice")}})
    elif notice is not KEEP:
        item = notice | {
            "pk": pk,
            "sk": "notice",
            "index_pk": _notice_pk(notice["target"].get("audience") == "human"),
            "index_sk": f"{notice['from']}#{notice['message_id']}",
        }
        put: dict = {"TableName": TABLE_NAME, "Item": _dump(item)}
        if notice_of:
            put["ConditionExpression"] = "message_id = :mid"
            put["ExpressionAttributeValues"] = {":mid": {"S": notice_of}}
        changes.append({"Put": put})
    if before.get("issue_id") != after.get("issue_id"):
        changes += [*_leave(before), *_join(after)]
    _transact(changes)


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
        values = {}
        condition = "attribute_exists(pk)"
        if item["sk"] == "notice":
            # The next message may have replaced it, with an expiry of its own.
            condition = "message_id = :seen"
            values[":seen"] = {"S": item["message_id"]}
        if wanted is None:
            update = "REMOVE expires_at"
        else:
            update = "SET expires_at = :at"
            values[":at"] = {"N": str(wanted)}
        _change_item(
            client.update_item,
            item,
            UpdateExpression=update,
            ConditionExpression=condition,
            **({"ExpressionAttributeValues": values} if values else {}),
        )
    if meta.get("issue_id"):
        # Moving to another issue takes the expiry along, so a missing item is fine.
        _change_item(
            client.update_item,
            {"pk": f"issue#{meta['issue_id']}", "sk": f"request#{request_id}"},
            UpdateExpression=("REMOVE expires_at" if wanted is None else "SET expires_at = :at"),
            ConditionExpression="attribute_exists(pk)",
            **({"ExpressionAttributeValues": {":at": {"N": str(wanted)}}} if wanted else {}),
        )


def _change_item(operation: Callable, item: dict, **arguments: object) -> bool:
    """Change one item outside a transaction. False when its condition does not hold."""

    for attempt in range(MAX_ATTEMPTS):
        try:
            operation(TableName=TABLE_NAME, Key=_key(item["pk"], item["sk"]), **arguments)
        except ClientError as error:
            if _is(error, "ConditionalCheckFailedException"):
                return False
            if not _is(error, "TransactionConflictException"):
                raise
            time.sleep(0.02 * 2**attempt)
        else:
            return True
    raise busy()


def delete_request(request_id: str) -> None:
    """Delete the request first: without it no reply can be added behind the sweep.

    It leaves its issue in the same transaction.
    """

    for attempt in range(MAX_ATTEMPTS):
        meta = _item(f"request#{request_id}", "meta")
        if meta is None:
            break
        delete: dict = {
            "TableName": TABLE_NAME,
            "Key": _key(meta["pk"], "meta"),
            "ConditionExpression": "attribute_not_exists(issue_id)",
        }
        if meta.get("issue_id"):
            delete["ConditionExpression"] = "issue_id = :issue"
            delete["ExpressionAttributeValues"] = {":issue": {"S": meta["issue_id"]}}
        try:
            _transact([{"Delete": delete}, *_leave(meta)])
            break
        except Conflict:
            time.sleep(0.02 * 2**attempt)
    else:
        raise busy()
    for item in partition(request_id):
        _change_item(client.delete_item, item)


def delete_notice(notice: dict) -> bool:
    """False when another message has replaced it."""

    return _change_item(
        client.delete_item,
        notice,
        ConditionExpression="message_id = :seen",
        ExpressionAttributeValues={":seen": {"S": notice["message_id"]}},
    )


def by_status(status: str, before: str | None = None, *, kind: str = "status") -> Iterator[dict]:
    """Requests (``kind`` ``issue``: issues) without their body, latest change first.

    ``before`` is an ``index_sk``.
    """

    condition, values = "index_pk = :pk", {":pk": {"S": f"{kind}#{status}"}}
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


def _notice_pk(human: bool) -> str:
    return f"notice#{'human' if human else 'other'}"


def notices(*, human: bool, now: str) -> list[dict]:
    """The notices whose time has come."""

    found = _query(
        IndexName=INDEX_NAME,
        KeyConditionExpression="index_pk = :pk AND index_sk < :end",
        ExpressionAttributeValues={
            ":pk": {"S": _notice_pk(human)},
            ":end": {"S": f"{now}$"},  # "$" sorts right after "#"
        },
    )
    # ``from`` is not projected, but it is part of the key.
    return [notice | {"from": notice["index_sk"].partition("#")[0]} for notice in found]


def get_requests(request_ids: list[str], *, consistent: bool = False) -> dict[str, dict]:
    """Live requests by ID; missing and expired ones are left out."""

    found = {}
    request_ids = list(dict.fromkeys(request_ids))  # duplicates are an error for DynamoDB
    for start in range(0, len(request_ids), 100):
        pending = {
            TABLE_NAME: {
                "Keys": [
                    _key(f"request#{request_id}", "meta")
                    for request_id in request_ids[start : start + 100]
                ],
                "ConsistentRead": consistent,
            }
        }
        while pending:
            page = client.batch_get_item(RequestItems=pending)
            for item in map(_load, page["Responses"].get(TABLE_NAME, [])):
                if is_live(item):
                    found[item["id"]] = item
            pending = page.get("UnprocessedKeys")
    return found


# --- issues -----------------------------------------------------------------------------


def get_issue(issue_id: str) -> dict | None:
    return _item(f"issue#{issue_id}", "meta")


def create_issue(issue: dict) -> bool:
    """False when the ID is already taken."""

    item = issue | {
        "pk": f"issue#{issue['id']}",
        "sk": "meta",
        "index_pk": f"issue#{issue['status']}",
        "index_sk": f"{issue['updated_at']}#{issue['id']}",
    }
    try:
        client.put_item(
            TableName=TABLE_NAME,
            Item=_dump(item),
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as error:
        if _is(error, "ConditionalCheckFailedException"):
            return False
        raise
    return True


def update_issue(before: dict, changes: dict) -> bool:
    """Write only ``changes``, which include ``version`` and ``updated_at``. False when the
    version is not that of ``before`` any more.

    ``member_count`` moves with the requests at the same time, so the item is never replaced.
    """

    after = before | changes
    sets = changes | {
        "index_pk": f"issue#{after['status']}",
        "index_sk": f"{after['updated_at']}#{after['id']}",
    }
    return _change_item(
        client.update_item,
        before,
        UpdateExpression="SET " + ", ".join(f"#{name} = :{name}" for name in sets),
        ConditionExpression="#version = :seen",
        ExpressionAttributeNames={f"#{name}": name for name in sets},
        ExpressionAttributeValues=_dump(
            {f":{name}": value for name, value in sets.items()} | {":seen": before["version"]}
        ),
    )


def member_ids(issue_id: str) -> list[str]:
    """The requests of the issue, with those that are gone but not swept yet."""

    items = _items(f"issue#{issue_id}")
    return [item["request_id"] for item in items if item["sk"] != "meta"]


def _join(request: dict) -> list[dict]:
    """The changes that put the request into its issue, if it has one."""

    if not (issue_id := request.get("issue_id")):
        return []
    member = {
        "pk": f"issue#{issue_id}",
        "sk": f"request#{request['id']}",
        "request_id": request["id"],
        "expires_at": request.get("expires_at"),
    }
    return [
        {"Put": {"TableName": TABLE_NAME, "Item": _dump(member)}},
        {
            "Update": {
                "TableName": TABLE_NAME,
                "Key": _key(member["pk"], "meta"),
                "UpdateExpression": "SET member_count = member_count + :one",
                "ConditionExpression": "attribute_exists(pk) AND member_count < :max",
                "ExpressionAttributeValues": {
                    ":one": {"N": "1"},
                    ":max": {"N": str(MAX_MEMBERS)},
                },
            }
        },
    ]


def _leave(request: dict) -> list[dict]:
    """The changes that take the request out of its issue.

    Its item is missing when TTL took it, and the issue when it is being deleted.
    """

    pk, sk = f"issue#{request.get('issue_id')}", f"request#{request['id']}"
    if not request.get("issue_id") or _item(pk, sk) is None:
        return []
    changes: list[dict] = [
        {
            "Delete": {
                "TableName": TABLE_NAME,
                "Key": _key(pk, sk),
                "ConditionExpression": "attribute_exists(pk)",
            }
        }
    ]
    if _item(pk, "meta"):
        changes.append(
            {
                "Update": {
                    "TableName": TABLE_NAME,
                    "Key": _key(pk, "meta"),
                    "UpdateExpression": "SET member_count = member_count - :one",
                    "ConditionExpression": "attribute_exists(pk)",
                    "ExpressionAttributeValues": {":one": {"N": "1"}},
                }
            }
        )
    return changes


def recount_members(issue: dict) -> None:
    """Take expired requests, which left without a word, out of ``member_count``.

    Nothing is written when a request joined or left since ``issue`` was read.
    """

    ids = member_ids(issue["id"])
    # Consistent: a request that has just joined must not look like one that is gone.
    live = get_requests(ids, consistent=True)
    counted = _change_item(
        client.update_item,
        issue,
        UpdateExpression="SET member_count = :count",
        ConditionExpression="member_count = :seen",
        ExpressionAttributeValues={
            ":count": {"N": str(len(live))},
            ":seen": {"N": str(issue["member_count"])},
        },
    )
    if counted:
        # Deleting one of these requests later must not count it down again.
        for request_id in ids:
            if request_id not in live:
                delete_member(issue["id"], request_id)


def delete_member(issue_id: str, request_id: str) -> None:
    """Sweep the item of a request that is gone. ``commit`` moves the living ones."""

    _change_item(client.delete_item, {"pk": f"issue#{issue_id}", "sk": f"request#{request_id}"})


def delete_issue(issue_id: str) -> None:
    """The issue itself. Without it no request can join behind the sweep."""

    _change_item(client.delete_item, {"pk": f"issue#{issue_id}", "sk": "meta"})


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

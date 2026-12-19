"""Operations on requests, shared by the device API and the web UI API."""

from __future__ import annotations

import heapq
import random
import time
from itertools import islice

import devices
import states
import store
from errors import ApiError, invalid
from states import Actor

PREVIEW_CHARS = 500
RETENTION_SECONDS = 90 * 86_400
MAX_REPLIES = 200  # keeps a whole thread below the 6 MB response limit of Lambda
MAX_ATTEMPTS = 6
MAX_INBOX = 50

_SUMMARY = (
    "id",
    "title",
    "preview",
    "target",
    "sender",
    "status",
    "claimer",
    "version",
    "message_count",
    "created_at",
    "updated_at",
    "closed_at",
    "expires_at",
)


def _view(request: dict, *, body: bool = False) -> dict:
    result = {key: request.get(key) for key in _SUMMARY}
    if body:
        result["body"] = request["body"]
        del result["preview"]
    return result


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "no such request")


def _require(request_id: str) -> dict:
    request = store.get_request(request_id)
    if request is None:
        raise _not_found()
    return request


def create(actor: Actor, request_id: str, title: str, body: str, target: dict) -> dict:
    if "device" in target:
        devices.require_active(target["device"])
    now = store.timestamp()
    request = {
        "id": request_id,
        "title": title,
        "body": body,
        "preview": body[:PREVIEW_CHARS],
        "target": target,
        "sender": actor.party(),
        "status": states.OPEN,
        "version": 1,
        "message_count": 0,
        "created_at": now,
        "updated_at": now,
    }
    if not store.create_request(request):
        # A resend of the same request, unless somebody else used the ID.
        request = _require(request_id)
        if not actor.wrote(request["sender"]):
            raise ApiError(409, "id_conflict", "the request ID is already used")
    return {"request": _view(request, body=True)}


def detail(request_id: str) -> dict:
    items = store.partition(request_id)
    meta = next((item for item in items if item["sk"] == "meta"), None)
    if meta is None or not store.is_live(meta):
        raise _not_found()
    messages = [item for item in items if item["sk"].startswith("message#")]
    messages.sort(key=lambda message: (message["created_at"], message["id"]))
    return {
        "request": _view(meta, body=True),
        "messages": [
            {key: message.get(key) for key in ("id", "kind", "author", "body", "created_at")}
            for message in messages
        ],
    }


def listing(
    actor: Actor,
    statuses: list[str],
    repo: str | None,
    device: str | None,
    limit: int,
    cursor: str | None,
) -> dict:
    """Latest change first. ``repo`` and ``device`` match the target, sender or claimer."""

    def wanted(request: dict) -> bool:
        sides = [request["target"], request["sender"], request.get("claimer") or {}]
        return (repo is None or any(side.get("repo") == repo for side in sides)) and (
            device is None or any(side.get("device") == device for side in sides)
        )

    merged = heapq.merge(
        *(store.by_status(status, cursor) for status in statuses),
        key=lambda request: request["index_sk"],
        reverse=True,
    )
    found = list(islice(filter(wanted, merged), limit + 1))
    page = [_view(request) for request in found[:limit]]
    if actor.device is None and page:
        unread = {entry["request_id"] for entry in store.unread_in("web")}
        for request in page:
            request["unread"] = request["id"] in unread
    return {
        "requests": page,
        "next_cursor": found[limit - 1]["index_sk"] if len(found) > limit else None,
    }


def inbox(actor: Actor) -> dict:
    """What a starting session should know, newest first. ``*_total`` counts what was cut."""

    session = actor.session
    waiting = [
        _view(request)
        for request in store.by_status(states.OPEN)
        if states.matches(request["target"], actor.device, session)
    ]
    claimed = [
        _view(request)
        for request in store.by_status(states.CLAIMED)
        if request["claimer"]["device"] == actor.device
        and states.for_session(request["claimer"]["repo"], session)
    ]
    entries: dict[str, list[dict]] = {}
    for entry in store.unread_in(f"device#{actor.device}"):
        if states.unread_is_for(entry, session):
            entries.setdefault(entry["request_id"], []).append(entry)
    requests = store.get_requests(list(entries))
    replies = []
    for request_id, request in requests.items():
        # The same message can be kept for two repositories of this session.
        messages = {entry["message_id"]: entry for entry in entries[request_id]}
        replies.append(
            {
                "request": _view(request),
                "messages": [
                    {
                        "id": message_id,
                        **{key: entry.get(key) for key in ("kind", "author", "created_at")},
                        "preview": entry.get("preview", ""),
                    }
                    for message_id, entry in messages.items()
                ],
            }
        )
    replies.sort(key=lambda reply: reply["messages"][-1]["created_at"], reverse=True)
    result = {}
    for name, found in (("open", waiting), ("claimed", claimed), ("replies", replies)):
        result[name] = found[:MAX_INBOX]
        result[f"{name}_total"] = len(found)
    return result


def _pause(attempt: int) -> None:
    time.sleep(random.uniform(0, 0.02 * 2**attempt))


def _busy() -> ApiError:
    return ApiError(503, "busy", "too many simultaneous changes; try again")


def write(actor: Actor, request_id: str, action: str, message_id: str, body: str) -> dict:
    """A reply or a state change, with its message. Resending the same ID is harmless."""

    kind = states.REPLY if action == states.REPLY else states.ACTIONS[action][1]
    for attempt in range(MAX_ATTEMPTS):
        request = _require(request_id)
        if existing := store.get_message(request_id, message_id):
            if existing["kind"] != kind or not actor.wrote(existing["author"]):
                raise ApiError(409, "id_conflict", "the message ID is already used")
            if action == "claim" and request.get("claim_id") != message_id:
                raise ApiError(409, "claim_ended", "this claim has already been released")
            if action != states.REPLY:
                # The first attempt may have died before this step.
                store.sync_expiry(request_id)
            return {"request": _view(request)}

        now = store.timestamp()
        if action == states.REPLY:
            if request["message_count"] >= MAX_REPLIES:
                raise ApiError(409, "thread_full", "too many messages; send a new request")
            changed = dict(request)
        else:
            states.check(request, action, actor)
            changed = states.after(request, action, actor, message_id, now)
            changed["expires_at"] = (
                int(time.time()) + RETENTION_SECONDS if changed["closed_at"] else None
            )
        changed["updated_at"] = now
        changed["message_count"] = request["message_count"] + 1
        message = {
            "id": message_id,
            "kind": kind,
            "author": actor.party(),
            "body": body,
            "created_at": now,
            "expires_at": changed.get("expires_at"),
        }
        unread = tuple(
            entry
            | {
                "request_id": request_id,
                "message_id": message_id,
                "kind": kind,
                "author": message["author"],
                "preview": body[:PREVIEW_CHARS],
                "created_at": now,
                "expires_at": message["expires_at"],
            }
            for entry in states.recipients(request, action, actor)
        )
        try:
            store.commit(request, changed, message, unread)
        except store.Conflict:
            _pause(attempt)
            continue
        if changed.get("expires_at") != request.get("expires_at"):
            store.sync_expiry(request_id)
        return {"request": _view(changed)}
    raise _busy()


def edit(request_id: str, version: int, changes: dict) -> dict:
    """Change the title, body or target of an open request (web UI only)."""

    if not changes:
        raise invalid("nothing to change: give title, body or target")
    if "device" in changes.get("target", {}):
        devices.require_active(changes["target"]["device"])
    for attempt in range(MAX_ATTEMPTS):
        request = _require(request_id)
        latest = _view(request, body=True)
        if request["status"] != states.OPEN:
            raise ApiError(
                409,
                "invalid_state",
                f"cannot edit: the request is {request['status']}",
                request=latest,
            )
        if request["version"] != version:
            raise ApiError(409, "version_conflict", "the request has changed", request=latest)
        changed = request | changes
        changed["preview"] = changed["body"][:PREVIEW_CHARS]
        changed["version"] = version + 1
        changed["updated_at"] = store.timestamp()
        try:
            store.commit(request, changed)
        except store.Conflict:
            _pause(attempt)
            continue
        return {"request": _view(changed, body=True)}
    raise _busy()


def mark_read(actor: Actor, request_id: str, message_ids: list[str]) -> dict:
    """Drop the unread entries of these messages that this session (or the UI) was shown."""

    place = "web" if actor.device is None else f"device#{actor.device}"
    wanted = set(message_ids)
    read = [
        item
        for item in store.partition(request_id)
        if item["sk"].startswith("unread#")
        and item["inbox"] == place
        and item["message_id"] in wanted
        and (actor.device is None or states.unread_is_for(item, actor.session))
    ]
    store.delete_items(read)
    return {"read": len(read)}


def delete(request_id: str) -> dict:
    store.delete_request(request_id)
    return {"deleted": request_id}

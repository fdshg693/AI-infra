"""Operations on requests, shared by the device API and the web UI API."""

from __future__ import annotations

import heapq
import random
import time
from collections.abc import Iterable
from itertools import islice

import devices
import states
import store
from errors import ApiError, busy, invalid
from states import Actor

PREVIEW_CHARS = 500
RETENTION_SECONDS = 90 * 86_400
MAX_REPLIES = 200  # keeps a whole thread below the 6 MB response limit of Lambda
MAX_ATTEMPTS = 6
MAX_INBOX = 50
INBOX_SCOPES = ("session", "all")
INBOX_ALL = "all"

_SUMMARY = (
    "id",
    "title",
    "preview",
    "target",
    "not_before",
    "sender",
    "status",
    "issue_id",
    "claimer",
    "version",
    "message_count",
    "created_at",
    "updated_at",
    "closed_at",
    "expires_at",
)
_MESSAGE = ("id", "kind", "author", "target", "not_before", "body", "created_at", "edited_at")
# Message kinds -> what an edit may change besides the body (see states.TAKES_TARGET/TIME).
_TARGET_KINDS = (states.REPLY, "done", "declined", "released")
_TIME_KINDS = (states.REPLY, "released")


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


def create(
    actor: Actor,
    request_id: str,
    title: str,
    body: str,
    target: dict,
    not_before: str | None = None,
    issue_id: str | None = None,
) -> dict:
    if "device" in target:
        devices.require_active(target["device"])
    now = store.timestamp()
    request = {
        "id": request_id,
        "title": title,
        "body": body,
        "preview": body[:PREVIEW_CHARS],
        "target": target,
        "not_before": not_before,
        "sender": actor.party(),
        "status": states.OPEN,
        "issue_id": issue_id,
        "version": 1,
        "message_count": 0,
        "created_at": now,
        "updated_at": now,
    }
    for attempt in range(MAX_ATTEMPTS):
        # Before the issue: a resend succeeds even if that is full or gone by now.
        if issue_id and (existing := store.get_request(request_id)):
            return _resent(actor, existing)
        if issue_id:
            _require_room(issue_id)
        try:
            if not store.create_request(request):
                return _resent(actor, _require(request_id))
        except store.Conflict:
            _pause(attempt)
            continue
        return {"request": _view(request, body=True)}
    raise busy()


def _resent(actor: Actor, request: dict) -> dict:
    """A resend of the same request, unless somebody else used the ID."""

    if not actor.wrote(request["sender"]):
        raise ApiError(409, "id_conflict", "the request ID is already used")
    return {"request": _view(request, body=True)}


def _require_room(issue_id: str) -> None:
    """Refuse an issue that does not exist or holds as many requests as it may."""

    issue = store.get_issue(issue_id)
    if issue and issue["member_count"] >= store.MAX_MEMBERS:
        store.recount_members(issue)
        issue = store.get_issue(issue_id)
    if issue is None:
        raise ApiError(404, "not_found", "no such issue")
    if issue["member_count"] >= store.MAX_MEMBERS:
        raise ApiError(409, "issue_full", "too many requests in the issue; use another issue")


def set_issue(request_id: str, issue_id: str | None, only_from: str | None = None) -> dict:
    """Move the request to the issue, or out of its issue. Safe to repeat.

    With ``only_from`` a request that is in another issue by now stays there.
    """

    for attempt in range(MAX_ATTEMPTS):
        request = _require(request_id)
        if request.get("issue_id") == issue_id or (
            only_from and request.get("issue_id") != only_from
        ):
            return {"request": _view(request)}
        if issue_id:
            _require_room(issue_id)
        changed = _touched(request) | {"issue_id": issue_id}
        try:
            store.commit(request, changed)
        except store.Conflict:
            _pause(attempt)
            continue
        return {"request": _view(changed)}
    raise busy()


def detail(request_id: str) -> dict:
    items = store.partition(request_id)
    meta = next((item for item in items if item["sk"] == "meta"), None)
    if meta is None or not store.is_live(meta):
        raise _not_found()
    messages = [item for item in items if item["sk"].startswith("message#")]
    messages.sort(key=lambda message: (message["created_at"], message["id"]))
    notice = next((item for item in items if item["sk"] == "notice"), None)
    return {
        "request": _view(meta, body=True),
        "messages": [{key: message.get(key) for key in _MESSAGE} for message in messages],
        # The UI's source of what is unread: a deleted message breaks "the last one has it".
        "notice_message_id": notice["message_id"] if notice else None,
    }


def listing(
    actor: Actor,
    statuses: list[str],
    repo: str | None,
    device: str | None,
    branch: str | None,
    folder: str | None,
    limit: int,
    cursor: str | None,
) -> dict:
    """Latest change first. Each condition matches the target, sender or claimer."""

    given = {"repo": repo, "device": device, "branch": branch, "folder": folder}
    conditions = {name: value for name, value in given.items() if value is not None}

    def wanted(request: dict) -> bool:
        sides = [request["target"], request["sender"], request.get("claimer") or {}]
        return all(
            any(side.get(name) == value for side in sides) for name, value in conditions.items()
        )

    merged = heapq.merge(
        *(store.by_status(status, cursor) for status in statuses),
        key=lambda request: request["index_sk"],
        reverse=True,
    )
    found = list(islice(filter(wanted, merged), limit + 1))
    page = [_view(request) for request in found[:limit]]
    # The index does not have these.
    stored = store.get_requests([request["id"] for request in page])
    for request in page:
        for name in ("not_before", "issue_id"):
            request[name] = stored.get(request["id"], {}).get(name)
    _mark_unread(actor, page)
    return {
        "requests": page,
        "next_cursor": found[limit - 1]["index_sk"] if len(found) > limit else None,
    }


def _mark_unread(actor: Actor, page: list[dict]) -> None:
    """For the web UI: is a reply for the human waiting?"""

    if actor.device is None and page:
        notices = store.notices(human=True, now=store.timestamp())
        unread = {notice["request_id"] for notice in notices}
        for request in page:
            request["unread"] = request["id"] in unread


def summaries(actor: Actor, request_ids: list[str]) -> list[dict]:
    """The live ones of these requests as ``listing`` shows them, latest change first."""

    stored = store.get_requests(request_ids, consistent=True).values()
    order = sorted(stored, key=lambda item: (item["updated_at"], item["id"]), reverse=True)
    page = [_view(request) for request in order]
    _mark_unread(actor, page)
    return page


def attention() -> dict:
    """What the human has to look at, latest change first (web UI only).

    ``waiting``: for a human, open and due; reading does not end it. ``unread``: a notice
    for a human, whatever the state of its request. One entry even if both apply.
    """

    now = store.timestamp()

    def is_waiting(request: dict) -> bool:
        return (
            request["status"] == states.OPEN
            and states.for_human(request["target"])
            and not states.is_held(request, now)
        )

    # The index lacks ``not_before``, so ``is_waiting`` judges the stored request.
    candidates = [
        item["id"] for item in store.by_status(states.OPEN) if states.for_human(item["target"])
    ]
    unread = {notice["request_id"] for notice in store.notices(human=True, now=now)}
    found = []
    for request in store.get_requests([*candidates, *unread]).values():
        judged = {"waiting": is_waiting(request), "unread": request["id"] in unread}
        if reasons := [name for name, applies in judged.items() if applies]:
            found.append(_view(request) | {"unread": judged["unread"], "reasons": reasons})
    found.sort(key=lambda request: (request["updated_at"], request["id"]), reverse=True)
    return {"requests": found, "count": len(found)}


def inbox(actor: Actor, scope: str = "session") -> dict:
    """What a starting session should know, newest first. ``*_total`` counts what was cut.

    ``scope`` ``all`` drops the matching against this session: every environment's
    requests and replies, except those for a human. Held requests stay out either way.
    """

    device, session, now = actor.device, actor.session, store.timestamp()
    everything = scope == INBOX_ALL

    def is_waiting(request: dict) -> bool:
        if request["status"] != states.OPEN:
            return False
        if everything:
            return not states.for_human(request["target"])
        return states.matches(request["target"], device, session)

    def is_mine(request: dict) -> bool:
        return request["status"] == states.CLAIMED and (
            everything
            or (
                request["claimer"]["device"] == device
                and states.for_session(request["claimer"], session)
            )
        )

    def is_told(notice: dict) -> bool:
        if everything:
            return not states.for_human(notice["target"])
        return states.is_told(notice, device, session)

    def told_at(request: dict, notice: dict | None = None) -> str:
        times = [request["updated_at"], notice["from"] if notice else ""]
        if request["status"] == states.OPEN:
            times.append(request.get("not_before") or "")
        return max(times)

    open_ids = [item["id"] for item in filter(is_waiting, store.by_status(states.OPEN))]
    claimed_ids = [item["id"] for item in filter(is_mine, store.by_status(states.CLAIMED))]
    notices = {
        notice["request_id"]: notice
        for notice in store.notices(human=False, now=now)
        if is_told(notice)
    }
    # The index lacks ``not_before`` and may lag behind, so everything is judged again.
    stored = store.get_requests([*open_ids, *claimed_ids, *notices])

    def current(ids: Iterable[str]) -> list[dict]:
        return [
            stored[request_id]
            for request_id in dict.fromkeys(ids)
            if request_id in stored and not states.is_held(stored[request_id], now)
        ]

    waiting = sorted(filter(is_waiting, current(open_ids)), key=told_at, reverse=True)
    claimed = filter(is_mine, current(claimed_ids))
    replied = sorted(
        current(notices),
        key=lambda request: told_at(request, notices[request["id"]]),
        reverse=True,
    )
    found = {
        "open": [_view(request) for request in waiting],
        "claimed": [_view(request) for request in claimed],
        "replies": [
            {"request": _view(request), "messages": [_notice_view(notices[request["id"]])]}
            for request in replied
        ],
    }
    result: dict = {"scope": scope}
    for name, items in found.items():
        result[name] = items[:MAX_INBOX]
        result[f"{name}_total"] = len(items)
    return result


def _notice_view(notice: dict) -> dict:
    return {
        "id": notice["message_id"],
        **{key: notice.get(key) for key in ("kind", "author", "target", "created_at")},
        "not_before": notice["from"] if notice["from"] > notice["created_at"] else None,
        "preview": notice.get("preview", ""),
    }


def _pause(attempt: int) -> None:
    time.sleep(random.uniform(0, 0.02 * 2**attempt))


def write(
    actor: Actor,
    request_id: str,
    action: str,
    message_id: str,
    body: str,
    target: dict | None = None,
    not_before: str | None = None,
) -> dict:
    """A reply or a state change, with its message. Resending the same ID is harmless.

    Without a ``target``, ``states.default_target`` decides who is told.
    """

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

        if target and "device" in target:
            devices.require_active(target["device"])
        now = store.timestamp()
        if action == states.REPLY:
            if request["message_count"] >= MAX_REPLIES:
                raise ApiError(409, "thread_full", "too many messages; send a new request")
            changed = dict(request)
        else:
            states.check(request, action, actor)
            changed = states.after(request, action, actor, message_id, now, target, not_before)
            changed["expires_at"] = (
                int(time.time()) + RETENTION_SECONDS if changed["closed_at"] else None
            )
        changed["updated_at"] = now
        changed["message_count"] = request["message_count"] + 1
        # Back to open: it is told as a waiting request, not as a reply.
        reopened = action != states.REPLY and changed["status"] == states.OPEN
        to, starts, exclude_branch = target, not_before, None
        if action == "claim":
            to = None
        elif reopened:
            to, starts = changed["target"], changed.get("not_before")
        elif target is None:
            to, exclude_branch = states.default_target(request, action, actor)
        message = {
            "id": message_id,
            "kind": kind,
            "author": actor.party(),
            "target": to,
            "not_before": starts,
            "body": body,
            "created_at": now,
            "expires_at": changed.get("expires_at"),
        }
        if action == "claim":
            # The question asked just before the claim stays unread.
            notice = store.KEEP
        elif reopened or to is None:
            notice = None
        else:
            notice = {
                "request_id": request_id,
                "message_id": message_id,
                "kind": kind,
                "author": message["author"],
                "target": to,
                "exclude_branch": exclude_branch,
                "from": max(now, starts or ""),
                "preview": body[:PREVIEW_CHARS],
                "created_at": now,
                "expires_at": message["expires_at"],
            }
        try:
            store.commit(request, changed, message, notice)
        except store.Conflict:
            _pause(attempt)
            continue
        if changed.get("expires_at") != request.get("expires_at"):
            store.sync_expiry(request_id)
        return {"request": _view(changed)}
    raise busy()


def edit(request_id: str, version: int, changes: dict) -> dict:
    """Change the title, body, target or time of a request (web UI only).

    Any state may be edited, but the time only while the request is open. A new target of
    a claimed or closed request changes neither the claimer nor who is told.
    """

    if not changes:
        raise invalid("nothing to change: give title, body, target or not_before")
    if "device" in changes.get("target", {}):
        devices.require_active(changes["target"]["device"])
    for attempt in range(MAX_ATTEMPTS):
        request = _require(request_id)
        latest = _view(request, body=True)
        if "not_before" in changes and request["status"] != states.OPEN:
            raise ApiError(
                409,
                "invalid_state",
                f"cannot change not_before: the request is {request['status']}",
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
    raise busy()


def _thread(request_id: str, message_id: str, version: int) -> tuple[dict, list, dict | None]:
    """The request, its messages in order and its notice, for changing one message."""

    items = store.partition(request_id)
    request = next((item for item in items if item["sk"] == "meta"), None)
    if request is None or not store.is_live(request):
        raise _not_found()
    if request["version"] != version:
        raise ApiError(
            409, "version_conflict", "the request has changed", request=_view(request, body=True)
        )
    messages = sorted(
        (item for item in items if item["sk"].startswith("message#")),
        key=lambda message: (message["created_at"], message["id"]),
    )
    if not any(message["id"] == message_id for message in messages):
        raise ApiError(404, "not_found", "no such message")
    return request, messages, next((item for item in items if item["sk"] == "notice"), None)


def _touched(request: dict) -> dict:
    changed = dict(request)
    changed["version"] = request["version"] + 1
    changed["updated_at"] = store.timestamp()
    return changed


def edit_message(request_id: str, message_id: str, version: int, changes: dict) -> dict:
    """Change the body, target or time of one message (web UI only). The state stays.

    The notice follows: a new body of the notified message changes its preview, and a new
    target or time of the last message notifies again (unread again). Other messages are
    corrected in the record only.
    """

    if not changes:
        raise invalid("nothing to change: give body, target or not_before")
    if "device" in (changes.get("target") or {}):
        devices.require_active(changes["target"]["device"])
    for attempt in range(MAX_ATTEMPTS):
        request, messages, notice = _thread(request_id, message_id, version)
        message = next(message for message in messages if message["id"] == message_id)
        kind = message["kind"]
        if "target" in changes and kind not in _TARGET_KINDS:
            raise invalid(f"target: cannot be given to a {kind} message")
        if "not_before" in changes and kind not in _TIME_KINDS:
            raise invalid(f"not_before: cannot be given to a {kind} message")
        changed = _touched(request)
        edited = message | changes
        edited["edited_at"] = changed["updated_at"]
        edited["expires_at"] = request.get("expires_at")
        edited = {key: value for key, value in edited.items() if key not in ("pk", "sk")}
        noticed = notice is not None and notice["message_id"] == message_id
        readdress = ("target" in changes or "not_before" in changes) and kind != "released"
        new_notice: dict | object | None = store.KEEP
        notice_of = None
        if readdress and messages[-1]["id"] == message_id:
            # Readdressed: tell the new addressee, even if the old one has read it.
            if edited.get("target") is None:
                new_notice = None
            else:
                new_notice = {
                    "request_id": request_id,
                    "message_id": message_id,
                    "kind": kind,
                    "author": message["author"],
                    "target": edited["target"],
                    "exclude_branch": notice.get("exclude_branch") if noticed else None,
                    "from": max(message["created_at"], edited.get("not_before") or ""),
                    "preview": edited["body"][:PREVIEW_CHARS],
                    "created_at": message["created_at"],
                    "expires_at": request.get("expires_at"),
                }
        elif noticed and "body" in changes:
            new_notice = {key: value for key, value in notice.items() if key not in ("pk", "sk")}
            new_notice |= {"preview": edited["body"][:PREVIEW_CHARS]}
            new_notice.pop("index_pk", None)
            new_notice.pop("index_sk", None)
            notice_of = message_id
        try:
            store.commit(request, changed, edited, new_notice, replace=True, notice_of=notice_of)
        except store.Conflict:
            _pause(attempt)
            continue
        return {
            "request": _view(changed, body=True),
            "message": {key: edited.get(key) for key in _MESSAGE},
        }
    raise busy()


def delete_message(request_id: str, message_id: str, version: int) -> dict:
    """Delete one message (web UI only). The state stays; a notice of it goes with it."""

    for attempt in range(MAX_ATTEMPTS):
        request, messages, notice = _thread(request_id, message_id, version)
        message = next(message for message in messages if message["id"] == message_id)
        if message["kind"] == "claimed" and request.get("claim_id") == message_id:
            # ``write`` tells a resent claim from another one by this message.
            raise ApiError(409, "invalid_state", "cannot delete the message of the current claim")
        changed = _touched(request)
        changed["message_count"] = request["message_count"] - 1
        noticed = notice is not None and notice["message_id"] == message_id
        try:
            store.commit(
                request, changed, notice=None if noticed else store.KEEP, remove=message_id
            )
        except store.Conflict:
            _pause(attempt)
            continue
        return {"request": _view(changed, body=True), "deleted": message_id}
    raise busy()


def mark_read(actor: Actor, request_id: str, message_ids: list[str], force: bool = False) -> dict:
    """Drop the notice if it is one of these messages and was due for this session (or the UI).

    ``force`` reads a notice for an AI that was addressed to another session too. A notice
    for a human stays the UI's. Looking at a request ahead of its time must not swallow it.
    """

    items = {item["sk"]: item for item in store.partition(request_id)}
    request, notice = items.get("meta"), items.get("notice")
    result: dict = {"read": 0} | ({"force": True} if force else {})
    if request is None or notice is None or notice["message_id"] not in message_ids:
        return result
    now = store.timestamp()
    if actor.device is None:
        told = states.for_human(notice["target"])
    else:
        if force:
            told = not states.for_human(notice["target"])
        else:
            told = states.is_told(notice, actor.device, actor.session)
        told = told and not states.is_held(request, now)
    read = told and notice["from"] <= now and store.delete_notice(notice)
    return result | {"read": int(read)}


def delete(request_id: str) -> dict:
    store.delete_request(request_id)
    return {"deleted": request_id}

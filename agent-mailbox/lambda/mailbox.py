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
from validate import Session

PREVIEW_CHARS = 500
RETENTION_SECONDS = 90 * 86_400
MAX_REPLIES = 200  # keeps a whole thread below the 6 MB response limit of Lambda
MAX_ATTEMPTS = 6
MAX_INBOX = 50
MAX_MATCHES = 50
MAX_HIDDEN = 50  # records of one request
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
_MESSAGE = (
    "id",
    "kind",
    "author",
    "target",
    "not_before",
    "until",
    "body",
    "created_at",
    "edited_at",
)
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
    notice_id = notice["message_id"] if notice else None
    return {
        "request": _view(meta, body=True),
        "messages": [{key: message.get(key) for key in _MESSAGE} for message in messages],
        # The UI's source of what is unread: a deleted message breaks "the last one has it".
        "notice_message_id": notice_id,
        "hidden": _hidden_view(meta, notice_id, store.timestamp()),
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

    What this session's environment hides is left out, and ``snoozed_until`` marks what is
    back because that time is over. ``all`` shows it, with the records as ``hidden``.
    """

    device, session, now = actor.device, actor.session, store.timestamp()
    everything = scope == INBOX_ALL

    def is_waiting(request: dict) -> bool:
        return states.is_waiting(request, now) and (
            everything or states.matches(request["target"], device, session)
        )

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

    def entries(name: str, requests: Iterable[dict]) -> list[tuple[dict, dict]]:
        """Newest first, each with what there is to say about its hiding."""

        found = []
        for request in requests:
            notice = notices.get(request["id"])
            notice_id = notice["message_id"] if notice else None
            if everything:
                records = _hidden_view(request, notice_id, now)
                extra = {"hidden": [record for record in records if name in record["hides"]]}
            else:
                marks = states.shown(request, notice_id)
                records = [
                    record
                    for record in request.get("hidden") or []
                    if name in states.hides(record, marks)
                    and states.covers(record, device, session)
                ]
                if not all(states.is_over(record, now) for record in records):
                    continue
                untils = [record["until"] for record in records]
                extra = {"snoozed_until": max(untils, default=None)}
            found.append((request, extra))

        def key(entry: tuple[dict, dict]) -> str:
            request, extra = entry
            notice = notices[request["id"]] if name == "reply" else None
            return max(told_at(request, notice), extra.get("snoozed_until") or "")

        return sorted(found, key=key, reverse=True)

    def told_at(request: dict, notice: dict | None) -> str:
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

    waiting = entries("open", filter(is_waiting, current(open_ids)))
    claimed = entries("claimed", filter(is_mine, current(claimed_ids)))
    found = {
        "open": [_view(request) | extra for request, extra in waiting],
        "claimed": [_view(request) | extra for request, extra in claimed],
        "replies": [
            {"request": _view(request), "messages": [_notice_view(notices[request["id"]])]} | extra
            for request, extra in entries("reply", current(notices))
        ],
    }
    result: dict = {"scope": scope}
    for name, items in found.items():
        result[name] = items[:MAX_INBOX]
        result[f"{name}_total"] = len(items)
    return result


def match(actor: Actor, places: list[Session], cursor: str | None) -> dict:
    """The open requests for these places of the device, oldest first. Changes nothing.

    Each has the ``places`` it fits, by their index. That is empty when the target names the
    device but none of them. It is judged as in ``inbox``, except that what is hidden
    anywhere on the device stays, with those records as ``hidden``.
    """

    device, now = actor.device, store.timestamp()

    def position(request: dict) -> str:
        return f"{request['created_at']}#{request['id']}"  # a change does not move it

    def fits(request: dict) -> list[dict]:
        target = request["target"]
        return [
            {"index": index, "repo": _repo_role(target, place)}
            for index, place in enumerate(places)
            if states.matches(target, device, place)
        ]

    def wanted(request: dict) -> bool:
        return (
            states.is_waiting(request, now)
            and position(request) > (cursor or "")
            and (request["target"].get("device") == device or bool(fits(request)))
        )

    candidates = [item["id"] for item in filter(wanted, store.by_status(states.OPEN))]
    # Judged again for the same reasons as in ``inbox``.
    found = sorted(filter(wanted, store.get_requests(candidates).values()), key=position)
    page = found[:MAX_MATCHES]
    return {
        "requests": [
            _view(request)
            | {
                "places": fits(request),
                "reminder": states.is_reminder(request),
                "hidden": [
                    record
                    for record in _hidden_view(request, None, now)
                    if states.on_device(record, device)
                ],
            }
            for request in page
        ],
        "next_cursor": position(page[-1]) if len(found) > len(page) else None,
    }


def _repo_role(target: dict, place: Session) -> str | None:
    """What the wanted repository is at a place that matches; None when any would do."""

    if target.get("repo") is None:
        return None
    return "origin" if target["repo"] == place.origin else "submodule"


def _notice_view(notice: dict) -> dict:
    return {
        "id": notice["message_id"],
        **{key: notice.get(key) for key in ("kind", "author", "target", "created_at")},
        "not_before": notice["from"] if notice["from"] > notice["created_at"] else None,
        "preview": notice.get("preview", ""),
    }


def _hidden_view(request: dict, notice_id: str | None, now: str) -> list[dict]:
    """The records that hide something now. ``hides`` says what: open, claimed, reply."""

    marks = states.shown(request, notice_id)
    return [
        {"scope": record["scope"], "hides": hides}
        | {key: record.get(key) for key in ("until", "at", "by")}
        for record in request.get("hidden") or []
        if not states.is_over(record, now) and (hides := states.hides(record, marks))
    ]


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


def _require_seen(request: dict, version: int, message_count: int) -> None:
    """Refuse to hide what came after the caller looked. A reply leaves the version alone,
    and a deleted message changes it, so it takes both numbers."""

    if (request["version"], request["message_count"]) != (version, message_count):
        latest = _view(request, body=True)
        raise ApiError(409, "version_conflict", "the request has changed", request=latest)


def _hide(
    actor: Actor, request: dict, notice: dict | None, scope: dict, until: str | None, now: str
) -> tuple[list[dict], dict | None]:
    """The records with a new one for the scope, and the reply that it hides, if any."""

    if until is not None and until <= now:
        raise invalid("until: must be in the future")
    marks = states.shown_in(scope, request, notice, now)
    if not marks:
        raise ApiError(409, "nothing_to_hide", "nothing of the request is shown there now")
    present = states.shown(request, notice["message_id"] if notice else None)
    records = [
        record
        for record in request.get("hidden") or []
        if record["scope"] != scope and states.hides(record, present)
    ]
    if len(records) >= MAX_HIDDEN:
        # Those that are over still say why the request is back, so they go last.
        records = [record for record in records if not states.is_over(record, now)]
    if len(records) >= MAX_HIDDEN:
        raise ApiError(409, "hidden_full", "hidden for too many environments; use a wider scope")
    records.append({"scope": scope, "until": until, "at": now, "by": actor.party()} | marks)
    return records, _notice_view(notice) if "reply" in marks else None


def _hidden_result(request: dict, notice: dict | None, scope: dict, now: str) -> dict:
    notice_id = notice["message_id"] if notice else None
    return {
        "request": _view(request),
        "scope": scope,
        "hidden": _hidden_view(request, notice_id, now),
    }


def dismiss(
    actor: Actor,
    request_id: str,
    scope: dict,
    until: str | None,
    version: int,
    message_count: int,
) -> dict:
    """Stop telling the environments of the scope what they are told now. Safe to repeat.

    Nothing else changes, not even the version: an edit in progress goes on.
    """

    if "device" in scope:
        devices.require_active(scope["device"])
    for attempt in range(MAX_ATTEMPTS):
        request = _require(request_id)
        _require_seen(request, version, message_count)
        # After the request: a notice that is replaced in between makes the commit fail.
        notice, now = store.get_notice(request_id), store.timestamp()
        records, reply = _hide(actor, request, notice, scope, until, now)
        changed = request | {"hidden": records}
        try:
            store.commit(request, changed)
        except store.Conflict:
            _pause(attempt)
            continue
        return _hidden_result(changed, notice, scope, now) | {"reply": reply}
    raise busy()


def undo_dismiss(actor: Actor, request_id: str, scope: dict | None) -> dict:
    """Drop the record of exactly this scope (see ``states.default_scope``). Safe to repeat."""

    for attempt in range(MAX_ATTEMPTS):
        request = _require(request_id)
        wanted = scope or states.default_scope(request, actor)
        records = request.get("hidden") or []
        left = [record for record in records if record["scope"] != wanted]
        changed = request | {"hidden": left}
        if len(left) < len(records):
            try:
                store.commit(request, changed)
            except store.Conflict:
                _pause(attempt)
                continue
        result = _hidden_result(changed, store.get_notice(request_id), wanted, store.timestamp())
        return result | {"removed": len(records) - len(left)}
    raise busy()


def snooze(
    actor: Actor,
    request_id: str,
    message_id: str,
    body: str,
    until: str,
    version: int,
    message_count: int,
) -> dict:
    """Hide the request until then from its claimer, or while it is open from the caller,
    and leave a message that tells nobody. Resending the same ID is harmless.
    """

    for attempt in range(MAX_ATTEMPTS):
        request = _require(request_id)
        if existing := store.get_message(request_id, message_id):
            if existing["kind"] != states.SNOOZED or not actor.wrote(existing["author"]):
                raise ApiError(409, "id_conflict", "the message ID is already used")
            return _resent_snooze(request, existing)
        # The web UI is no environment from which an open request could be hidden.
        starts_from = (states.CLAIMED,) if actor.device is None else (states.OPEN, states.CLAIMED)
        if request["status"] not in starts_from:
            message = f"cannot snooze: the request is {request['status']}"
            raise ApiError(409, "invalid_state", message)
        _require_seen(request, version, message_count)
        if request["message_count"] >= MAX_REPLIES:
            raise ApiError(409, "thread_full", "too many messages; send a new request")
        scope = states.default_scope(request, actor)
        notice, now = store.get_notice(request_id), store.timestamp()
        records, reply = _hide(actor, request, notice, scope, until, now)
        changed = request | {
            "hidden": records,
            "version": request["version"] + 1,
            "updated_at": now,
            "message_count": request["message_count"] + 1,
        }
        message = {
            "id": message_id,
            "kind": states.SNOOZED,
            "author": actor.party(),
            "until": until,
            "scope": scope,  # for a resend
            "body": body,
            "created_at": now,
            "expires_at": request.get("expires_at"),
        }
        try:
            store.commit(request, changed, message)
        except store.Conflict:
            _pause(attempt)
            continue
        return _hidden_result(changed, notice, scope, now) | {"reply": reply}
    raise busy()


def _resent_snooze(request: dict, message: dict) -> dict:
    """The lost response again, with the hidden reply while it is still unread."""

    notice = store.get_notice(request["id"])
    hidden = notice and any(
        record["scope"] == message["scope"] and record.get("reply") == notice["message_id"]
        for record in request.get("hidden") or []
    )
    result = _hidden_result(request, notice, message["scope"], store.timestamp())
    return result | {"reply": _notice_view(notice) if hidden else None}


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
        if any(changed.get(name) != request.get(name) for name in ("target", "not_before")):
            changed["opened_at"] = changed["updated_at"]  # told again where it was hidden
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
            # Readdressed: tell the new addressee, even if the old one has read or hidden it.
            changed["hidden"] = states.forget(request, "reply", message_id)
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

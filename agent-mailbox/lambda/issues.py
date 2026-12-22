"""Issues: headings that bundle requests, shared by the device API and the web UI API.

A request joins and leaves an issue in ``mailbox`` (``create`` and ``set_issue``), because
that is a change of the request. An issue does not follow the states of its requests, and it
never expires.
"""

from __future__ import annotations

import heapq
import time
from itertools import islice

import mailbox
import store
from errors import ApiError, invalid
from states import Actor

OPEN = "open"
SWEEP_SECONDS = 5  # of the 10 seconds that the Lambda function has

_SUMMARY = ("id", "title", "preview", "status", "sender", "version", "created_at", "updated_at")


def _view(issue: dict, *, body: bool = False) -> dict:
    result = {key: issue.get(key) for key in _SUMMARY}
    if body:
        result["body"] = issue["body"]
        del result["preview"]
    return result


def _require(issue_id: str) -> dict:
    issue = store.get_issue(issue_id)
    if issue is None:
        raise ApiError(404, "not_found", "no such issue")
    return issue


def create(actor: Actor, issue_id: str, title: str, body: str) -> dict:
    now = store.timestamp()
    issue = {
        "id": issue_id,
        "title": title,
        "body": body,
        "preview": body[: mailbox.PREVIEW_CHARS],
        "status": OPEN,
        "sender": actor.party(),
        "version": 1,
        "member_count": 0,
        "created_at": now,
        "updated_at": now,
    }
    if not store.create_issue(issue):
        # A resend of the same issue, unless somebody else used the ID.
        issue = _require(issue_id)
        if not actor.wrote(issue["sender"]):
            raise ApiError(409, "id_conflict", "the issue ID is already used")
    return {"issue": _view(issue, body=True)}


def listing(statuses: list[str], limit: int, cursor: str | None) -> dict:
    """Latest change of the issue itself first; its requests do not count as a change."""

    merged = heapq.merge(
        *(store.by_status(status, cursor, kind="issue") for status in statuses),
        key=lambda issue: issue["index_sk"],
        reverse=True,
    )
    found = list(islice(merged, limit + 1))
    return {
        "issues": [_view(issue) for issue in found[:limit]],
        "next_cursor": found[limit - 1]["index_sk"] if len(found) > limit else None,
    }


def detail(actor: Actor, issue_id: str) -> dict:
    """The issue and its requests. Expired requests stay in the partition, so they are cut."""

    issue = _require(issue_id)
    return {
        "issue": _view(issue, body=True),
        "requests": mailbox.summaries(actor, store.member_ids(issue_id)),
    }


def edit(issue_id: str, version: int, changes: dict) -> dict:
    if not changes:
        raise invalid("nothing to change: give title, body or status")
    issue = _require(issue_id)
    if "body" in changes:
        changes = changes | {"preview": changes["body"][: mailbox.PREVIEW_CHARS]}
    changes = changes | {"version": version + 1, "updated_at": store.timestamp()}
    if issue["version"] != version or not store.update_issue(issue, changes):
        latest = _view(_require(issue_id), body=True)
        raise ApiError(409, "version_conflict", "the issue has changed", issue=latest)
    return {"issue": _view(issue | changes, body=True)}


def delete(issue_id: str) -> dict:
    """Delete the issue, not its requests.

    ``remaining`` requests still name the deleted issue when the time is up. That is allowed
    everywhere, and repeating the call goes on with them.
    """

    store.delete_issue(issue_id)
    members = store.member_ids(issue_id)
    stop, done = time.monotonic() + SWEEP_SECONDS, 0
    for request_id in members:
        if time.monotonic() > stop:
            break
        try:
            mailbox.set_issue(request_id, None, only_from=issue_id)
        except ApiError as error:
            if error.status != 404:
                raise
            store.delete_member(issue_id, request_id)
        done += 1
    return {"deleted": issue_id, "remaining": len(members) - done}

"""Entry point behind an API Gateway HTTP API (payload format 2.0).

- ``/api/device/*``: called by the CLI and the hooks. Authenticated here, by device token.
- ``/api/ui/*``: called by the web UI. Authenticated by the JWT authorizer of the HTTP API;
  without its claims in the event the request is refused here too.

Titles, bodies and tokens are never logged.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import traceback
from collections.abc import Callable
from dataclasses import dataclass

import devices
import issues
import mailbox
import states
import validate
import versions
from errors import ApiError, invalid
from states import Actor

MAX_REQUEST_BYTES = 256 * 1024  # escaped JSON text can be several times its content
MAX_LIST = 100
MAX_READ_IDS = 500
MAX_PLACES = 30

logger = logging.getLogger()


@dataclass(frozen=True)
class Call:
    actor: Actor
    arguments: tuple[str, ...]
    query: dict
    body: dict


def _page(query: dict, known: tuple[str, ...]) -> tuple[list[str], int, str | None]:
    """The statuses (all when none is given), limit and cursor of a list."""

    statuses = [status for status in query.get("status", "").split(",") if status]
    if not set(statuses) <= set(known):
        raise invalid("status: must be a comma-separated list of " + ", ".join(known))
    limit = query.get("limit", "50")
    if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= MAX_LIST:
        raise invalid(f"limit: must be 1-{MAX_LIST}")
    cursor = _cursor(query.get("cursor"))
    return list(dict.fromkeys(statuses)) or list(known), int(limit), cursor


def _cursor(value: object) -> str | None:
    if value is not None and (not isinstance(value, str) or len(value) > 100):
        raise invalid("cursor: not a cursor of this API")
    return value or None


def _list(call: Call) -> dict:
    query = call.query
    statuses, limit, cursor = _page(query, states.STATUSES)
    return mailbox.listing(
        call.actor,
        statuses,
        validate.target_repo(query["repo"], "repo") if query.get("repo") else None,
        validate.device_name(query["device"], "device") if query.get("device") else None,
        validate.branch_name(query["branch"], "branch") if query.get("branch") else None,
        validate.folder_name(query["folder"], "folder") if query.get("folder") else None,
        limit,
        cursor,
    )


def _create(call: Call) -> dict:
    issue_id = call.body.get("issue_id")
    return mailbox.create(
        call.actor,
        validate.uuid(call.body.get("id"), "id"),
        validate.title(call.body.get("title")),
        validate.text(call.body.get("body"), "body"),
        validate.target(call.body.get("target")),
        validate.moment(call.body.get("not_before"), "not_before"),
        None if issue_id is None else validate.uuid(issue_id, "issue_id"),
    )


def _detail(call: Call) -> dict:
    return mailbox.detail(*call.arguments)


def _write(call: Call) -> dict:
    request_id, action = call.arguments
    if action == "messages":
        action, id_name, required = states.REPLY, "message_id", True
    else:
        id_name = "claim_id" if action == "claim" else "message_id"
        required = states.ACTIONS[action][2]
    target, not_before = call.body.get("target"), call.body.get("not_before")
    # Ignoring these would tell somebody else, or too early, without anyone noticing.
    if target is not None and action not in states.TAKES_TARGET:
        raise invalid(f"target: cannot be given to {action}")
    if not_before is not None and action not in states.TAKES_TIME:
        raise invalid(f"not_before: cannot be given to {action}")
    return mailbox.write(
        call.actor,
        request_id,
        action,
        validate.uuid(call.body.get(id_name), id_name),
        validate.text(call.body.get("body"), "body", required=required),
        None if target is None else validate.target(target),
        validate.moment(not_before, "not_before"),
    )


def _dismiss(call: Call) -> dict:
    undo = call.body.get("undo", False)
    if type(undo) is not bool:
        raise invalid("undo: must be true or false")
    scope, until = call.body.get("scope"), call.body.get("until")
    if undo:
        if until is not None:
            raise invalid("until: cannot be given with undo")
        wanted = None if scope is None else validate.scope(scope)
        return mailbox.undo_dismiss(call.actor, call.arguments[0], wanted)
    return mailbox.dismiss(
        call.actor,
        call.arguments[0],
        validate.scope(scope),
        validate.moment(until, "until"),
        _version(call),
        _integer(call, "message_count"),
    )


def _undo_dismiss(call: Call) -> dict:
    """For the web UI: it is no environment that could be told or not, so it names one."""

    if call.body.get("undo") is not True:
        raise invalid("undo: must be true")
    scope = validate.scope(call.body.get("scope"))
    return mailbox.undo_dismiss(call.actor, call.arguments[0], scope)


def _snooze(call: Call) -> dict:
    until = validate.moment(call.body.get("until"), "until")
    if until is None:
        raise invalid("until: required")
    return mailbox.snooze(
        call.actor,
        call.arguments[0],
        validate.uuid(call.body.get("message_id"), "message_id"),
        validate.text(call.body.get("body"), "body", required=False),
        until,
        _version(call),
        _integer(call, "message_count"),
    )


def _inbox(call: Call) -> dict:
    scope = call.body.get("scope", "session")
    if scope not in mailbox.INBOX_SCOPES:
        raise invalid("scope: must be one of " + ", ".join(mailbox.INBOX_SCOPES))
    return mailbox.inbox(call.actor, scope)


def _match(call: Call) -> dict:
    places = call.body.get("places")
    if not isinstance(places, list) or len(places) > MAX_PLACES:
        raise invalid(f"places: must be an array of at most {MAX_PLACES}")
    return mailbox.match(
        call.actor,
        [validate.place(item, f"places[{index}]") for index, item in enumerate(places)],
        _cursor(call.body.get("cursor")),
    )


def _read(call: Call) -> dict:
    ids = call.body.get("message_ids")
    if not isinstance(ids, list) or len(ids) > MAX_READ_IDS:
        raise invalid(f"message_ids: must be an array of at most {MAX_READ_IDS}")
    force = call.body.get("force", False)
    if type(force) is not bool:
        raise invalid("force: must be true or false")
    return mailbox.mark_read(
        call.actor, call.arguments[0], [validate.uuid(item, "message_ids") for item in ids], force
    )


def _edit(call: Call) -> dict:
    version = _version(call)
    checks = {
        "title": validate.title,
        "body": lambda value: validate.text(value, "body"),
        "target": validate.target,
        "not_before": lambda value: validate.moment(value, "not_before"),
    }
    changes = {name: check(call.body[name]) for name, check in checks.items() if name in call.body}
    return mailbox.edit(call.arguments[0], version, changes)


def _version(call: Call) -> int:
    return _integer(call, "version")


def _integer(call: Call, name: str) -> int:
    value = call.body.get(name)
    if type(value) is not int:
        raise invalid(f"{name}: must be an integer")
    return value


def _edit_message(call: Call) -> dict:
    request_id, message_id = call.arguments
    version = _version(call)
    if "target" in call.body and call.body["target"] is None:
        raise invalid("target: must be an object")  # {} would mean every environment
    checks = {
        "body": lambda value: validate.text(value, "body"),
        "target": validate.target,
        "not_before": lambda value: validate.moment(value, "not_before"),
    }
    changes = {name: check(call.body[name]) for name, check in checks.items() if name in call.body}
    return mailbox.edit_message(request_id, message_id, version, changes)


def _delete_message(call: Call) -> dict:
    return mailbox.delete_message(*call.arguments, _version(call))


def _set_issue(call: Call) -> dict:
    if "issue_id" not in call.body:
        raise invalid("issue_id: required (null takes the request out of its issue)")
    issue_id = call.body["issue_id"]
    return mailbox.set_issue(
        call.arguments[0], None if issue_id is None else validate.uuid(issue_id, "issue_id")
    )


def _list_issues(call: Call) -> dict:
    return issues.listing(*_page(call.query, validate.ISSUE_STATUSES))


def _create_issue(call: Call) -> dict:
    return issues.create(
        call.actor,
        validate.uuid(call.body.get("id"), "id"),
        validate.title(call.body.get("title")),
        validate.text(call.body.get("body"), "body", required=False),
    )


def _issue_detail(call: Call) -> dict:
    return issues.detail(call.actor, *call.arguments)


def _edit_issue(call: Call) -> dict:
    version = _version(call)
    checks = {
        "title": validate.title,
        "body": lambda value: validate.text(value, "body", required=False),
        "status": validate.issue_status,
    }
    changes = {name: check(call.body[name]) for name, check in checks.items() if name in call.body}
    return issues.edit(call.arguments[0], version, changes)


def _device(operation: Callable[[str], dict]) -> Callable[[Call], dict]:
    return lambda call: operation(validate.device_name(call.arguments[0], "device"))


_ID = r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
_NAME = r"([a-z0-9-]+)"
# (area, method, path, operation, needs the session). The area decides the authentication.
ROUTES: list[tuple[str, str, str, Callable[[Call], dict], bool]] = [
    ("device", "POST", "/inbox", _inbox, True),
    ("device", "POST", "/match", _match, False),
    ("device", "GET", "/requests", _list, False),
    ("device", "POST", "/requests", _create, True),
    ("device", "GET", f"/requests/{_ID}", _detail, False),
    (
        "device",
        "POST",
        f"/requests/{_ID}/(messages|claim|release|done|decline|cancel|reopen)",
        _write,
        True,
    ),
    ("device", "POST", f"/requests/{_ID}/dismiss", _dismiss, True),
    ("device", "POST", f"/requests/{_ID}/snooze", _snooze, True),
    ("device", "POST", f"/requests/{_ID}/read", _read, True),
    ("device", "POST", f"/requests/{_ID}/issue", _set_issue, True),
    ("device", "GET", "/issues", _list_issues, False),
    ("device", "POST", "/issues", _create_issue, True),
    ("device", "GET", f"/issues/{_ID}", _issue_detail, False),
    ("device", "PATCH", f"/issues/{_ID}", _edit_issue, True),
    ("ui", "GET", "/attention", lambda call: mailbox.attention(), False),
    ("ui", "GET", "/requests", _list, False),
    ("ui", "POST", "/requests", _create, False),
    ("ui", "GET", f"/requests/{_ID}", _detail, False),
    ("ui", "PATCH", f"/requests/{_ID}", _edit, False),
    ("ui", "DELETE", f"/requests/{_ID}", lambda call: mailbox.delete(*call.arguments), False),
    ("ui", "PATCH", f"/requests/{_ID}/messages/{_ID}", _edit_message, False),
    ("ui", "DELETE", f"/requests/{_ID}/messages/{_ID}", _delete_message, False),
    (
        "ui",
        "POST",
        f"/requests/{_ID}/(messages|release|done|decline|cancel|reopen)",
        _write,
        False,
    ),
    ("ui", "POST", f"/requests/{_ID}/dismiss", _undo_dismiss, False),
    ("ui", "POST", f"/requests/{_ID}/snooze", _snooze, False),
    ("ui", "POST", f"/requests/{_ID}/read", _read, False),
    ("ui", "POST", f"/requests/{_ID}/issue", _set_issue, False),
    ("ui", "GET", "/issues", _list_issues, False),
    ("ui", "POST", "/issues", _create_issue, False),
    ("ui", "GET", f"/issues/{_ID}", _issue_detail, False),
    ("ui", "PATCH", f"/issues/{_ID}", _edit_issue, False),
    # Not for devices: it breaks up the whole bundle.
    ("ui", "DELETE", f"/issues/{_ID}", lambda call: issues.delete(*call.arguments), False),
    ("ui", "GET", "/devices", lambda call: devices.listing(), False),
    (
        "ui",
        "POST",
        "/devices",
        lambda call: devices.register(validate.device_name(call.body.get("name"), "name")),
        False,
    ),
    ("ui", "POST", f"/devices/{_NAME}/token", _device(devices.reissue), False),
    ("ui", "POST", f"/devices/{_NAME}/revoke", _device(devices.revoke), False),
]


def _authenticate(area: str, event: dict) -> str | None:
    """The device name, or None for the web UI. Anything unproven raises 401."""

    headers = event.get("headers", {})
    if area == "device":
        name = devices.authenticate(headers.get("authorization", ""))
        claimed = headers.get("x-agent-mailbox-device")
        if not claimed:
            raise invalid("header X-Agent-Mailbox-Device: required")
        if claimed != name:
            raise ApiError(
                403,
                "device_mismatch",
                f"the token belongs to {name}, not to the device name in your configuration;"
                " was the configuration copied from another device?",
            )
        return name
    if area == "ui":
        claims = event["requestContext"].get("authorizer", {}).get("jwt", {}).get("claims") or {}
        # The authorizer accepts ID tokens as well; the UI sends access tokens.
        if claims.get("token_use") == "access":
            return None
    raise ApiError(401, "unauthorized", "not signed in")


def _body(event: dict) -> dict:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw)
        except binascii.Error:
            raise invalid("request body: cannot be decoded") from None
    if len(raw) > MAX_REQUEST_BYTES:
        raise ApiError(413, "too_large", "request body: too large")
    if not raw:
        return {}
    try:
        return validate.obj(json.loads(raw), "request body")
    except (ValueError, RecursionError):
        raise invalid("request body: not valid JSON") from None


def _dispatch(event: dict, area: str, rest: str, device: str | None) -> dict:
    method = event["requestContext"]["http"]["method"]
    known_path = False
    for route_area, route_method, path, operation, needs_session in ROUTES:
        match = re.fullmatch(path, f"/{rest}") if route_area == area else None
        if not match:
            continue
        known_path = True
        if route_method != method:
            continue
        body = _body(event)
        session = validate.session(body.get("session")) if needs_session else validate.Session()
        call = Call(
            Actor(device, session), match.groups(), event.get("queryStringParameters") or {}, body
        )
        return operation(call)
    if known_path:
        raise ApiError(405, "method_not_allowed", "method not allowed")
    raise ApiError(404, "not_found", "no such path")


def _response(status: int, payload: dict, headers: dict[str, str]) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"} | headers,
        "body": json.dumps(payload, ensure_ascii=False),
    }


def lambda_handler(event: dict, context: object) -> dict:
    headers: dict[str, str] = {}
    try:
        area, _, rest = event["rawPath"].removeprefix("/api/").partition("/")
        # Authentication comes first: an anonymous caller learns nothing about the routes.
        device = _authenticate(area, event)
        if area == "device":
            headers = versions.response_headers()  # on errors from here on as well
            # Before the route and the body: an old CLI may get those wrong.
            versions.check(event.get("headers", {}).get("user-agent", ""))
        return _response(200, _dispatch(event, area, rest, device), headers)
    except ApiError as error:
        return _response(error.status, error.payload, headers)
    except Exception as error:  # noqa: BLE001 - the last resort must not leak the message
        # Type and place only: messages can quote request contents.
        frame = traceback.extract_tb(error.__traceback__)[-1]
        logger.error("%s at %s:%s", type(error).__name__, frame.name, frame.lineno)
        return _response(500, {"error": {"code": "internal", "message": "internal error"}}, headers)

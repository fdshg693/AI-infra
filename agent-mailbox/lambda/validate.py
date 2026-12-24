"""Input checks. Messages name the field, never its value."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

import repos
from errors import invalid

MAX_TITLE_CHARS = 200
MAX_TEXT_BYTES = 20 * 1024
MAX_REPO_CHARS = 512
MAX_BRANCH_CHARS = 255
MAX_SUBMODULES = 100
AUDIENCES = ("human", "ai")
ISSUE_STATUSES = ("open", "closed")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_DEVICE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_AGENT = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class Session:
    """Where a device request comes from. ``repos`` is what a target is matched against."""

    origin: str | None = None
    repos: frozenset[str] = field(default_factory=frozenset)
    branch: str | None = None
    agent: str | None = None


def obj(value: object, name: str) -> dict:
    if not isinstance(value, dict):
        raise invalid(f"{name}: must be an object")
    return value


def text(value: object, name: str, *, required: bool = True, max_chars: int | None = None) -> str:
    """Text with LF line ends. ``max_chars`` makes it a single line of that length."""

    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise invalid(f"{name}: must be a string")
    value = value.replace("\r\n", "\n").strip()
    if required and not value:
        raise invalid(f"{name}: must not be empty")
    if _CONTROL.search(value):
        raise invalid(f"{name}: must not contain control characters")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise invalid(f"{name}: not valid Unicode") from None
    if max_chars is not None:
        if "\n" in value or "\t" in value:
            raise invalid(f"{name}: must be a single line")
        if len(value) > max_chars:
            raise invalid(f"{name}: longer than {max_chars} characters")
    elif size > MAX_TEXT_BYTES:
        raise invalid(f"{name}: larger than {MAX_TEXT_BYTES} bytes")
    return value


def title(value: object) -> str:
    return text(value, "title", max_chars=MAX_TITLE_CHARS)


def uuid(value: object, name: str) -> str:
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise invalid(f"{name}: must be a lowercase UUID")
    return value


def issue_status(value: object) -> str:
    if value not in ISSUE_STATUSES:
        raise invalid("status: must be " + " or ".join(ISSUE_STATUSES))
    return value


def device_name(value: object, name: str) -> str:
    if not isinstance(value, str) or not _DEVICE.fullmatch(value):
        raise invalid(f"{name}: must be 1-40 characters of a-z, 0-9 and -")
    return value


def target_repo(value: object, name: str) -> str:
    repo = repos.normalize(text(value, name, max_chars=MAX_REPO_CHARS))
    if repo is None:
        raise invalid(f"{name}: must be owner/name, host/owner/name or a remote URL")
    return repo


def target(value: object) -> dict:
    """The conditions that were given. An empty target matches every environment."""

    value = obj({} if value is None else value, "target")
    if unknown := set(value) - {"repo", "device", "branch", "audience"}:
        # A misspelled condition would silently widen the target.
        raise invalid(f"target: {len(unknown)} unknown field(s)")
    result = {}
    if value.get("repo") is not None:
        result["repo"] = target_repo(value["repo"], "target.repo")
    if value.get("device") is not None:
        result["device"] = device_name(value["device"], "target.device")
    if value.get("branch") is not None:
        result["branch"] = text(value["branch"], "target.branch", max_chars=MAX_BRANCH_CHARS)
    if value.get("audience") is not None:
        if value["audience"] not in AUDIENCES:
            raise invalid("target.audience: must be " + " or ".join(AUDIENCES))
        result["audience"] = value["audience"]
    return result


def not_before(value: object) -> str | None:
    """A time as the text of ``store.timestamp``, because the two are compared as text.

    The past is accepted: a resend can arrive after the time it names.
    """

    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            raise ValueError
        moment = moment.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        raise invalid("not_before: must be an ISO 8601 time with a UTC offset") from None
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


def session(value: object) -> Session:
    value = obj(value, "session")
    origin = value.get("origin")
    submodules = value.get("submodules", [])
    if not isinstance(submodules, list) or len(submodules) > MAX_SUBMODULES:
        raise invalid(f"session.submodules: must be an array of at most {MAX_SUBMODULES}")
    # An unusable URL (a local path) only means that the repository is unknown.
    names = [
        repos.normalize(text(url, "session repository", max_chars=MAX_REPO_CHARS)) if url else None
        for url in (origin, *submodules)
    ]
    agent = value.get("agent")
    if agent is not None and (not isinstance(agent, str) or not _AGENT.fullmatch(agent)):
        raise invalid("session.agent: must be 1-32 characters of a-z, 0-9, _ and -")
    branch = text(value.get("branch"), "session.branch", required=False, max_chars=MAX_BRANCH_CHARS)
    return Session(
        origin=names[0],
        repos=frozenset(name for name in names if name),
        branch=branch or None,
        agent=agent,
    )

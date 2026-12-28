"""Input checks. Messages name the field, never its value."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

import folders
import repos
from errors import invalid

MAX_TITLE_CHARS = 200
MAX_TEXT_BYTES = 20 * 1024
MAX_REPO_CHARS = 512
MAX_BRANCH_CHARS = 255
MAX_FOLDER_CHARS = 255
MAX_PATH_CHARS = 4096
MAX_SUBMODULES = 100
AUDIENCES = ("human", "ai")
ISSUE_STATUSES = ("open", "closed")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_DEVICE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_AGENT = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class Session:
    """Where a device request comes from. ``repos`` is what a target is matched against.

    ``cwd`` and ``root`` (of the git worktree) are normalized paths. ``knows_folder`` is False
    for an old client, which does not send them: its folder is unknown rather than absent.
    """

    origin: str | None = None
    repos: frozenset[str] = field(default_factory=frozenset)
    branch: str | None = None
    agent: str | None = None
    cwd: str | None = None
    root: str | None = None
    knows_folder: bool = False

    @property
    def folder(self) -> str | None:
        """The one name that is recorded for this place."""

        return folders.name(self.root) or folders.name(self.cwd)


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


def branch_name(value: object, name: str) -> str:
    return text(value, name, max_chars=MAX_BRANCH_CHARS)


def folder_name(value: object, name: str) -> str:
    folder = folders.nfc(text(value, name, max_chars=MAX_FOLDER_CHARS))
    if "/" in folder or "\\" in folder or folder in (".", ".."):
        raise invalid(f"{name}: must be the name of a folder, not a path")
    return folder


def target_path(value: object, name: str) -> str:
    path = folders.normalize(text(value, name, max_chars=MAX_PATH_CHARS))
    if path is None:
        raise invalid(f"{name}: must be an absolute path")
    if {".", ".."} & set(folders.elements(path)):
        raise invalid(f"{name}: must not contain . or ..")
    return path


def target(value: object, name: str = "target") -> dict:
    """The conditions that were given. An empty target matches every environment."""

    value = obj({} if value is None else value, name)
    if unknown := set(value) - {"repo", "device", "branch", "folder", "path", "audience"}:
        # A misspelled condition would silently widen the target.
        raise invalid(f"{name}: {len(unknown)} unknown field(s)")
    result = {}
    if value.get("repo") is not None:
        result["repo"] = target_repo(value["repo"], f"{name}.repo")
    if value.get("device") is not None:
        result["device"] = device_name(value["device"], f"{name}.device")
    if value.get("branch") is not None:
        result["branch"] = branch_name(value["branch"], f"{name}.branch")
    if value.get("folder") is not None:
        result["folder"] = folder_name(value["folder"], f"{name}.folder")
    if value.get("path") is not None:
        if "device" not in result:
            raise invalid(f"{name}.path: needs {name}.device, because paths differ by device")
        result["path"] = target_path(value["path"], f"{name}.path")
    if value.get("audience") is not None:
        if value["audience"] not in AUDIENCES:
            raise invalid(f"{name}.audience: must be " + " or ".join(AUDIENCES))
        result["audience"] = value["audience"]
    return result


def scope(value: object) -> dict:
    """The environments for which a request is hidden: a target of places only."""

    if set(obj(value, "scope")) - {"repo", "device", "branch", "folder"}:
        raise invalid("scope: may only have repo, device, branch and folder")
    result = target(value, "scope")
    if not result:
        raise invalid("scope: needs at least one of repo, device, branch and folder")
    return result


def moment(value: object, name: str) -> str | None:
    """A time as the text of ``store.timestamp``, because the two are compared as text.

    The past is accepted: a resend can arrive after the time it names.
    """

    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
        parsed = parsed.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        raise invalid(f"{name}: must be an ISO 8601 time with a UTC offset") from None
    return parsed.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _session_path(value: object, name: str) -> str | None:
    # Like an unusable URL, a path that is not absolute only means that it is unknown.
    return folders.normalize(text(value, name, required=False, max_chars=MAX_PATH_CHARS))


def session(value: object, name: str = "session") -> Session:
    value = obj(value, name)
    origin = value.get("origin")
    submodules = value.get("submodules", [])
    if not isinstance(submodules, list) or len(submodules) > MAX_SUBMODULES:
        raise invalid(f"{name}.submodules: must be an array of at most {MAX_SUBMODULES}")
    # An unusable URL (a local path) only means that the repository is unknown.
    names = [
        repos.normalize(text(url, f"{name} repository", max_chars=MAX_REPO_CHARS)) if url else None
        for url in (origin, *submodules)
    ]
    agent = value.get("agent")
    if agent is not None and (not isinstance(agent, str) or not _AGENT.fullmatch(agent)):
        raise invalid(f"{name}.agent: must be 1-32 characters of a-z, 0-9, _ and -")
    branch = text(value.get("branch"), f"{name}.branch", required=False, max_chars=MAX_BRANCH_CHARS)
    knows_folder = "cwd" in value
    return Session(
        origin=names[0],
        repos=frozenset(name for name in names if name),
        branch=branch or None,
        agent=agent,
        cwd=_session_path(value["cwd"], f"{name}.cwd") if knows_folder else None,
        root=_session_path(value.get("root"), f"{name}.root") if knows_folder else None,
        knows_folder=knows_folder,
    )


def place(value: object, name: str) -> Session:
    """A session that says where it is, or every folder condition would seem to hold."""

    result = session(value, name)
    if result.cwd is None:
        raise invalid(f"{name}.cwd: must be an absolute path")
    return result

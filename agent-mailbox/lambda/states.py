"""The rules of the mailbox, without storage: transitions, matching and who is told.

A *party* is a plain dict: ``{"kind": "web"}`` or ``{"kind": "device", "device", "repo",
"branch", "agent"}``. The sender and the claimer of a request are parties.
"""

from __future__ import annotations

from dataclasses import dataclass

from errors import ApiError
from validate import Session

OPEN, CLAIMED, DONE, DECLINED, CANCELLED = "open", "claimed", "done", "declined", "cancelled"
STATUSES = (OPEN, CLAIMED, DONE, DECLINED, CANCELLED)
CLOSED = (DONE, DECLINED, CANCELLED)

REPLY = "reply"
# action -> (statuses it starts from, kind of the message it leaves, is a body required)
ACTIONS = {
    "claim": ((OPEN,), "claimed", False),
    "release": ((CLAIMED,), "released", False),
    "done": ((CLAIMED,), "done", True),
    "decline": ((OPEN, CLAIMED), "declined", True),
    "cancel": ((OPEN, CLAIMED), "cancelled", False),
    "reopen": ((DONE, DECLINED), "reopened", False),
}


@dataclass(frozen=True)
class Actor:
    """Who is calling: a device, or the web UI when ``device`` is None."""

    device: str | None = None
    session: Session = Session()

    def party(self, repo: str | None = None) -> dict:
        if self.device is None:
            return {"kind": "web"}
        return {
            "kind": "device",
            "device": self.device,
            "repo": repo or self.session.origin,
            "branch": self.session.branch,
            "agent": self.session.agent,
        }

    def wrote(self, party: dict) -> bool:
        return party.get("device") == self.device


def matches(target: dict, device: str, session: Session) -> bool:
    """Every condition that the target has must hold."""

    return (
        target.get("device") in (None, device)
        and (target.get("repo") is None or target["repo"] in session.repos)
        and target.get("branch") in (None, session.branch)
    )


def for_session(repo: str | None, session: Session) -> bool:
    """Is something kept for (this device, ``repo``) shown in this session?"""

    return repo is None or repo in session.repos


def check(request: dict, action: str, actor: Actor) -> None:
    """Refuse an action that the state or the caller does not allow.

    Only the device is compared, not the repository: moving into a submodule must
    not lock a session out of its own request.
    """

    status, claimer = request["status"], request.get("claimer")
    starts_from, _, _ = ACTIONS[action]
    if status not in starts_from:
        if action == "claim" and status == CLAIMED:
            raise already_claimed(claimer, actor)
        raise ApiError(409, "invalid_state", f"cannot {action}: the request is {status}")
    if actor.device is None:
        return
    if action in ("cancel", "reopen"):
        allowed = request["sender"].get("device")
        who = "the device that sent it"
    elif status == CLAIMED:
        allowed = claimer["device"]
        who = "the device that claimed it"
    else:
        allowed = request["target"].get("device", actor.device)
        who = "the device it is addressed to"
    if allowed != actor.device:
        raise ApiError(403, "not_allowed", f"cannot {action}: only {who} or the web UI can")


def already_claimed(claimer: dict, actor: Actor) -> ApiError:
    me = actor.party()
    maybe_self = claimer["device"] == me["device"] and (
        claimer["repo"] in actor.session.repos or claimer["repo"] == me["repo"]
    )
    maybe_self = maybe_self and claimer["branch"] == me["branch"]
    message = "already claimed by another session"
    if maybe_self:
        message += (
            "; it has the same device, repository and branch as this one, so it may be"
            " your own earlier claim whose response was lost"
        )
    return ApiError(409, "already_claimed", message, claimer=claimer, maybe_self=maybe_self)


def after(request: dict, action: str, actor: Actor, message_id: str, now: str) -> dict:
    """The request after the action (``expires_at`` is the caller's business)."""

    result = dict(request)
    if action == "claim":
        wanted = request["target"].get("repo")
        repo = wanted if wanted in actor.session.repos else None
        result["claimer"] = actor.party(repo) | {"claimed_at": now}
        result["claim_id"] = message_id
        result["status"] = CLAIMED
    elif action == "release":
        result["status"] = OPEN
        result["claimer"] = result["claim_id"] = None
    elif action == "reopen":
        result["status"] = CLAIMED if request.get("claimer") else OPEN
    else:
        result["status"] = {"done": DONE, "decline": DECLINED, "cancel": CANCELLED}[action]
    result["closed_at"] = now if result["status"] in CLOSED else None
    result["version"] = request["version"] + 1
    return result


def _role(request: dict, action: str, actor: Actor) -> str | None:
    """Which side a device writes as; None when it is neither or cannot be told."""

    sender, claimer = request["sender"], request.get("claimer")
    if action in ("cancel", "reopen"):
        return "sender"
    if action != REPLY:
        return "claimer" if claimer else None
    is_sender = actor.wrote(sender)
    is_claimer = claimer is not None and actor.wrote(claimer)
    if is_sender != is_claimer:
        return "sender" if is_sender else "claimer"
    if not is_sender:
        return None
    # One device holds both sides: tell them apart by repository, then by branch.
    session = actor.session
    if sender["repo"] != claimer["repo"]:
        tests = (
            lambda party: party["repo"] == session.origin,
            lambda party: party["repo"] in session.repos,
        )
    else:
        tests = (lambda party: party["branch"] == session.branch,)
    for test in tests:
        if test(sender) != test(claimer):
            return "sender" if test(sender) else "claimer"
    return None


def recipients(request: dict, action: str, actor: Actor) -> list[dict]:
    """Who gets an unread entry: ``{"inbox", "repo", "exclude_branch"}``.

    ``request`` is the state before the action, so that a released claimer is told.
    ``exclude_branch`` (``""`` = detached HEAD) hides the entry from the worktree that
    wrote it when both sides share a device and a repository.
    """

    if actor.device is not None and action in ("claim", "release"):
        return []
    sender, claimer = request["sender"], request.get("claimer")
    role = None if actor.device is None else _role(request, action, actor)
    parties = []
    if role != "sender" and not (actor.device is None and sender["kind"] == "web"):
        parties.append(sender)
    if role != "claimer" and claimer:
        parties.append(claimer)

    own = {"sender": sender, "claimer": claimer}.get(role)
    own_repo = own["repo"] if own else actor.session.origin
    entries: dict[tuple, dict] = {}
    for party in parties:
        if party["kind"] == "web":
            entries["web", None] = {"inbox": "web", "repo": None, "exclude_branch": None}
            continue
        key = (party["device"], party["repo"])
        same_place = key == (actor.device, own_repo)
        exclude = (actor.session.branch or "") if same_place else None
        if exclude == (party["branch"] or ""):
            exclude = None  # the same branch on both sides: they cannot be told apart
        if key in entries:
            exclude = None if entries[key]["exclude_branch"] is None else exclude
        entries[key] = {
            "inbox": f"device#{party['device']}",
            "repo": party["repo"],
            "exclude_branch": exclude,
        }
    return list(entries.values())


def unread_is_for(entry: dict, session: Session) -> bool:
    return for_session(entry.get("repo"), session) and entry.get("exclude_branch") != (
        session.branch or ""
    )

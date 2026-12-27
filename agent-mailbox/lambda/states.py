"""The rules of the mailbox, without storage: transitions, matching and who is told.

A *party* is a plain dict: ``{"kind": "web"}`` or ``{"kind": "device", "device", "repo",
"branch", "folder", "agent"}``. The sender and the claimer of a request are parties. Their
``folder`` is a name, and missing or None (= unknown) when an old client wrote.

A *target* says who is addressed: any of ``repo``, ``device``, ``branch``, ``folder`` (a name),
``path`` and ``audience`` (``human`` or ``ai``). The audience changes who is told, never
who may act.
"""

from __future__ import annotations

from dataclasses import dataclass

import folders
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
    "done": ((OPEN, CLAIMED), "done", True),
    "decline": ((OPEN, CLAIMED), "declined", True),
    "cancel": ((OPEN, CLAIMED), "cancelled", False),
    "reopen": ((DONE, DECLINED), "reopened", False),
}
TAKES_TARGET = (REPLY, "done", "decline", "release")
TAKES_TIME = (REPLY, "release")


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
            "folder": self.session.folder,
            "agent": self.session.agent,
        }

    def wrote(self, party: dict) -> bool:
        return party.get("device") == self.device


def for_human(target: dict) -> bool:
    return target.get("audience") == "human"


def matches(target: dict, device: str, session: Session) -> bool:
    """Is this session told? Every condition that the target has must hold."""

    return (
        not for_human(target)
        and target.get("device") in (None, device)
        and (target.get("repo") is None or target["repo"] in session.repos)
        and target.get("branch") in (None, session.branch)
        and _in_folder(target, session)
    )


def _in_folder(target: dict, session: Session) -> bool:
    """Do the ``folder`` and ``path`` of the target hold?

    They do for an old client, which does not say where it is: being told too much is
    better than missing a request without a word.
    """

    if not session.knows_folder:
        return True
    folder, path = target.get("folder"), target.get("path")
    return (
        folder is None
        or folders.is_named(session.root, folder)
        or folders.is_named(session.cwd, folder)
    ) and (path is None or (session.cwd is not None and folders.contains(path, session.cwd)))


def _same_folder(party: dict, session: Session) -> bool | None:
    """Is the session at the folder of the party? None when either is unknown."""

    if party.get("folder") is None or session.folder is None:
        return None
    place = session.root if folders.name(session.root) else session.cwd
    return folders.is_named(place, party["folder"])


def for_session(claimer: dict, session: Session) -> bool:
    """Is a claim of this device shown in this session?"""

    if claimer["repo"] is not None:
        return claimer["repo"] in session.repos
    return _in_folder({"folder": claimer.get("folder")}, session)


def check(request: dict, action: str, actor: Actor) -> None:
    """Refuse an action that the state does not allow.

    Any device and the UI may act on any request: the target only decides who is told.
    """

    status, claimer = request["status"], request.get("claimer")
    starts_from, _, _ = ACTIONS[action]
    if status not in starts_from:
        if action == "claim" and status == CLAIMED:
            raise already_claimed(claimer, actor)
        raise ApiError(409, "invalid_state", f"cannot {action}: the request is {status}")


def already_claimed(claimer: dict, actor: Actor) -> ApiError:
    me = actor.party()
    maybe_self = claimer["device"] == me["device"] and (
        claimer["repo"] in actor.session.repos or claimer["repo"] == me["repo"]
    )
    maybe_self = (
        maybe_self
        and claimer["branch"] == me["branch"]
        and _same_folder(claimer, actor.session) is not False
    )
    message = "already claimed by another session"
    if maybe_self:
        message += (
            "; it has the same device, repository and branch as this one, so it may be"
            " your own earlier claim whose response was lost"
        )
    return ApiError(409, "already_claimed", message, claimer=claimer, maybe_self=maybe_self)


def is_held(request: dict, now: str) -> bool:
    """Is it an open request whose time has not come? No AI is told about it yet."""

    return request["status"] == OPEN and (request.get("not_before") or "") > now


def after(
    request: dict,
    action: str,
    actor: Actor,
    message_id: str,
    now: str,
    target: dict | None = None,
    not_before: str | None = None,
) -> dict:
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
        result["not_before"] = not_before
        if target is not None:
            result["target"] = target  # as a whole: mixed conditions would reach nobody
    elif action == "reopen":
        result["status"] = CLAIMED if request.get("claimer") else OPEN
    else:
        result["status"] = {"done": DONE, "decline": DECLINED, "cancel": CANCELLED}[action]
    result["closed_at"] = now if result["status"] in CLOSED else None
    result["version"] = request["version"] + 1
    return result


def _is_sender(request: dict, action: str, actor: Actor) -> bool:
    """Does the caller write as the sender? False when that cannot be told."""

    sender, claimer = request["sender"], request.get("claimer")
    if not actor.wrote(sender):
        return False
    if actor.device is None or action in ("cancel", "reopen"):
        return True
    session = actor.session
    if claimer is None:
        # Another worktree, clone or repository of the sender's device may be addressed.
        here = (sender["repo"], sender["branch"]) == (session.origin, session.branch)
        here = here and _same_folder(sender, session) is not False
        return here or not matches(request["target"], actor.device, session)
    if not actor.wrote(claimer):
        return True
    # One device holds both sides: tell them apart by repository, by branch, then by folder.
    if sender["repo"] != claimer["repo"]:
        tests = (
            lambda party: party["repo"] == session.origin,
            lambda party: party["repo"] in session.repos,
        )
    else:
        tests = (lambda party: party["branch"] == session.branch,)
    for test in tests:
        if test(sender) != test(claimer):
            return test(sender)
    by_folder = _same_folder(sender, session), _same_folder(claimer, session)
    return by_folder == (True, False)


def _is_reminder(request: dict) -> bool:
    """Did a device address the request to itself?"""

    sender, target = request["sender"], request["target"]
    return (
        sender["kind"] == "device"
        and not for_human(target)
        and target.get("device") == sender["device"]
        and target.get("repo") == sender["repo"]
        and target.get("branch") in (None, sender["branch"])
        and target.get("folder") in (None, sender.get("folder"))
        # A ``path`` may be anywhere on the device: the sender's own path is not recorded.
    )


def default_target(request: dict, action: str, actor: Actor) -> tuple[dict | None, str | None]:
    """Who is addressed when the caller names nobody, and the ``exclude_branch`` for it.

    ``request`` is the state before the action. The target is None when nobody is told.
    ``exclude_branch`` (``""`` = detached HEAD) hides the message from the place that wrote
    it, see ``is_told``. It is None when the addressee may be at that very place.
    """

    sender, claimer = request["sender"], request.get("claimer")
    if action == "reopen":
        to = claimer or request["target"]
    elif _is_sender(request, action, actor):
        to = claimer or (request["target"] if action == REPLY else None)
    elif action == "cancel":
        to = claimer or sender
    elif action != REPLY and _is_reminder(request):
        to = None  # nobody needs a report of their own reminder
    else:
        to = sender
    if to is None:
        return None, None

    session = actor.session
    same_place = (
        to.get("device") == actor.device
        # A claimer in an umbrella repository is recorded under the submodule.
        and (to.get("repo") == session.origin or to.get("repo") in session.repos)
        and to.get("branch") == session.branch
    )
    exclude = None if actor.device is None or same_place else session.branch or ""
    if to.get("kind") == "web":
        return {"audience": "human"}, exclude
    if to.get("kind") == "device":
        # Not the branch: the worktree may be gone by the time of the reply.
        place = {"device": to["device"], "repo": to["repo"], "audience": "ai"}
        if to["repo"] is None:
            place["folder"] = to.get("folder")
        return {name: value for name, value in place.items() if value is not None}, exclude
    return to, exclude


def is_told(notice: dict, device: str, session: Session) -> bool:
    """Is the notice of a reply for this session?"""

    author = notice["author"]
    wrote_it = (
        notice.get("exclude_branch") == (session.branch or "")
        and author.get("device") == device
        and author.get("repo") == session.origin
        # Another clone may have the same branch.
        and _same_folder(author, session) is not False
    )
    return matches(notice["target"], device, session) and not wrote_it

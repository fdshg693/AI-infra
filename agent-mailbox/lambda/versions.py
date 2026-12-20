"""The CLI versions this API supports. AGENTS.md says when to raise them.

This guides honest clients; it is no defence, because anyone can send any ``User-Agent``.
"""

from __future__ import annotations

import re

from errors import ApiError

MINIMUM_CLI = "0.1.0"  # older ones are refused
RECOMMENDED_CLI = "0.1.0"  # older ones work, and the CLI itself tells the user to update

_NUMBER = "([0-9]{1,6})"
_USER_AGENT = re.compile(rf"agent-mailbox/{_NUMBER}\.{_NUMBER}\.{_NUMBER}")


def response_headers() -> dict[str, str]:
    return {
        "x-agent-mailbox-minimum-cli": MINIMUM_CLI,
        "x-agent-mailbox-recommended-cli": RECOMMENDED_CLI,
    }


def numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def check(user_agent: str) -> None:
    """Refuse a CLI below the minimum. Callers without a readable version (the hook) pass."""

    match = _USER_AGENT.fullmatch(user_agent)
    if not match or tuple(map(int, match.groups())) >= numbers(MINIMUM_CLI):
        return
    # CLIs from before this check show the message as one line and know nothing else about
    # the error, so the message alone has to be enough to update.
    raise ApiError(
        426,
        "cli_outdated",
        f"agent-mailbox CLI {'.'.join(match.groups())} is too old; this server needs"
        f" {MINIMUM_CLI} or later. To update a CLI installed from a local clone, run"
        " `git fetch origin` and `git merge origin/main` inside the clone's tools submodule."
        " To update one installed from GitHub, run `uv tool install"
        ' "git+https://github.com/fdshg693/AI-tools.git#subdirectory=agent-mailbox"`.',
    )

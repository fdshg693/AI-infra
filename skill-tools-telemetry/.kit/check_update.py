#!/usr/bin/env python3
"""Tell whether the kit or a template installed with it has a newer version.

Usage (from the repository root; needs skill-tools and network access):
    uv run --no-project --python 3.13 .kit/check_update.py

Owned by the kit; do not edit it here. Run weekly by .github/workflows/kit-update.yml.
Exit code: 0 up to date, 1 a new version or something else to settle, 2 could not be checked.

Only the standard library is used.
"""

import json
import subprocess

COMMAND = ["skill-tools", "status", "--source", "github", "--exit-code", "--json"]
# `skill-tools status --exit-code`: 5 = something needs attention, other non-zero = it failed.
NEEDS_ATTENTION = 5
SETTLED = {"up-to-date", "customized"}


def judge(code, output):
    """Return (exit code, lines to print) for the result of COMMAND."""
    if code not in (0, NEEDS_ATTENTION):
        return 2, [f"could not check: skill-tools status exited with {code}"]
    try:
        templates = [item for scope in json.loads(output)["scopes"] for item in scope["templates"]]
        rows = [
            (item["id"], item["state"], item.get("installedVersion"), item.get("availableVersion"))
            for item in templates
        ]
    except (ValueError, KeyError, TypeError) as error:
        return 2, [f"could not check: unexpected output of skill-tools status ({error!r})"]
    if not rows:
        return 2, ["could not check: no installed template was listed"]
    new = [
        f"new version: {name} {installed} -> {available}."
        f" Read its changes with `skill-tools templates update {name} --dry-run`"
        for name, state, installed, available in rows
        if state == "outdated"
    ]
    other = [
        f"needs attention: {name} is {state}. See `skill-tools status`"
        for name, state, *_ in rows
        if state != "outdated" and state not in SETTLED
    ]
    if code == NEEDS_ATTENTION and not new and not other:
        other = ["needs attention: something other than the templates. See `skill-tools status`"]
    return (1, new + other) if new or other else (0, ["up to date"])


def main():
    try:
        result = subprocess.run(COMMAND, stdout=subprocess.PIPE, encoding="utf-8")
    except OSError as error:
        print(f"::error::could not check: {error}")
        return 2
    code, lines = judge(result.returncode, result.stdout)
    for line in lines:
        print(f"::error::{line}" if code else line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

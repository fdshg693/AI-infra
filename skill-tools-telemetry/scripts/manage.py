"""Terraform and export commands for skill-tools-telemetry (called by the justfile).

- ``init``: connect to the shared state bucket. Its name holds the account ID, so it
  is built here and never written to a file in the repository.
- ``plan``: init, then save the plan to ``temp/apply.tfplan``.
- ``apply``: apply exactly that saved plan, only when it destroys nothing.
- ``export``: write the table to ``temp/export.jsonl`` (no counters).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TF_DIR = ROOT / "terraform"
PLAN_FILE = ROOT / "temp" / "apply.tfplan"
EXPORT_FILE = ROOT / "temp" / "export.jsonl"
REGION = "ap-northeast-1"


def capture(*command: str) -> str:
    return subprocess.run(
        command, check=True, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ).stdout


def terraform(*args: str) -> None:
    subprocess.run(["terraform", f"-chdir={TF_DIR}", *args], check=True)


def destroyed(plan: dict) -> list[str]:
    """Addresses the plan deletes, replacements included."""

    return [
        change["address"]
        for change in plan.get("resource_changes", [])
        if "delete" in change["change"]["actions"]
    ]


def plain(item: dict) -> dict:
    """A DynamoDB-typed item as plain values (strings, integers, booleans)."""

    return {
        name: int(value) if kind == "N" else value
        for name, typed in item.items()
        for kind, value in typed.items()
    }


def init() -> None:
    account = capture(
        "aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text"
    ).strip()
    terraform(
        "init",
        "-input=false",
        "-reconfigure",
        "-backend-config=backend/prod.hcl",
        f"-backend-config=bucket=aws-study-tfstate-{account}-ap-northeast-1",
    )


def plan() -> None:
    init()
    PLAN_FILE.parent.mkdir(exist_ok=True)
    PLAN_FILE.unlink(missing_ok=True)
    terraform("plan", "-input=false", f"-out={PLAN_FILE}")


def apply() -> None:
    if not PLAN_FILE.is_file():
        sys.exit("error: no saved plan; run `just plan` and review it first")
    shown = json.loads(capture("terraform", f"-chdir={TF_DIR}", "show", "-json", str(PLAN_FILE)))
    addresses = destroyed(shown)
    if addresses:
        sys.exit("error: refusing a plan that destroys: " + ", ".join(addresses))
    try:
        terraform("apply", "-input=false", str(PLAN_FILE))
    finally:
        # A plan is good for one attempt: after a failure the state may have moved on.
        PLAN_FILE.unlink(missing_ok=True)


def export() -> None:
    init()
    table = capture("terraform", f"-chdir={TF_DIR}", "output", "-raw", "table_name")
    scanned = json.loads(
        capture(
            "aws", "dynamodb", "scan", "--region", REGION, "--table-name", table, "--output", "json"
        )
    )
    items = [plain(item) for item in scanned["Items"]]
    records = sorted(
        (item for item in items if not item["pk"].startswith("quota#")), key=lambda r: r["sk"]
    )
    EXPORT_FILE.parent.mkdir(exist_ok=True)
    with EXPORT_FILE.open("w", encoding="utf-8", newline="\n") as output:
        for record in records:
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"{len(records)} records -> {EXPORT_FILE}")


COMMANDS = {"init": init, "plan": plan, "apply": apply, "export": export}


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit("usage: manage.py " + "|".join(COMMANDS))
    try:
        COMMANDS[sys.argv[1]]()
    except subprocess.CalledProcessError as error:
        # The failed command has already printed its own message.
        sys.exit(error.returncode)


if __name__ == "__main__":
    main()

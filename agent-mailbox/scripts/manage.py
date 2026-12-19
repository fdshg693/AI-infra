"""Terraform, user and device commands for agent-mailbox (called by the justfile).

- ``init``: connect to the shared state bucket. Its name holds the account ID, so it
  is built here and never written to a file in the repository.
- ``plan``: init, then save the plan to ``temp/apply.tfplan``.
- ``apply``: apply exactly that saved plan, only when it destroys nothing.
- ``info``: show the URL and the resource names.
- ``user-create``: create the one web UI user (asks for the email address).
- ``devices``: list the devices.
- ``device-register`` / ``device-token`` / ``device-revoke`` NAME: the same operations as the
  web UI, run with your AWS credentials. A new token is printed once, alone on stdout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TF_DIR = ROOT / "terraform"
PLAN_FILE = ROOT / "temp" / "apply.tfplan"
REGION = "ap-northeast-1"


def capture(*command: str) -> str:
    return subprocess.run(
        command, check=True, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ).stdout


def terraform(*args: str, quiet: bool = False) -> None:
    # Commands whose result is read from stdout keep terraform's chatter out of it.
    subprocess.run(
        ["terraform", f"-chdir={TF_DIR}", *args], check=True, stdout=sys.stderr if quiet else None
    )


def destroyed(plan: dict) -> list[str]:
    """Addresses the plan deletes, replacements included."""

    return [
        change["address"]
        for change in plan.get("resource_changes", [])
        if "delete" in change["change"]["actions"]
    ]


def init(quiet: bool = False) -> None:
    account = capture(
        "aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text"
    ).strip()
    terraform(
        "init",
        "-input=false",
        "-reconfigure",
        "-backend-config=backend/prod.hcl",
        f"-backend-config=bucket=aws-study-tfstate-{account}-ap-northeast-1",
        quiet=quiet,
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


def info() -> None:
    init(quiet=True)
    terraform("output")


def output(name: str) -> str:
    init(quiet=True)
    return capture("terraform", f"-chdir={TF_DIR}", "output", "-raw", name)


def user_create() -> None:
    import boto3

    pool = output("user_pool_id")
    cognito = boto3.client("cognito-idp", region_name=REGION)
    if cognito.list_users(UserPoolId=pool, Limit=1)["Users"]:
        sys.exit("error: the user already exists; this mailbox has exactly one")
    email = input("Email address of the web UI user: ").strip()
    if "@" not in email:
        sys.exit("error: not an email address")
    cognito.admin_create_user(
        UserPoolId=pool,
        Username=email,
        UserAttributes=[
            {"Name": "email", "Value": email},
            {"Name": "email_verified", "Value": "true"},
        ],
        DesiredDeliveryMediums=["EMAIL"],
    )
    print("Created. Sign in with the temporary password from the email within 3 days.")


def device_commands() -> object:
    """The Lambda's own module, pointed at the deployed table."""

    os.environ["TABLE_NAME"] = output("table_name")
    os.environ["AWS_DEFAULT_REGION"] = REGION
    sys.path.insert(0, str(ROOT / "lambda"))
    import devices

    return devices


def print_devices() -> None:
    for device in device_commands().listing()["devices"]:
        state = "revoked" if device["revoked_at"] else "active"
        print(f"{device['name']}\t{state}\tlast used: {device['last_used_at'] or '-'}")


def device_register(name: str) -> None:
    devices = device_commands()
    import validate

    print(devices.register(validate.device_name(name, "name"))["token"])


def device_token(name: str) -> None:
    print(device_commands().reissue(name)["token"])


def device_revoke(name: str) -> None:
    device_commands().revoke(name)
    print(f"revoked {name}")


COMMANDS: dict[str, Callable[[], None]] = {
    "init": init,
    "plan": plan,
    "apply": apply,
    "info": info,
    "user-create": user_create,
    "devices": print_devices,
}
DEVICE_COMMANDS: dict[str, Callable[[str], None]] = {
    "device-register": device_register,
    "device-token": device_token,
    "device-revoke": device_revoke,
}


def main() -> None:
    match sys.argv[1:]:
        case [command] if command in COMMANDS:
            run = COMMANDS[command]
        case [command, name] if command in DEVICE_COMMANDS:

            def run() -> None:
                DEVICE_COMMANDS[command](name)

        case _:
            sys.exit(
                "usage: manage.py "
                + "|".join(COMMANDS)
                + " | manage.py "
                + "|".join(DEVICE_COMMANDS)
                + " NAME"
            )
    try:
        run()
    except subprocess.CalledProcessError as error:
        # The failed command has already printed its own message.
        sys.exit(error.returncode)
    except Exception as error:
        if type(error).__name__ != "ApiError":
            raise
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()

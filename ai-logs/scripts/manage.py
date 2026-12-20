"""Commands for the OTLP receiver on AWS, terraform/ingest (called by the justfile).

- ``init``: connect to the shared state bucket. Its name holds the account ID, so it
  is built here and never written to a file in the repository.
- ``plan``: init, then save the plan to ``temp/ingest.tfplan``.
- ``apply``: apply exactly that saved plan, only when it destroys nothing, then write
  the URL to ``.env`` (``INGEST_ENDPOINT``).
- ``token``: make a new token. The token goes to ``.env`` (``INGEST_TOKEN``), its sha256
  to ``terraform.tfvars``, next to the ones already there. Neither is printed.
- ``verify``: send a synthetic log to the live endpoint and look for it in S3.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # infra/ai-logs
TF_DIR = ROOT / "terraform" / "ingest"
TFVARS_FILE = TF_DIR / "terraform.tfvars"
ENV_FILE = ROOT / ".env"
PLAN_FILE = ROOT / "temp" / "ingest.tfplan"
REGION = "ap-northeast-1"

_HASH_LIST = re.compile(r"^token_sha256s[ \t]*=[ \t]*\[([^\]]*)\]", re.MULTILINE)


def capture(*command: str) -> str:
    return subprocess.run(
        command, check=True, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ).stdout


def terraform(*args: str) -> None:
    subprocess.run(["terraform", f"-chdir={TF_DIR}", *args], check=True)


def output(name: str) -> str:
    return capture("terraform", f"-chdir={TF_DIR}", "output", "-raw", name)


def destroyed(plan: dict) -> list[str]:
    """Addresses the plan deletes, replacements included."""

    return [
        change["address"]
        for change in plan.get("resource_changes", [])
        if "delete" in change["change"]["actions"]
    ]


def read_local(path: Path) -> str:
    if not path.is_file():
        sys.exit(f"error: {path} not found; copy it from the .example file next to it")
    return path.read_text(encoding="utf-8")


def write_private(path: Path, text: str) -> None:
    """Replace a file in one step, readable by the owner only."""

    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(descriptor, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
    temporary.replace(path)


def with_env_value(text: str, key: str, value: str) -> str:
    """The .env text with one key set; every other line stays as it is."""

    line = f"{key}={value}"
    text, count = re.subn(rf"^{key}=.*$", lambda _: line, text, flags=re.MULTILINE)
    if count:
        return text
    return text + ("" if not text or text.endswith("\n") else "\n") + line + "\n"


def env_value(text: str, key: str) -> str:
    match = re.search(rf"^{key}=(.*)$", text, re.MULTILINE)
    value = match[1].strip() if match else ""
    if not value:
        sys.exit(f"error: {key} is empty in {ENV_FILE}")
    return value


def with_token_hash(text: str, digest: str) -> str:
    """The tfvars text with one more hash in ``token_sha256s``."""

    match = _HASH_LIST.search(text)
    if not match:
        sys.exit(f"error: no `token_sha256s = [...]` in {TFVARS_FILE}")
    hashes = [*re.findall(r'"([^"]*)"', match[1]), digest]
    items = "".join(f'  "{value}",\n' for value in hashes)
    return text[: match.start()] + f"token_sha256s = [\n{items}]" + text[match.end() :]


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
        sys.exit("error: no saved plan; run `just ingest-plan` and review it first")
    read_local(ENV_FILE)  # fail before the apply, not after it
    shown = json.loads(capture("terraform", f"-chdir={TF_DIR}", "show", "-json", str(PLAN_FILE)))
    addresses = destroyed(shown)
    if addresses:
        sys.exit("error: refusing a plan that destroys: " + ", ".join(addresses))
    try:
        terraform("apply", "-input=false", str(PLAN_FILE))
    finally:
        # A plan is good for one attempt: after a failure the state may have moved on.
        PLAN_FILE.unlink(missing_ok=True)
    endpoint = output("ingest_endpoint")
    write_private(ENV_FILE, with_env_value(read_local(ENV_FILE), "INGEST_ENDPOINT", endpoint))
    print("INGEST_ENDPOINT -> .env")


def token() -> None:
    value = secrets.token_urlsafe(32)
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    env = with_env_value(read_local(ENV_FILE), "INGEST_TOKEN", value)
    tfvars = with_token_hash(read_local(TFVARS_FILE), digest)
    write_private(TFVARS_FILE, tfvars)
    write_private(ENV_FILE, env)
    print("INGEST_TOKEN -> .env, its sha256 -> terraform/ingest/terraform.tfvars")
    print("It works after `just ingest-plan` and `just ingest-apply`.")


def post(url: str, body: bytes, bearer: str | None) -> int:
    headers = {"content-type": "application/json"}
    if bearer is not None:
        headers["authorization"] = f"Bearer {bearer}"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    print(f"  HTTP {status} in {time.monotonic() - started:.2f} s")
    return status


def synthetic_log(now_ns: int) -> bytes:
    record = {"timeUnixNano": str(now_ns), "body": {"stringValue": "ai-logs.verify"}}
    service = {"key": "service.name", "value": {"stringValue": "ai-logs-verify"}}
    return json.dumps(
        {
            "resourceLogs": [
                {
                    "resource": {"attributes": [service]},
                    "scopeLogs": [{"scope": {"name": "ai-logs-verify"}, "logRecords": [record]}],
                }
            ]
        }
    ).encode("utf-8")


def stored_count(bucket: str, digest: str, days: set[str]) -> int:
    total = 0
    for day in sorted(days):
        listed = capture(
            *("aws", "s3api", "list-objects-v2", "--region", REGION, "--bucket", bucket),
            *("--prefix", f"otlp/{day}/{digest}", "--query", "length(Contents || `[]`)"),
            *("--output", "text"),
        )
        total += int(listed)
    return total


def verify() -> None:
    env = read_local(ENV_FILE)
    endpoint = env_value(env, "INGEST_ENDPOINT").rstrip("/")
    bearer = env_value(env, "INGEST_TOKEN")
    bucket = output("logs_bucket")
    body = synthetic_log(time.time_ns())
    digest = hashlib.sha256(body).hexdigest()
    days = {f"{datetime.now(UTC):%Y/%m/%d}"}
    failures = 0

    def check(name: str, actual: int, expected: int) -> None:
        nonlocal failures
        failures += actual != expected
        print(f"{'ok' if actual == expected else 'NG'}: {name}: {actual} (expect {expected})")

    logs, metrics = f"{endpoint}/v1/logs", f"{endpoint}/v1/metrics"
    check("valid token", post(logs, body, bearer), 200)
    check("same body again", post(logs, body, bearer), 200)
    check("no token", post(logs, body, None), 401)
    check("wrong token", post(logs, body, "wrong"), 401)
    check("other path", post(metrics, body, bearer), 404)
    days.add(f"{datetime.now(UTC):%Y/%m/%d}")
    check("objects in S3", stored_count(bucket, digest, days), 1)
    if failures:
        sys.exit(f"error: {failures} check(s) failed")


COMMANDS = {"init": init, "plan": plan, "apply": apply, "token": token, "verify": verify}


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

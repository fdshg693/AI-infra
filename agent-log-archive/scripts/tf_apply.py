"""Apply the agent-log-archive Terraform plan only when it destroys nothing.

`terraform apply <planfile>` uses the plan already checked. A non-empty connection
string already in `.env` is left as-is.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

_PLAN = re.compile(r"Plan: (\d+) to add, (\d+) to change, (\d+) to destroy\.")


def destroy_count(text: str) -> int | None:
    found = _PLAN.findall(text)
    if not found:
        return None
    return int(found[-1][2])


def plan_summary(text: str) -> str | None:
    found = list(_PLAN.finditer(text))
    if not found:
        return None
    return found[-1].group(0)


def _output(tf_dir: Path, name: str) -> str:
    result = subprocess.run(
        ["terraform", f"-chdir={tf_dir}", "output", "-raw", name],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(name)
    return result.stdout.strip()


def merge_env_file(path: Path, updates: dict[str, str]) -> list[str]:
    """Write keys that are missing or empty. Leave a non-empty value untouched."""
    example = path.with_name(".env.example")
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    elif example.is_file():
        text = example.read_text(encoding="utf-8")
    else:
        text = ""
    lines = text.splitlines()
    seen: dict[str, tuple[int, str]] = {}
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        if key:
            seen[key] = (index, value.strip().strip("'\""))
    written: list[str] = []
    for key, value in updates.items():
        if key in seen and seen[key][1]:
            continue
        new_line = f"{key}={value}"
        if key in seen:
            lines[seen[key][0]] = new_line
        else:
            lines.append(new_line)
        written.append(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return written


def write_env(root: Path) -> int:
    tf_dir = root / "terraform"
    try:
        connection = _output(tf_dir, "primary_connection_string")
        container = _output(tf_dir, "container_name")
    except RuntimeError:
        print("error: terraform output failed", file=sys.stderr)
        return 1
    written = merge_env_file(
        root / ".env",
        {
            "AZURE_STORAGE_CONNECTION_STRING": connection,
            "AZURE_STORAGE_CONTAINER": container,
        },
    )
    for key in ("AZURE_STORAGE_CONNECTION_STRING", "AZURE_STORAGE_CONTAINER"):
        print("set" if key in written else "kept", key)
    return 0


def apply_if_safe(root: Path) -> int:
    tf_dir = root / "terraform"
    plan_path = root / "temp" / "apply.tfplan"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.unlink(missing_ok=True)
    planned = subprocess.run(
        [
            "terraform",
            f"-chdir={tf_dir}",
            "plan",
            "-input=false",
            "-detailed-exitcode",
            f"-out={plan_path}",
        ],
        cwd=root,
    )
    try:
        if planned.returncode == 1:
            return 1
        if planned.returncode not in (0, 2):
            print(f"error: terraform plan status={planned.returncode}", file=sys.stderr)
            return 1
        if planned.returncode == 2:
            shown = subprocess.run(
                ["terraform", f"-chdir={tf_dir}", "show", "-no-color", str(plan_path)],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if shown.returncode != 0:
                print("error: terraform show failed", file=sys.stderr)
                return 1
            destroys = destroy_count(shown.stdout)
            summary = plan_summary(shown.stdout)
            if summary:
                print(summary)
            if destroys != 0:
                print("error: refusing apply because the plan destroys resources", file=sys.stderr)
                return 1
            applied = subprocess.run(
                ["terraform", f"-chdir={tf_dir}", "apply", "-input=false", str(plan_path)],
                cwd=root,
            )
            if applied.returncode != 0:
                return applied.returncode
        return write_env(root)
    finally:
        plan_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(__file__).resolve().parents[1]
    if args == ["env"]:
        return write_env(root)
    if args:
        print("error: usage is tf_apply.py [env]", file=sys.stderr)
        return 2
    return apply_if_safe(root)


if __name__ == "__main__":
    sys.exit(main())

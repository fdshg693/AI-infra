"""Write the Speech resource's key/region/endpoint into the azspeech CLI's global config.

The key is read from `az cognitiveservices account keys list` into memory and written
straight to the config file. It is never printed, so it does not end up in an agent's
conversation log. Resource names come from `terraform output -json` (run `just tf-apply` first).

Usage (via `just set-cli-key`): set_cli_key.py [--config PATH] [--key-name key1|key2]
Stdlib only, so it runs with `uv run --no-project`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TF_DIR = Path(__file__).resolve().parent.parent / "terraform"
MANAGED_KEYS = ("key", "region", "endpoint")


def default_config_path() -> Path:
    # Must match tools/azspeech's global config location (~/.config/azspeech/config.toml).
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "azspeech" / "config.toml"


def run(cmd: list[str]) -> str:
    exe = shutil.which(cmd[0])
    if exe is None:
        sys.exit(f"error: `{cmd[0]}` was not found on PATH")
    proc = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True)
    if proc.returncode != 0:
        # stderr from az/terraform never contains the key itself
        sys.exit(f"error: `{' '.join(cmd[:3])} ...` failed:\n{proc.stderr.strip()}")
    return proc.stdout


def terraform_outputs() -> dict[str, str]:
    raw = json.loads(run(["terraform", f"-chdir={TF_DIR}", "output", "-json"]))
    needed = ("resource_group_name", "account_name", "region", "endpoint")
    missing = [k for k in needed if k not in raw]
    if missing:
        sys.exit(f"error: terraform outputs {missing} are missing. Run `just tf-apply` first.")
    return {k: str(raw[k]["value"]) for k in needed}


def fetch_key(rg: str, name: str, key_name: str) -> str:
    key = run(
        [
            "az",
            "cognitiveservices",
            "account",
            "keys",
            "list",
            "--resource-group",
            rg,
            "--name",
            name,
            "--query",
            key_name,
            "--output",
            "tsv",
        ]
    ).strip()
    if not key:
        sys.exit("error: az returned an empty key")
    return key


def toml_str(value: str) -> str:
    return json.dumps(value)  # a JSON string is a valid TOML basic string


def update_config(text: str, values: dict[str, str]) -> str:
    """Replace or insert top-level `key = ...` lines, keeping every other line as is."""
    lines = text.splitlines()
    first_table = next(
        (i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines)
    )
    top, rest = lines[:first_table], lines[first_table:]
    remaining = dict(values)
    for i, line in enumerate(top):
        m = re.match(r"\s*([A-Za-z0-9_-]+)\s*=", line)
        if m and m.group(1) in remaining:
            k = m.group(1)
            top[i] = f"{k} = {toml_str(remaining.pop(k))}"
    insert = [f"{k} = {toml_str(v)}" for k, v in remaining.items()]
    while top and not top[-1].strip():
        top.pop()
    top.extend(insert)
    if rest:
        top.append("")
    return "\n".join(top + rest) + "\n"


def write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=default_config_path())
    parser.add_argument("--key-name", choices=("key1", "key2"), default="key1")
    args = parser.parse_args()

    out = terraform_outputs()
    key = fetch_key(out["resource_group_name"], out["account_name"], args.key_name)
    existing = args.config.read_text(encoding="utf-8") if args.config.exists() else ""
    values = {"key": key, "region": out["region"], "endpoint": out["endpoint"].rstrip("/")}
    write_private(args.config, update_config(existing, values))
    print(
        f"Wrote {', '.join(MANAGED_KEYS)} for {out['account_name']} ({out['region']}) "
        f"to {args.config} (key not shown)"
    )


if __name__ == "__main__":
    main()

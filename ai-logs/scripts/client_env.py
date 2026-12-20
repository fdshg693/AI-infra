#!/usr/bin/env python3
"""Manage the Claude Code / Codex CLI -> ai-logs OTLP client settings on this machine.

Reads INGEST_ENDPOINT / INGEST_TOKEN from infra/ai-logs/.env. Subcommands:

  emit          - print export/$env: statements for the CURRENT shell only.
                  A child process cannot mutate its parent shell's environment,
                  so the caller must eval/dot-source the output.
  install       - merge the vars into the "env" key of Claude Code's settings.
  purge         - remove those keys from the same place.
  codex-install - add [otel] to ~/.codex/config.toml of the OS this runs on.
  codex-purge   - remove that [otel].

Targets of install / purge (--target, default "auto"):

  auto    - Windows: "all". Anything else (macOS, Linux, inside WSL): "local".
  local   - ~/.claude/settings.json of the user running this script, on any OS.
  windows - the same file, but only accepted on Windows.
  wsl     - ~/.claude/settings.json inside a WSL distro (--distro), from Windows.
            The JSON is piped to `wsl.exe` over stdin and merged by `jq` on the
            WSL side, so the token never appears on a command line.
  all     - windows + wsl.
  managed - managed-settings.d/ai-logs.json of the OS this runs on, for machines
            whose ~/.claude/settings.json is synced from elsewhere. Needs admin
            rights: sudo is called here on macOS/Linux, Windows needs an
            elevated shell. install then removes the keys from
            ~/.claude/settings.json, so they are defined in one place.

Why settings.json and not environment variables: the "env" key of
~/.claude/settings.json is shared by the CLI and the VS Code extension and is
applied however Claude Code is launched. Windows User environment variables
only reach a process if its launcher picked them up (an already-running VS Code
keeps its old environment), and they never reach WSL. install/purge also delete
the Windows User environment variables written by older versions of this
script, so the two places cannot disagree.

Every target is checked before the first write. Other keys are kept, the old file
is copied to <name>.ai-logs.bak with the same mode, and the new one replaces it
atomically. Values are never printed except by emit.

Invoked via the `env-*` / `codex-*` recipes (see justfile).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # infra/ai-logs
ENV_FILE = ROOT / ".env"

REQUIRED_KEYS = ("INGEST_ENDPOINT", "INGEST_TOKEN")
# Every key install writes; purge removes exactly these (and nothing else).
MANAGED_KEYS = (
    "CLAUDE_CODE_ENABLE_TELEMETRY",
    "OTEL_LOGS_EXPORTER",
    "OTEL_EXPORTER_OTLP_PROTOCOL",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_HEADERS",
)
DEFAULT_DISTRO = "Ubuntu-24.04"
BACKUP_SUFFIX = ".ai-logs.bak"


def load_env_file(path):
    if not path.is_file():
        sys.exit(
            f"error: {path} not found. Copy .env.example to .env and fill in "
            f"{'/'.join(REQUIRED_KEYS)} (see docs/client-setup.md)."
        )
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    missing = [k for k in REQUIRED_KEYS if not values.get(k)]
    if missing:
        hint = ""
        if values.get("SERVER_IP"):
            hint = (
                ". SERVER_IP / OTLP_AUTH_TOKEN are for the old VM and are no longer used: "
                "copy the INGEST_* values from the .env of a device that already has them"
            )
        sys.exit(f"error: {path} is missing values for: {', '.join(missing)}{hint}")
    # The Function URL ends with "/"; "<url>//v1/logs" would be a 404.
    values["INGEST_ENDPOINT"] = values["INGEST_ENDPOINT"].rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9.:-]+", values["INGEST_ENDPOINT"]):
        sys.exit(f"error: INGEST_ENDPOINT in {path} must be https://<host>, without a path")
    return values


def derive_vars(env):
    # JSON, not protobuf or gRPC: the receiving Lambda accepts only application/json.
    v = {
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "OTEL_LOGS_EXPORTER": "otlp",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
        "OTEL_EXPORTER_OTLP_ENDPOINT": env["INGEST_ENDPOINT"],
        "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer {env['INGEST_TOKEN']}",
    }
    assert tuple(v) == MANAGED_KEYS
    return v


def render_set(shell, v):
    if shell == "bash":
        return "\n".join(f'export {k}="{val}"' for k, val in v.items())
    return "\n".join(f'$env:{k} = "{val}"' for k, val in v.items())


# --- file helpers -------------------------------------------------------------


def _read_bytes(path):
    """Return the file's bytes, or None when it does not exist."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        sys.exit(f"error: cannot read {path}: {e.strerror}")


def _replace_file(path, old, new):
    """Atomically replace `path` (whose content was `old`) with `new`, keeping a backup.

    Stops when the file changed after it was read: Claude Code and Codex write to it too.
    """
    path = path.resolve()  # keep a symlinked settings file a symlink
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")  # mode 600
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new)
        if old is not None:
            shutil.copymode(path, tmp)
            shutil.copy2(path, path.with_name(path.name + BACKUP_SUFFIX))
        if _read_bytes(path) != old:
            sys.exit(f"error: {path} changed while it was being updated; run this again")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _check_writable(path):
    folder = path.resolve().parent
    while not folder.exists():
        folder = folder.parent
    if not os.access(folder, os.W_OK):
        sys.exit(f"error: {folder} is not writable")


# --- local target: ~/.claude/settings.json of this OS --------------------------


def local_settings_path():
    return Path.home() / ".claude" / "settings.json"


def _parse_settings(path, raw):
    if raw is None or not raw.strip():
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        sys.exit(f"error: {path} is not valid JSON; fix it by hand first")
    if not isinstance(data, dict):
        sys.exit(f"error: {path} is not a JSON object")
    if not isinstance(data.get("env") or {}, dict):
        sys.exit(f'error: "env" in {path} is not a JSON object')
    return data


def _dump_settings(data):
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def local_check():
    path = local_settings_path()
    _parse_settings(path, _read_bytes(path))
    _check_writable(path)


def local_install(v):
    path = local_settings_path()
    raw = _read_bytes(path)
    data = _parse_settings(path, raw)
    env = data.get("env") or {}
    if all(env.get(k) == val for k, val in v.items()):
        print(f"[local] already up to date: {path}")
        return
    data["env"] = {**env, **v}
    _replace_file(path, raw, _dump_settings(data))
    print(f"[local] merged into {path} env: {', '.join(v)}")


def local_purge(keys):
    path = local_settings_path()
    raw = _read_bytes(path)
    data = _parse_settings(path, raw)
    env = data.get("env") or {}
    removed = [k for k in keys if k in env]
    if not removed:
        print(f"[local] nothing to remove in {path}")
        return
    for k in removed:
        del env[k]
    if not env:
        del data["env"]
    _replace_file(path, raw, _dump_settings(data))
    print(f"[local] removed from {path} env: {', '.join(removed)}")


# --- managed target: managed-settings.d/ai-logs.json of this OS ----------------


def managed_path():
    if os.name == "nt":
        base = Path(r"C:\Program Files\ClaudeCode")
    elif sys.platform == "darwin":
        base = Path("/Library/Application Support/ClaudeCode")
    else:
        base = Path("/etc/claude-code")
    return base / "managed-settings.d" / "ai-logs.json"


def managed_check():
    path = managed_path()
    if os.name == "nt":
        import ctypes

        if not ctypes.windll.shell32.IsUserAnAdmin():
            sys.exit("error: run this from an elevated shell (Run as administrator)")
    elif os.geteuid() != 0 and not shutil.which("sudo"):
        sys.exit("error: sudo not found; it is needed to write the managed settings")
    data = _parse_settings(path, _read_bytes(path))
    if set(data) - {"env"} or set(data.get("env") or {}) - set(MANAGED_KEYS):
        sys.exit(f"error: {path} has settings this script did not write; move them first")


def _as_root(script, *args):
    prefix = [] if os.geteuid() == 0 else ["sudo"]
    if subprocess.run([*prefix, "sh", "-c", script, "sh", *map(str, args)]).returncode != 0:
        sys.exit("error: failed to change the managed settings")


# The temporary name does not end in .json, so Claude Code never loads it.
_MANAGED_WRITE = """
set -eu
umask 022
mkdir -p "$2"
t="$2/ai-logs.json.tmp"
trap 'rm -f "$t"' EXIT
install -m 600 -o "$3" -g "$4" "$1" "$t"
mv -f "$t" "$2/ai-logs.json"
"""


def _managed_write_windows(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    user = subprocess.run(["whoami"], check=True, capture_output=True, text=True).stdout.strip()
    try:
        tmp.write_bytes(b"")
        # Restrict the empty file first, then write the token. SIDs: Administrators, SYSTEM.
        subprocess.run(
            ["icacls", str(tmp), "/inheritance:r", "/grant:r"]
            + ["*S-1-5-32-544:F", "*S-1-5-18:F", f"{user}:R"],
            check=True,
            capture_output=True,
        )
        tmp.write_bytes(payload)
        os.replace(tmp, path)
    except (OSError, subprocess.CalledProcessError) as e:
        sys.exit(f"error: failed to write {path}: {type(e).__name__}")
    finally:
        tmp.unlink(missing_ok=True)


def managed_install(v):
    path = managed_path()
    payload = _dump_settings({"env": v})
    if _read_bytes(path) == payload:
        print(f"[managed] already up to date: {path}")
        return
    if os.name == "nt":
        _managed_write_windows(path, payload)
    else:
        with tempfile.NamedTemporaryFile() as f:  # mode 600
            f.write(payload)
            f.flush()
            _as_root(_MANAGED_WRITE, f.name, path.parent, os.getuid(), os.getgid())
    # An unreadable managed file is silently ignored by Claude Code.
    if _read_bytes(path) != payload:
        sys.exit(f"error: {path} does not have the expected content")
    print(f"[managed] wrote {path} env: {', '.join(v)}")


def managed_purge():
    path = managed_path()
    if not path.exists():
        print(f"[managed] nothing to remove: {path}")
        return
    if os.name == "nt":
        path.unlink()
    else:
        _as_root('rm -f "$1"', path)
    print(f"[managed] removed {path}")


# --- legacy Windows User environment variables -------------------------------


def remove_legacy_user_env_vars(keys):
    """Delete the Windows User env vars that older versions of this script set."""
    if os.name != "nt":
        return
    # [NullString]::Value, not $null: PowerShell turns $null into "" for a .NET string
    # parameter, which leaves the variable behind with an empty value instead of deleting it.
    stmts = "; ".join(
        f'if ($null -ne [Environment]::GetEnvironmentVariable("{k}", "User")) '
        f'{{ [Environment]::SetEnvironmentVariable("{k}", [NullString]::Value, "User"); Write-Output "{k}" }}'
        for k in keys
    )
    try:
        out = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", stmts],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
    except (FileNotFoundError, subprocess.CalledProcessError) as e:
        sys.exit(f"error: failed to run pwsh: {e}")
    if out:
        print(f"[windows] removed legacy Windows User env vars: {', '.join(out)}")


# --- wsl target: ~/.claude/settings.json inside the distro --------------------

# Settings file checks shared by the preflight and the writes. `readlink -f` keeps a
# symlinked settings file a symlink.
_WSL_CHECK = r"""
set -euo pipefail
command -v jq >/dev/null || { echo "jq is not installed in this distro" >&2; exit 3; }
f=$(readlink -f "$HOME/.claude/settings.json" || echo "$HOME/.claude/settings.json")
if [ -s "$f" ]; then
  jq -e 'type == "object" and ((.env // {}) | type == "object")' "$f" >/dev/null 2>&1 ||
    { echo "$f is not a JSON object with an object env; fix it by hand first" >&2; exit 4; }
fi
"""

# stdin carries the JSON payload. It is saved to a 0600 temp file (jq cannot open
# /dev/stdin when wsl.exe's stdin is a pipe) and read with --slurpfile, so it never hits argv.
_WSL_PREAMBLE = (
    _WSL_CHECK
    + r"""
umask 077
mkdir -p "$(dirname "$f")"
[ -s "$f" ] || echo '{}' > "$f"
tmp=$(mktemp "$f.XXXXXX"); pf=$(mktemp); old=$(mktemp)
trap 'rm -f "$tmp" "$pf" "$old"' EXIT
cat > "$pf"
cat "$f" > "$old"
"""
)

_WSL_COMMIT = r"""
if cmp -s <(jq -S . "$old") <(jq -S . "$tmp"); then echo "$f (no change)"; exit 0; fi
cp -p "$f" "$f@BAK@"
chmod --reference="$f" "$tmp"
cmp -s "$f" "$old" || { echo "$f changed while it was being updated; run this again" >&2; exit 5; }
mv -f "$tmp" "$f"
echo "$f"
""".replace("@BAK@", BACKUP_SUFFIX)

_WSL_INSTALL = (
    _WSL_PREAMBLE
    + r"""
jq --slurpfile p "$pf" '.env = ((.env // {}) + $p[0])' "$old" > "$tmp"
"""
    + _WSL_COMMIT
)

_WSL_PURGE = (
    _WSL_PREAMBLE
    + r"""
jq --slurpfile p "$pf" '
  reduce $p[0][] as $k (.; if .env then del(.env[$k]) else . end)
  | if .env == {} then del(.env) else . end' "$old" > "$tmp"
"""
    + _WSL_COMMIT
)


def _run_wsl(distro, script, payload):
    try:
        r = subprocess.run(
            ["wsl.exe", "-d", distro, "-e", "bash", "-c", script],
            input=json.dumps(payload).encode("utf-8"),
            capture_output=True,
        )
    except FileNotFoundError:
        sys.exit("error: wsl.exe not found (use `windows` as the target on a machine without WSL)")
    # wsl.exe's own error messages are UTF-16LE; bash output is UTF-8.
    out = r.stdout.decode("utf-8", "replace").strip()
    err = r.stderr.decode("utf-8", "replace").replace("\x00", "").strip()
    if r.returncode != 0:
        sys.exit(f"error: [wsl:{distro}] failed (exit {r.returncode}): {err}")
    return out


def wsl_check(distro):
    _run_wsl(distro, _WSL_CHECK, None)


def wsl_install(v, distro):
    path = _run_wsl(distro, _WSL_INSTALL, v)
    print(f"[wsl:{distro}] merged into: {path}")


def wsl_purge(keys, distro):
    path = _run_wsl(distro, _WSL_PURGE, list(keys))
    print(f"[wsl:{distro}] removed from: {path}")


# --- Codex CLI: [otel] in ~/.codex/config.toml ---------------------------------

_TABLE = re.compile(r"\s*\[")
_OTEL_TABLE = re.compile(r"\s*\[\s*otel\s*[.\]]")


def codex_config_path():
    home = os.environ.get("CODEX_HOME")
    return (Path(home) if home else Path.home() / ".codex") / "config.toml"


def codex_block(env):
    # Unlike Claude Code, Codex does not append the per-signal path to the endpoint.
    endpoint = json.dumps(f"{env['INGEST_ENDPOINT']}/v1/logs")
    auth = json.dumps(f"Bearer {env['INGEST_TOKEN']}")
    # max_bytes = 0 drops the output of the commands Codex runs; their arguments are still sent.
    return f"""[otel]
environment = "production"
log_user_prompt = false

[otel.tool_result]
max_bytes = 0

[otel.exporter.otlp-http]
endpoint = {endpoint}
protocol = "json"
headers = {{ "Authorization" = {auth} }}
"""


def _vm_otel(endpoint, auth):
    """The [otel] that older versions of this script wrote for the VM."""
    exporter = {"endpoint": endpoint, "protocol": "binary", "headers": {"Authorization": auth}}
    return {
        "environment": "production",
        "log_user_prompt": False,
        "exporter": {"otlp-http": exporter},
    }


def _ours(otel, endpoint=None):
    """Whether this script wrote `otel`, for any token.

    With `endpoint`, the current form must point there; the VM form always counts.
    """
    try:
        exporter = otel["exporter"]["otlp-http"]
        url, auth = exporter["endpoint"], exporter["headers"]["Authorization"]
        if re.fullmatch(r"https://[^/:]+:4318/v1/logs", url) and otel == _vm_otel(url, auth):
            return True
        base, token = url.removesuffix("/v1/logs"), auth.removeprefix("Bearer ")
    except (KeyError, TypeError, AttributeError):
        return False
    if endpoint and base != endpoint:
        return False
    same = codex_block({"INGEST_ENDPOINT": base, "INGEST_TOKEN": token})
    return otel == tomllib.loads(same)["otel"]


def _parse_codex(path, raw):
    try:
        text = (raw or b"").decode("utf-8")
        return text, tomllib.loads(text)
    except ValueError:
        sys.exit(f"error: {path} is not valid TOML; fix it by hand first")


def _without_otel(text):
    """Drop the [otel] tables line by line; comments before the next table stay."""
    kept, block, inside = [], [], False
    for line in text.splitlines(keepends=True):
        if _TABLE.match(line):
            if inside:
                kept += _trailing_comments(block)
            inside, block = bool(_OTEL_TABLE.match(line)), []
            if inside and kept and not kept[-1].strip():
                kept.pop()  # the blank line codex-install put before the block
        (block if inside else kept).append(line)
    if inside:
        kept += _trailing_comments(block)
    return "".join(kept)


def _trailing_comments(lines):
    end = len(lines)
    while end and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
        end -= 1
    return lines[end:]


def _write_codex(path, raw, data, new_text, otel):
    """Write new_text after checking that nothing but [otel] differs."""
    expected = {k: v for k, v in data.items() if k != "otel"}
    if otel is not None:
        expected["otel"] = otel
    try:
        safe = tomllib.loads(new_text) == expected
    except tomllib.TOMLDecodeError:
        safe = False
    if not safe:
        sys.exit(f"error: cannot edit [otel] in {path} safely; edit it by hand")
    _replace_file(path, raw, new_text.encode("utf-8"))


def cmd_codex_install(args):
    env = load_env_file(ENV_FILE)
    path = codex_config_path()
    raw = _read_bytes(path)
    text, data = _parse_codex(path, raw)
    block = codex_block(env)
    otel = tomllib.loads(block)["otel"]
    if data.get("otel") == otel:
        print(f"[codex] already up to date: {path}")
        return
    if "otel" in data and not _ours(data["otel"], env["INGEST_ENDPOINT"]):
        sys.exit(
            f"error: {path} already has a different [otel]; nothing was changed. "
            "Remove it first (`just codex-purge` if this script wrote it for another endpoint)"
        )
    base = _without_otel(text) if "otel" in data else text
    if base and not base.endswith("\n"):
        base += "\n"
    new = base + ("\n" if base else "") + block
    if "\r\n" in text:
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
    _write_codex(path, raw, data, new, otel)
    print(f"[codex] wrote [otel] to {path}; restart running Codex sessions to pick this up")


def cmd_codex_purge(args):
    path = codex_config_path()
    raw = _read_bytes(path)
    text, data = _parse_codex(path, raw)
    if "otel" not in data:
        print(f"[codex] nothing to remove in {path}")
        return
    if not _ours(data["otel"]):
        sys.exit(f"error: [otel] in {path} was not written by this script; nothing was changed")
    _write_codex(path, raw, data, _without_otel(text), None)
    print(f"[codex] removed [otel] from {path}")


# --- commands -----------------------------------------------------------------


def _targets(args):
    target = args.target
    if os.name == "nt":
        if target == "auto":
            target = "all"
    elif target == "auto":
        target = "local"
    elif target in ("windows", "wsl", "all"):
        sys.exit(f"error: target {target!r} works only on Windows; use `local` here")
    return {"all": ("local", "wsl"), "windows": ("local",)}.get(target, (target,))


def _check_targets(targets, distro):
    """Stop before the first write unless every target can be used."""
    if "managed" in targets:
        managed_check()
    if "local" in targets or "managed" in targets:
        local_check()
    if "wsl" in targets:
        wsl_check(distro)


def cmd_emit(args):
    print(render_set(args.shell, derive_vars(load_env_file(ENV_FILE))))


def cmd_install(args):
    v = derive_vars(load_env_file(ENV_FILE))
    targets = _targets(args)
    if "local" in targets and managed_path().exists():
        sys.exit(
            f"error: {managed_path()} exists and wins over ~/.claude/settings.json. "
            "Use the `managed` target, or purge it first"
        )
    _check_targets(targets, args.distro)
    if "managed" in targets:
        managed_install(v)
        local_purge(MANAGED_KEYS)
        remove_legacy_user_env_vars(MANAGED_KEYS)
    if "local" in targets:
        local_install(v)
        remove_legacy_user_env_vars(MANAGED_KEYS)
    if "wsl" in targets:
        wsl_install(v, args.distro)
    print(
        "restart running Claude Code sessions (CLI / VS Code window) to pick this up; "
        "new sessions read the settings at startup"
    )


def cmd_purge(args):
    targets = _targets(args)
    _check_targets(targets, args.distro)
    if "managed" in targets:
        managed_purge()
    if "local" in targets:
        local_purge(MANAGED_KEYS)
        remove_legacy_user_env_vars(MANAGED_KEYS)
        if managed_path().exists():
            print(f"note: {managed_path()} is still there (purge the `managed` target)")
    if "wsl" in targets:
        wsl_purge(MANAGED_KEYS, args.distro)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("emit")
    p.add_argument("--shell", choices=["bash", "pwsh"], default="pwsh")
    p.set_defaults(func=cmd_emit)
    for name, fn in (("install", cmd_install), ("purge", cmd_purge)):
        p = sub.add_parser(name)
        p.add_argument(
            "--target",
            choices=["auto", "local", "windows", "wsl", "all", "managed"],
            default="auto",
        )
        p.add_argument("--distro", default=DEFAULT_DISTRO)
        p.set_defaults(func=fn)
    sub.add_parser("codex-install").set_defaults(func=cmd_codex_install)
    sub.add_parser("codex-purge").set_defaults(func=cmd_codex_purge)

    args = parser.parse_args()
    if args.action != "emit" and os.environ.get("SUDO_USER"):
        sys.exit("error: run this without sudo; it asks for the password when needed")
    args.func(args)


if __name__ == "__main__":
    main()

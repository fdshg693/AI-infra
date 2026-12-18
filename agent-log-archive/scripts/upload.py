"""Upload one gzip object per agent-logs session to a private Azure Blob container.

Stdout never receives session JSON. Failures name the blob key and HTTP status only.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

# agent-logs TOOL_NAMES. This script does not import that package.
TOOLS = ("claude", "cursor", "cline", "kilo", "antigravity", "codex")
SINCE_OVERLAP = timedelta(hours=24)


class UploadError(Exception):
    def __init__(self, key: str, status: object):
        self.key = key
        self.status = status
        super().__init__(f"error: blob operation failed key={key} status={status}")


class AlreadyRunning(Exception):
    pass


class StateError(Exception):
    def __init__(self, tool: str):
        super().__init__(f"error: bad succeeded_at tool={tool}")


def archive_root() -> Path:
    return Path(__file__).resolve().parents[1]


def lock_path(root: Path | None = None) -> Path:
    """Shared by upload and ingest so the two never run at once."""
    return (archive_root() if root is None else root) / "temp" / "run.lock"


def find_umbrella(start: Path) -> Path | None:
    current = start.resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".umbrella-root").is_file():
            return candidate
    return None


def valid_session_id(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > 200:
        return False
    if value in (".", "..") or value.endswith(".") or value.endswith(" "):
        return False
    return not any(ord(ch) < 32 or ch in "/\\" for ch in value)


def object_key(tool: str, session_id: str, digest: str) -> str:
    return f"{tool}/{session_id}/{digest}.jsonl.gz"


def since_stamp(succeeded_at: datetime) -> str:
    if succeeded_at.tzinfo is None:
        raise ValueError("succeeded_at must be timezone-aware")
    earlier = succeeded_at - SINCE_OVERLAP
    return earlier.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def should_advance(returncode: int, dropped: int, warned: bool) -> bool:
    return returncode == 0 and dropped == 0 and not warned


def stderr_warned(stderr: bytes) -> bool:
    return any(line.lstrip().startswith(b"warning:") for line in stderr.splitlines())


def write_gzip(src: Path, dest: Path) -> None:
    # filename="" keeps the temp path out of the header, so the same NDJSON
    # gzips to the same bytes (mtime is also fixed at 0).
    with (
        src.open("rb") as raw,
        dest.open("wb") as out,
        gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as gz,
    ):
        shutil.copyfileobj(raw, gz)


def _parse_line(line: bytes) -> dict | None:
    if not line.endswith(b"\n"):
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    return obj


class SessionBuf:
    def __init__(self, stage: Path):
        stage.mkdir(parents=True, exist_ok=True)
        self.path = stage / f"{uuid.uuid4().hex}.jsonl"
        self._fh = self.path.open("wb")
        self._hasher = hashlib.sha256()
        self.session_id: str | None = None
        self.tool: str | None = None
        self.tainted = False
        self.digest: str | None = None

    def write(self, line: bytes) -> None:
        if not line.endswith(b"\n"):
            self.tainted = True
        self._fh.write(line)
        self._hasher.update(line)

    def close(self) -> None:
        if self.digest is not None:
            return
        self._fh.close()
        self.digest = self._hasher.hexdigest()

    def discard(self) -> None:
        if not self._fh.closed:
            self._fh.close()
        self.path.unlink(missing_ok=True)


class ExportReader:
    """Split an export stream into complete session files. Partial sessions are dropped."""

    def __init__(self, stage: Path, expect_tool: str):
        self.stage = stage
        self.expect_tool = expect_tool
        self.current: SessionBuf | None = None
        self.done: list[SessionBuf] = []
        self.dropped = 0

    def push(self, line: bytes) -> None:
        obj = _parse_line(line)
        if obj is not None and obj.get("record") == "session":
            self._seal(keep=True)
            buf = SessionBuf(self.stage)
            buf.write(line)
            sid = obj.get("id")
            tool = obj.get("tool")
            if not valid_session_id(sid) or tool != self.expect_tool:
                buf.tainted = True
            else:
                buf.session_id = sid
                buf.tool = str(tool)
            self.current = buf
            return
        if self.current is None:
            self.dropped += 1
            return
        self.current.write(line)
        if (
            obj is None
            or obj.get("record") != "event"
            or obj.get("session_id") != self.current.session_id
        ):
            self.current.tainted = True

    def finish(self, *, keep_last: bool) -> None:
        self._seal(keep=keep_last)

    def _seal(self, *, keep: bool) -> None:
        buf = self.current
        self.current = None
        if buf is None:
            return
        if keep and not buf.tainted and buf.session_id and buf.tool:
            buf.close()
            self.done.append(buf)
            return
        buf.discard()
        self.dropped += 1


def publish_session(store, buf: SessionBuf, cache: Path | None = None) -> None:
    """PUT the gzip when the hash is absent, then delete older keys for the session.

    After a new object is visible, the gzip is copied under ``cache`` so ingest can
    read those bytes instead of downloading them. A hash that is already stored is
    not copied again.
    """
    if buf.digest is None or not buf.session_id or not buf.tool:
        raise UploadError(buf.session_id or "", "incomplete")
    key = object_key(buf.tool, buf.session_id, buf.digest)
    prefix = f"{buf.tool}/{buf.session_id}/"
    gz: Path | None = None
    if not store.exists(key):
        gz = buf.path.with_suffix(".jsonl.gz")
        write_gzip(buf.path, gz)
        try:
            store.put(key, gz)
        except Exception:
            gz.unlink(missing_ok=True)
            raise
    if not store.exists(key):
        if gz is not None:
            gz.unlink(missing_ok=True)
        raise UploadError(key, "not-visible")
    if gz is not None:
        if cache is not None:
            dest = cache / key
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(gz, dest)
            except OSError:
                dest.unlink(missing_ok=True)
        gz.unlink(missing_ok=True)
    for old in store.list_prefix(prefix):
        if old != key:
            store.delete(old)


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {"version": 1, "tools": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {"version": 1, "tools": {}}
    data.setdefault("version", 1)
    tools = data.get("tools")
    if not isinstance(tools, dict):
        data["tools"] = {}
    return data


def save_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def remember(state: dict, tool: str, session_id: str, digest: str) -> None:
    entry = state.setdefault("tools", {}).setdefault(tool, {})
    entry.setdefault("sessions", {})[session_id] = digest


def mark_success(state: dict, tool: str, when: datetime) -> None:
    entry = state.setdefault("tools", {}).setdefault(tool, {})
    entry["succeeded_at"] = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tool_since(state: dict, tool: str) -> str | None:
    entry = state.get("tools", {}).get(tool, {})
    raw = entry.get("succeeded_at") if isinstance(entry, dict) else None
    if not raw:
        return None
    if not isinstance(raw, str):
        raise StateError(tool)
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StateError(tool) from exc
    if when.tzinfo is None:
        raise StateError(tool)
    return since_stamp(when)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _lock_pid(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.isdigit():
        return None
    return int(text)


def _steal_stale(path: Path) -> bool:
    pid = _lock_pid(path)
    if pid is not None and _pid_alive(pid):
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def acquire_lock(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if not _steal_stale(path):
                raise AlreadyRunning() from None
            continue
        os.write(fd, str(os.getpid()).encode())
        return fd
    raise AlreadyRunning()


class RunLock:
    def __init__(self, path: Path):
        self.path = path
        self.fd: int | None = None

    def __enter__(self) -> RunLock:
        self.fd = acquire_lock(self.path)
        return self

    def __exit__(self, *exc: object) -> bool:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.path.unlink(missing_ok=True)
        return False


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


def load_env_file(path: Path) -> None:
    """Fill missing environment keys. Existing values win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or key in os.environ:
            continue
        os.environ[key] = value.strip().strip("'\"")


class AzureStore:
    def __init__(self, container, tier):
        self.container = container
        self.tier = tier

    def exists(self, key: str) -> bool:
        blob = self.container.get_blob_client(key)
        try:
            blob.get_blob_properties()
        except Exception as exc:
            if type(exc).__name__ == "ResourceNotFoundError":
                return False
            raise UploadError(key, getattr(exc, "status_code", type(exc).__name__)) from None
        return True

    def put(self, key: str, path: Path) -> None:
        blob = self.container.get_blob_client(key)
        with path.open("rb") as handle:
            try:
                blob.upload_blob(handle, overwrite=False, standard_blob_tier=self.tier)
            except Exception as exc:
                if type(exc).__name__ == "ResourceExistsError":
                    return
                raise UploadError(key, getattr(exc, "status_code", type(exc).__name__)) from None

    def delete(self, key: str) -> None:
        try:
            self.container.delete_blob(key)
        except Exception as exc:
            if type(exc).__name__ == "ResourceNotFoundError":
                return
            raise UploadError(key, getattr(exc, "status_code", type(exc).__name__)) from None

    def list_prefix(self, prefix: str) -> list[str]:
        kwargs = {"name_starts_with": prefix} if prefix else {}
        try:
            return [blob.name for blob in self.container.list_blobs(**kwargs)]
        except Exception as exc:
            raise UploadError(prefix, getattr(exc, "status_code", type(exc).__name__)) from None

    def list_objects(self) -> list[tuple[str, datetime]]:
        try:
            found: list[tuple[str, datetime]] = []
            for blob in self.container.list_blobs():
                modified = blob.last_modified or datetime.now(timezone.utc)
                if modified.tzinfo is None:
                    modified = modified.replace(tzinfo=timezone.utc)
                found.append((blob.name, modified.astimezone(timezone.utc)))
            return found
        except Exception as exc:
            raise UploadError("list", getattr(exc, "status_code", type(exc).__name__)) from None

    def download(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        blob = self.container.get_blob_client(key)
        try:
            with path.open("wb") as handle:
                blob.download_blob().readinto(handle)
        except Exception as exc:
            path.unlink(missing_ok=True)
            if type(exc).__name__ == "ResourceNotFoundError":
                raise UploadError(key, 404) from None
            raise UploadError(key, getattr(exc, "status_code", type(exc).__name__)) from None


def connect() -> AzureStore:
    conn = os.environ.get("AZURE_STORAGE_CONNECTION_STRING", "").strip()
    container_name = os.environ.get("AZURE_STORAGE_CONTAINER", "").strip()
    if not conn:
        raise UploadError("AZURE_STORAGE_CONNECTION_STRING", "missing")
    if not container_name:
        raise UploadError("AZURE_STORAGE_CONTAINER", "missing")
    from azure.storage.blob import BlobServiceClient, StandardBlobTier

    client = BlobServiceClient.from_connection_string(conn)
    container = client.get_container_client(container_name)
    return AzureStore(container, StandardBlobTier.HOT)


def find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    mise = shutil.which("mise")
    if not mise:
        candidates: list[Path] = []
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "mise" / "mise.exe")
        candidates.append(Path.home() / ".local" / "bin" / "mise.exe")
        for candidate in candidates:
            if candidate.is_file():
                mise = str(candidate)
                break
    if not mise:
        return None
    result = subprocess.run([mise, "which", "uv"], capture_output=True, text=True)
    if result.returncode != 0:
        return None
    path = result.stdout.strip()
    return path or None


def export_env() -> dict[str, str]:
    """Environment for the nested `uv run`. This script itself runs under `uv run --with-requirements`,
    whose VIRTUAL_ENV makes the inner uv print a `warning:` line, and any warning keeps the success time
    from advancing. Drop it so the export uses its own project environment quietly."""
    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    return env


def _read_stderr(stream, sink: bytearray) -> None:
    for line in stream:
        sink.extend(line)


def upload_tool(
    uv: str,
    umbrella: Path,
    store,
    state: dict,
    stage: Path,
    tool: str,
    cache: Path | None = None,
) -> int:
    try:
        since = tool_since(state, tool)
    except StateError as exc:
        print(exc, file=sys.stderr)
        return 1
    started = datetime.now(timezone.utc).replace(microsecond=0)
    cmd = [
        uv,
        "run",
        "--project",
        str(umbrella / "agent-compat" / "logs" / "agent-logs"),
        "agent-logs",
        "export",
        "--tool",
        tool,
    ]
    if since:
        cmd.extend(["--since", since])
    proc = subprocess.Popen(
        cmd, cwd=umbrella, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=export_env()
    )
    stderr = bytearray()
    thread = threading.Thread(target=_read_stderr, args=(proc.stderr, stderr))
    thread.start()
    reader = ExportReader(stage, tool)
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            reader.push(line)
        thread.join()
        code = proc.wait()
        reader.finish(keep_last=code in (0, 2))
        warned = stderr_warned(bytes(stderr))
        blob_error = False
        try:
            for buf in reader.done:
                try:
                    publish_session(store, buf, cache=cache)
                except UploadError as exc:
                    print(exc, file=sys.stderr)
                    blob_error = True
                    break
                if buf.session_id and buf.digest:
                    remember(state, tool, buf.session_id, buf.digest)
        finally:
            for buf in reader.done:
                buf.discard()
        if blob_error or code not in (0, 2):
            if code not in (0, 2):
                print(f"error: export failed tool={tool} status={code}", file=sys.stderr)
            return 1
        if not should_advance(code, reader.dropped, warned):
            print(f"error: export incomplete tool={tool} status={code}", file=sys.stderr)
            return 2
        mark_success(state, tool, started)
        return 0
    finally:
        if reader.current is not None:
            reader.current.discard()
        if proc.poll() is None:
            proc.kill()
            thread.join(timeout=5)


def cmd_upload(tools: list[str], *, lock: bool = True) -> int:
    root = archive_root()
    umbrella = find_umbrella(root)
    if umbrella is None:
        print("error: .umbrella-root not found", file=sys.stderr)
        return 1
    uv = find_uv()
    if uv is None:
        print("error: uv not found", file=sys.stderr)
        return 1
    load_env_file(root / ".env")
    try:
        store = connect()
    except UploadError as exc:
        print(exc, file=sys.stderr)
        return 1
    state_path = root / "temp" / "state.json"
    stage = root / "temp" / "stage"
    cache = root / "temp" / "objects"

    def run() -> int:
        state = load_state(state_path)
        worst = 0
        for tool in tools:
            code = upload_tool(uv, umbrella, store, state, stage, tool, cache)
            save_state(state_path, state)
            worst = max(worst, code)
        return worst

    if not lock:
        return run()
    try:
        with RunLock(lock_path(root)):
            return run()
    except AlreadyRunning:
        print("error: upload already running", file=sys.stderr)
        return 1


def cmd_daily(tools: list[str]) -> int:
    """Upload, then ingest, while holding the shared lock across both."""
    root = archive_root()
    if find_umbrella(root) is None:
        print("error: .umbrella-root not found", file=sys.stderr)
        return 1
    try:
        with RunLock(lock_path(root)):
            code = cmd_upload(tools, lock=False)
            import ingest

            ingest_code = ingest.cmd_ingest(lock=False)
            return max(code, ingest_code)
    except AlreadyRunning:
        print("error: upload already running", file=sys.stderr)
        return 1


def cmd_list() -> int:
    root = archive_root()
    load_env_file(root / ".env")
    try:
        store = connect()
    except UploadError as exc:
        print(exc, file=sys.stderr)
        return 1
    try:
        for blob in store.container.list_blobs():
            print(f"{blob.name}\t{blob.size}")
    except Exception as exc:
        status = getattr(exc, "status_code", type(exc).__name__)
        print(f"error: blob operation failed key=list status={status}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in {"upload", "list", "env", "daily"}:
        args = ["upload", *args]
    parser = argparse.ArgumentParser(description="Upload agent-logs sessions to a private blob")
    sub = parser.add_subparsers(dest="command", required=True)
    up = sub.add_parser("upload")
    up.add_argument("--tool", action="append", choices=TOOLS)
    daily = sub.add_parser("daily")
    daily.add_argument("--tool", action="append", choices=TOOLS)
    sub.add_parser("list")
    sub.add_parser("env")
    parsed = parser.parse_args(args)
    try:
        if parsed.command == "list":
            return cmd_list()
        if parsed.command == "env":
            import tf_apply

            return tf_apply.write_env(archive_root())
        tools = parsed.tool or list(TOOLS)
        if parsed.command == "daily":
            return cmd_daily(tools)
        return cmd_upload(tools)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())

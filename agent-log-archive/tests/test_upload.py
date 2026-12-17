"""Unit tests for the upload path. They do not read real logs or call Azure."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tf_apply  # noqa: E402
import upload  # noqa: E402


def _line(obj: dict) -> bytes:
    return json.dumps(obj).encode() + b"\n"


def _session(sid: str, tool: str = "claude") -> bytes:
    return _line({"record": "session", "id": sid, "tool": tool})


def _event(sid: str, text: str) -> bytes:
    return _line({"record": "event", "session_id": sid, "text": text})


class MemStore:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.puts: list[str] = []
        self.visible = True
        self.fail_delete = False

    def exists(self, key: str) -> bool:
        return key in self.blobs

    def put(self, key: str, path: Path) -> None:
        self.puts.append(key)
        if self.visible:
            self.blobs[key] = path.read_bytes()

    def delete(self, key: str) -> None:
        if self.fail_delete:
            raise upload.UploadError(key, 500)
        self.blobs.pop(key, None)

    def list_prefix(self, prefix: str) -> list[str]:
        return [key for key in self.blobs if key.startswith(prefix)]


def test_since_is_24h_earlier_with_z() -> None:
    src = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)
    assert upload.since_stamp(src) == "2026-11-25T03:00:00Z"


def test_since_rejects_naive() -> None:
    with pytest.raises(ValueError):
        upload.since_stamp(datetime(2026, 11, 26, 3, 0))


def test_should_advance_only_on_clean_export() -> None:
    assert upload.should_advance(0, 0, False)
    assert not upload.should_advance(2, 0, True)
    assert not upload.should_advance(0, 1, False)
    assert not upload.should_advance(1, 0, False)


def test_session_id_rejects_path_separators() -> None:
    assert upload.valid_session_id("ses_abc")
    assert not upload.valid_session_id("a/b")
    assert not upload.valid_session_id("a\\b")
    assert not upload.valid_session_id("")
    assert not upload.valid_session_id("..")
    assert not upload.valid_session_id("id.")


def test_object_key() -> None:
    assert upload.object_key("claude", "abc", "ff") == "claude/abc/ff.jsonl.gz"


def test_gzip_is_stable(tmp_path: Path) -> None:
    src = tmp_path / "in.jsonl"
    src.write_bytes(b'{"record":"session"}\n')
    first = tmp_path / "a.gz"
    second = tmp_path / "b.gz"
    upload.write_gzip(src, first)
    upload.write_gzip(src, second)
    body = first.read_bytes()
    assert body == second.read_bytes()
    assert body[4:8] == b"\x00\x00\x00\x00"


def test_reader_hashes_each_complete_session(tmp_path: Path) -> None:
    reader = upload.ExportReader(tmp_path, "claude")
    lines = [
        _session("s1"),
        _event("s1", "one"),
        _session("s2"),
        _event("s2", "two"),
    ]
    for line in lines:
        reader.push(line)
    reader.finish(keep_last=True)
    assert reader.dropped == 0
    assert [buf.session_id for buf in reader.done] == ["s1", "s2"]
    assert reader.done[0].digest == hashlib.sha256(b"".join(lines[:2])).hexdigest()
    for buf in reader.done:
        buf.discard()


def test_reader_drops_a_truncated_session(tmp_path: Path) -> None:
    reader = upload.ExportReader(tmp_path, "claude")
    reader.push(_session("s1"))
    reader.push(b'{"record": "event", "session_id": "s1", "text": "cut')
    reader.finish(keep_last=True)
    assert reader.done == []
    assert reader.dropped == 1


def test_reader_keeps_earlier_sessions_when_the_last_is_cut(tmp_path: Path) -> None:
    reader = upload.ExportReader(tmp_path, "claude")
    reader.push(_session("s1"))
    reader.push(_event("s1", "kept"))
    reader.push(_session("s2"))
    reader.push(b'{"record":"event"')
    reader.finish(keep_last=False)
    assert [buf.session_id for buf in reader.done] == ["s1"]
    assert reader.dropped == 1
    for buf in reader.done:
        buf.discard()
    reader = upload.ExportReader(tmp_path, "claude")
    reader.push(_session("s1"))
    reader.push(_event("s1", "ok"))
    reader.finish(keep_last=False)
    assert reader.done == []
    assert reader.dropped == 1


def test_reader_drops_a_slash_id(tmp_path: Path) -> None:
    reader = upload.ExportReader(tmp_path, "claude")
    reader.push(_session("a/b"))
    reader.finish(keep_last=True)
    assert reader.dropped == 1
    assert reader.done == []


def test_publish_replaces_older_key_and_skips_same_hash(tmp_path: Path) -> None:
    reader = upload.ExportReader(tmp_path, "claude")
    reader.push(_session("s1"))
    reader.push(_event("s1", "body"))
    reader.finish(keep_last=True)
    buf = reader.done[0]
    store = MemStore()
    old = upload.object_key("claude", "s1", "0" * 64)
    store.blobs[old] = b"old"
    upload.publish_session(store, buf)
    new = upload.object_key("claude", "s1", buf.digest or "")
    assert list(store.blobs) == [new]
    assert store.puts == [new]
    upload.publish_session(store, buf)
    assert store.puts == [new]
    buf.discard()


def test_publish_copies_a_new_gzip_and_skips_the_cache_when_the_hash_exists(tmp_path: Path) -> None:
    reader = upload.ExportReader(tmp_path, "claude")
    reader.push(_session("s1"))
    reader.push(_event("s1", "body"))
    reader.finish(keep_last=True)
    buf = reader.done[0]
    store = MemStore()
    cache = tmp_path / "objects"
    upload.publish_session(store, buf, cache=cache)
    key = upload.object_key("claude", "s1", buf.digest or "")
    cached = cache / key
    assert cached.is_file()
    cached.unlink()
    upload.publish_session(store, buf, cache=cache)
    assert not cached.exists()
    assert store.puts == [key]
    buf.discard()


def test_publish_does_not_delete_until_the_new_object_is_visible(tmp_path: Path) -> None:
    reader = upload.ExportReader(tmp_path, "claude")
    reader.push(_session("s1"))
    reader.finish(keep_last=True)
    buf = reader.done[0]
    store = MemStore()
    store.visible = False
    old = upload.object_key("claude", "s1", "0" * 64)
    store.blobs[old] = b"old"
    with pytest.raises(upload.UploadError):
        upload.publish_session(store, buf)
    assert old in store.blobs
    buf.discard()


def test_merge_env_does_not_overwrite_a_secret(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "AZURE_STORAGE_CONNECTION_STRING=keep-me\nAZURE_STORAGE_CONTAINER=\n",
        encoding="utf-8",
    )
    written = upload.merge_env_file(
        path,
        {
            "AZURE_STORAGE_CONNECTION_STRING": "new-secret",
            "AZURE_STORAGE_CONTAINER": "sessions",
        },
    )
    text = path.read_text(encoding="utf-8")
    assert "keep-me" in text
    assert "new-secret" not in text
    assert "AZURE_STORAGE_CONTAINER=sessions" in text
    assert written == ["AZURE_STORAGE_CONTAINER"]


def test_destroy_count_is_not_a_substring_match() -> None:
    assert tf_apply.destroy_count("Plan: 1 to add, 0 to change, 0 to destroy.") == 0
    assert tf_apply.destroy_count("Plan: 0 to add, 0 to change, 10 to destroy.") == 10
    assert tf_apply.destroy_count("No changes. Infrastructure is up-to-date.") is None


def test_stderr_warning_line() -> None:
    assert upload.stderr_warned(b"warning: adapter failed\n")
    assert not upload.stderr_warned(b'{"record":"event","text":"warning: inside"}\n')


def test_lock_excludes_a_live_pid(tmp_path: Path) -> None:
    path = tmp_path / "run.lock"
    held = upload.acquire_lock(path)
    try:
        with pytest.raises(upload.AlreadyRunning):
            upload.acquire_lock(path)
    finally:
        os.close(held)
        path.unlink()


def test_lock_steals_when_the_recorded_pid_is_dead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "run.lock"
    path.write_text("99999999", encoding="utf-8")
    monkeypatch.setattr(upload, "_pid_alive", lambda _pid: False)
    stolen = upload.acquire_lock(path)
    os.close(stolen)
    try:
        assert upload._lock_pid(path) == os.getpid()
    finally:
        path.unlink(missing_ok=True)


def test_find_umbrella_stops_at_marker(tmp_path: Path) -> None:
    root = tmp_path / "umbrella"
    nested = root / "infra" / "agent-log-archive"
    nested.mkdir(parents=True)
    (root / ".umbrella-root").write_text("x", encoding="utf-8")
    assert upload.find_umbrella(nested) == root


def test_tool_since_reads_stored_success(tmp_path: Path) -> None:
    state = {"version": 1, "tools": {"claude": {"succeeded_at": "2026-11-26T03:00:00Z"}}}
    assert upload.tool_since(state, "claude") == "2026-11-25T03:00:00Z"
    assert upload.tool_since(state, "cursor") is None
    upload.mark_success(state, "cursor", datetime(2026, 11, 26, 1, 2, 3, tzinfo=timezone.utc))
    path = tmp_path / "state.json"
    upload.save_state(path, state)
    loaded = upload.load_state(path)
    assert loaded["tools"]["cursor"]["succeeded_at"] == "2026-11-26T01:02:03Z"


def test_export_env_drops_virtual_env(monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", "/tmp/outer-env")
    monkeypatch.setenv("KEEP_ME", "1")
    env = upload.export_env()
    assert "VIRTUAL_ENV" not in env
    assert env["KEEP_ME"] == "1"

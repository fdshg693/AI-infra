"""Ingest and search tests. They use fictional NDJSON and do not call Azure."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import ingest  # noqa: E402
import search  # noqa: E402
import upload  # noqa: E402

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
T1 = datetime(2026, 11, 2, tzinfo=timezone.utc)
T2 = datetime(2026, 11, 3, tzinfo=timezone.utc)


def _write(root: Path, tool: str, sid: str, events: list[dict], **session_fields) -> str:
    session = {
        "record": "session",
        "id": sid,
        "tool": tool,
        "started_at": "2026-11-01T00:00:00Z",
        "ended_at": "2026-11-01T01:00:00Z",
    }
    session.update(session_fields)
    raw = "".join(
        json.dumps(line, ensure_ascii=False) + "\n" for line in (session, *events)
    ).encode()
    digest = hashlib.sha256(raw).hexdigest()
    key = upload.object_key(tool, sid, digest)
    dest = root / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_path = dest.with_name(dest.name + ".raw")
    raw_path.write_bytes(raw)
    upload.write_gzip(raw_path, dest)
    raw_path.unlink()
    return key


class Tree:
    def __init__(self, root: Path):
        self.root = root
        self.when: dict[str, datetime] = {}

    def heads(self) -> list[ingest.Head]:
        found = []
        for path in sorted(self.root.rglob("*.jsonl.gz")):
            key = path.relative_to(self.root).as_posix()
            parsed = ingest.parse_key(key)
            assert parsed is not None
            tool, sid, digest = parsed
            found.append(ingest.Head(key, tool, sid, digest, self.when.get(key, T0)))
        return found

    def open_gzip(self, head: ingest.Head) -> Path:
        return self.root / head.key


def _ingest(tree: Tree, db: Path, **kwargs) -> ingest.Stats:
    conn_path = db
    stats = ingest.run_ingest(tree, conn_path, rebuild=kwargs.get("rebuild", False))
    return stats


def _open(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    return conn


def test_parse_key_accepts_only_content_addressed_objects() -> None:
    digest = "ab" * 32
    assert ingest.parse_key(f"claude/ses_1/{digest}.jsonl.gz") == ("claude", "ses_1", digest)
    assert ingest.parse_key("claude/smoke/not-a-hash") is None
    assert ingest.parse_key(f"claude/a/b/{digest}.jsonl.gz") is None
    assert ingest.parse_key("other/ses/dd.jsonl.gz") is None


def test_null_tokens_stay_null_and_raw_field_is_dropped(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    key = _write(
        root,
        "claude",
        "s1",
        [
            {
                "record": "event",
                "session_id": "s1",
                "tool": "claude",
                "kind": "raw",
                "text": "これは日本語です",
                "tokens_in": None,
                "cost": None,
                "raw": {"secret": "DO-NOT-STORE"},
            }
        ],
        path="C:/logs/a",
        cwd="C:/work",
        project="C:/work/app",
        tokens_in=None,
        cost=None,
        title="題名は日本語",
    )
    tree = Tree(root)
    tree.when[key] = T0
    db = tmp_path / "search.sqlite3"
    stats = _ingest(tree, db)
    assert stats.indexed == 1
    assert stats.errors == 0
    conn = _open(db)
    columns = [row["name"] for row in conn.execute("PRAGMA table_info(events)")]
    assert "raw" not in columns
    session = conn.execute("SELECT * FROM sessions").fetchone()
    assert session["tokens_in"] is None
    assert session["cost"] is None
    assert session["path"] == "C:/logs/a"
    assert session["cwd"] == "C:/work"
    assert session["project"] == "C:/work/app"
    event = conn.execute("SELECT * FROM events").fetchone()
    assert event["kind"] == "raw"
    assert event["tokens_in"] is None
    assert event["text"] == "これは日本語です"
    fts = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'event_fts'").fetchone()[0]
    assert "trigram" in fts
    assert "unicode61" not in fts
    shown = search.render_session(conn, "claude", "s1")
    assert shown is not None
    assert "DO-NOT-STORE" not in shown
    assert "これは日本語です" in shown
    titles, _ = search.search_hits(conn, "題名は")
    assert any(hit.label == "title" and hit.session_id == "s1" for hit in titles)
    conn.close()


def test_trigram_hits_three_characters_and_short_query_scans(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    key = _write(
        root,
        "claude",
        "s1",
        [
            {
                "record": "event",
                "session_id": "s1",
                "tool": "claude",
                "kind": "message",
                "role": "user",
                "text": "これは日本語です。検索語もあります",
            }
        ],
    )
    tree = Tree(root)
    tree.when[key] = T0
    db = tmp_path / "search.sqlite3"
    _ingest(tree, db)
    conn = _open(db)
    long_hits, _ = search.search_hits(conn, "日本語")
    assert long_hits and "日本語" in long_hits[0].snippet
    short_hits, _ = search.search_hits(conn, "検索")
    assert short_hits and "検索" in short_hits[0].snippet
    try:
        rows = conn.execute(
            "SELECT rowid FROM event_fts WHERE event_fts MATCH ?", ('"検索"',)
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    assert rows == []
    conn.close()


def test_same_hash_is_skipped_and_a_newer_hash_replaces(tmp_path: Path, capsys) -> None:
    root = tmp_path / "objects"
    old = _write(
        root,
        "claude",
        "s1",
        [{"record": "event", "session_id": "s1", "tool": "claude", "text": "OLD-BODY"}],
        ended_at="2026-11-01T01:00:00Z",
    )
    tree = Tree(root)
    tree.when[old] = T0
    db = tmp_path / "search.sqlite3"
    first = _ingest(tree, db)
    assert first.indexed == 1
    second = _ingest(tree, db)
    assert second.skipped == 1
    assert second.indexed == 0
    conn = _open(db)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1

    new = _write(
        root,
        "claude",
        "s1",
        [{"record": "event", "session_id": "s1", "tool": "claude", "text": "NEW-BODY"}],
        ended_at="2026-11-03T01:00:00Z",
    )
    tree.when[new] = T1
    third = _ingest(tree, db)
    assert third.indexed == 1
    assert third.recorded == 0
    texts = [row["text"] for row in conn.execute("SELECT text FROM events")]
    conn.close()
    conn = _open(db)
    texts = [row["text"] for row in conn.execute("SELECT text FROM events")]
    assert texts == ["NEW-BODY"]
    hits, _ = search.search_hits(conn, "NEW-BODY")
    assert len(hits) == 1
    assert search.search_hits(conn, "OLD-BODY")[0] == []
    out = capsys.readouterr().out
    assert "NEW-BODY" not in out
    assert "OLD-BODY" not in out
    conn.close()


def test_older_hash_does_not_rewind_search(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    new = _write(
        root,
        "claude",
        "s1",
        [{"record": "event", "session_id": "s1", "tool": "claude", "text": "KEEP-BODY"}],
        ended_at="2026-11-04T00:00:00Z",
    )
    old = _write(
        root,
        "claude",
        "s1",
        [{"record": "event", "session_id": "s1", "tool": "claude", "text": "DROP-BODY"}],
        ended_at="2026-11-01T00:00:00Z",
    )
    tree = Tree(root)
    tree.when[new] = T0
    tree.when[old] = T2
    db = tmp_path / "search.sqlite3"
    stats = _ingest(tree, db)
    assert stats.indexed == 1
    assert stats.recorded == 1
    conn = _open(db)
    assert [row["text"] for row in conn.execute("SELECT text FROM events")] == ["KEEP-BODY"]
    flags = {
        row["sha256"]: row["indexed"]
        for row in conn.execute("SELECT sha256, indexed FROM ingested")
    }
    assert flags[new.rsplit("/", 1)[1][:64]] == 1
    assert flags[old.rsplit("/", 1)[1][:64]] == 0
    again = _ingest(tree, db)
    assert again.skipped == 2
    assert [row["text"] for row in conn.execute("SELECT text FROM events")] == ["KEEP-BODY"]
    conn.close()


def test_equal_time_keeps_the_newer_blob_timestamp(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    early = _write(
        root,
        "cursor",
        "s2",
        [{"record": "event", "session_id": "s2", "tool": "cursor", "text": "TIE-EARLY"}],
        ended_at="2026-11-02T00:00:00Z",
    )
    tree = Tree(root)
    tree.when[early] = T0
    db = tmp_path / "search.sqlite3"
    _ingest(tree, db)
    late = _write(
        root,
        "cursor",
        "s2",
        [{"record": "event", "session_id": "s2", "tool": "cursor", "text": "TIE-LATE"}],
        ended_at="2026-11-02T00:00:00Z",
    )
    tree.when[late] = T2
    stats = _ingest(tree, db)
    assert stats.indexed == 1
    conn = _open(db)
    assert [row["text"] for row in conn.execute("SELECT text FROM events")] == ["TIE-LATE"]
    conn.close()

    older = _write(
        root,
        "cursor",
        "s2",
        [{"record": "event", "session_id": "s2", "tool": "cursor", "text": "TIE-LOSE"}],
        ended_at="2026-11-02T00:00:00Z",
    )
    tree.when[older] = T1
    stats = _ingest(tree, db)
    assert stats.indexed == 0
    assert stats.recorded == 1
    conn = _open(db)
    assert [row["text"] for row in conn.execute("SELECT text FROM events")] == ["TIE-LATE"]
    conn.close()


def test_stats_sum_session_columns_and_leave_null_blank(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    key = _write(
        root,
        "claude",
        "s1",
        [
            {
                "record": "event",
                "session_id": "s1",
                "tool": "claude",
                "text": "body",
                "tokens_in": 99,
                "cost": 4,
            }
        ],
        tokens_in=5,
        tokens_out=None,
        cost=None,
        message_count=2,
    )
    tree = Tree(root)
    tree.when[key] = T0
    db = tmp_path / "search.sqlite3"
    _ingest(tree, db)
    conn = _open(db)
    rows = search.stats_rows(conn)
    rendered = search.render_stats(rows)
    assert rows[0][4] == "5"
    assert rows[0][5] == ""
    assert rows[0][8] == ""
    assert "99" not in rendered
    assert "0.00" not in rendered
    assert "4" not in rendered
    conn.close()


def test_search_exit_codes_and_show(tmp_path: Path, monkeypatch, capsys) -> None:
    root = tmp_path / "objects"
    key = _write(
        root,
        "claude",
        "s1",
        [
            {
                "record": "event",
                "session_id": "s1",
                "tool": "claude",
                "role": "user",
                "kind": "message",
                "text": "全文は show で出す。" + ("あ" * 200),
            }
        ],
        title="長い題名",
    )
    tree = Tree(root)
    tree.when[key] = T0
    db = tmp_path / "search.sqlite3"
    _ingest(tree, db)
    monkeypatch.setattr(ingest, "default_db", lambda root=None: db)
    assert search.main(["ない語彙xyz"]) == 1
    assert search.main(["全文は"]) == 0
    out = capsys.readouterr().out
    assert "claude:s1" in out
    assert "あ" * 200 not in out
    assert search.main(["show", "claude:s1"]) == 0
    shown = capsys.readouterr().out
    assert "あ" * 200 in shown
    assert search.main(["show", "missing"]) == 1
    missing = tmp_path / "absent.sqlite3"
    monkeypatch.setattr(ingest, "default_db", lambda root=None: missing)
    assert search.main(["全文は"]) == 2


def test_ingest_refuses_the_upload_lock(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(upload, "archive_root", lambda: tmp_path)
    held = upload.acquire_lock(upload.lock_path(tmp_path))
    try:
        assert ingest.cmd_ingest() == 1
    finally:
        os.close(held)
        upload.lock_path(tmp_path).unlink(missing_ok=True)


def test_cached_gzip_is_not_downloaded_again(tmp_path: Path) -> None:
    root = tmp_path / "blob"
    key = _write(
        root,
        "claude",
        "s1",
        [{"record": "event", "session_id": "s1", "tool": "claude", "text": "cached-body"}],
    )
    cache = tmp_path / "objects"
    cached = cache / key
    cached.parent.mkdir(parents=True)
    cached.write_bytes((root / key).read_bytes())

    class Store:
        def __init__(self) -> None:
            self.downloads = 0

        def list_objects(self):
            return [(key, T0)]

        def download(self, blob_key: str, path: Path) -> None:
            self.downloads += 1
            path.write_bytes((root / blob_key).read_bytes())

    store = Store()
    db = tmp_path / "search.sqlite3"
    stats = ingest.run_ingest(ingest.BlobSource(store, cache), db, rebuild=False, cache=cache)
    assert stats.indexed == 1
    assert store.downloads == 0
    assert not cached.exists()


def test_rebuild_reads_objects_again(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    first = _write(
        root,
        "kilo",
        "s9",
        [{"record": "event", "session_id": "s9", "tool": "kilo", "text": "FIRST"}],
        ended_at="2026-11-01T00:00:00Z",
    )
    tree = Tree(root)
    tree.when[first] = T0
    db = tmp_path / "search.sqlite3"
    _ingest(tree, db)
    (root / first).unlink()
    second = _write(
        root,
        "kilo",
        "s9",
        [{"record": "event", "session_id": "s9", "tool": "kilo", "text": "SECOND"}],
        ended_at="2026-11-05T00:00:00Z",
    )
    tree.when[second] = T2
    stats = _ingest(tree, db, rebuild=True)
    assert stats.indexed == 1
    assert stats.skipped == 0
    conn = _open(db)
    assert [row["text"] for row in conn.execute("SELECT text FROM events")] == ["SECOND"]
    conn.close()

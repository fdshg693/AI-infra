"""Ingest blob gzip JSONL into a local SQLite database.

Stdout is a count summary. Session text is never printed. The database is derived
data: deleting it and running ingest again rebuilds it from the blob.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import upload

DB_NAME = "search.sqlite3"

SESSION_FIELDS = (
    "source",
    "project",
    "cwd",
    "started_at",
    "ended_at",
    "model",
    "title",
    "parent_id",
    "message_count",
    "tool_call_count",
    "tokens_in",
    "tokens_out",
    "tokens_cache_read",
    "tokens_cache_write",
    "cost",
    "path",
)
EVENT_FIELDS = (
    "ts",
    "role",
    "kind",
    "tool_name",
    "call_id",
    "text",
    "model",
    "tokens_in",
    "tokens_out",
    "tokens_cache_read",
    "tokens_cache_write",
    "cost",
)
INT_FIELDS = {
    "message_count",
    "tool_call_count",
    "tokens_in",
    "tokens_out",
    "tokens_cache_read",
    "tokens_cache_write",
}
TIME_FIELDS = {"started_at", "ended_at", "ts"}
TEXT_FIELDS = {
    "source",
    "project",
    "cwd",
    "model",
    "title",
    "parent_id",
    "path",
    "role",
    "kind",
    "tool_name",
    "call_id",
    "text",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    tool TEXT NOT NULL,
    id TEXT NOT NULL,
    source TEXT,
    project TEXT,
    cwd TEXT,
    started_at TEXT,
    ended_at TEXT,
    model TEXT,
    title TEXT,
    parent_id TEXT,
    message_count INTEGER,
    tool_call_count INTEGER,
    tokens_in INTEGER,
    tokens_out INTEGER,
    tokens_cache_read INTEGER,
    tokens_cache_write INTEGER,
    cost REAL,
    path TEXT,
    content_sha256 TEXT NOT NULL,
    blob_last_modified TEXT NOT NULL,
    PRIMARY KEY (tool, id)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts TEXT,
    role TEXT,
    kind TEXT,
    tool_name TEXT,
    call_id TEXT,
    text TEXT,
    model TEXT,
    tokens_in INTEGER,
    tokens_out INTEGER,
    tokens_cache_read INTEGER,
    tokens_cache_write INTEGER,
    cost REAL
);

CREATE INDEX IF NOT EXISTS events_by_session ON events(tool, session_id, seq);

CREATE TABLE IF NOT EXISTS ingested (
    tool TEXT NOT NULL,
    session_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    indexed INTEGER NOT NULL,
    PRIMARY KEY (tool, session_id, sha256)
);

CREATE VIRTUAL TABLE IF NOT EXISTS event_fts USING fts5(
    text,
    tokenize = 'trigram'
);

CREATE VIRTUAL TABLE IF NOT EXISTS session_fts USING fts5(
    title,
    tokenize = 'trigram'
);
"""


class IngestError(Exception):
    def __init__(self, key: str, status: object):
        self.key = key
        self.status = status
        super().__init__(f"error: ingest failed key={key} status={status}")


@dataclass(frozen=True)
class Head:
    key: str
    tool: str
    session_id: str
    sha256: str
    last_modified: datetime


@dataclass
class Stats:
    indexed: int = 0
    recorded: int = 0
    skipped: int = 0
    errors: int = 0

    def line(self) -> str:
        return (
            f"indexed={self.indexed} recorded={self.recorded} "
            f"skipped={self.skipped} errors={self.errors}"
        )


@dataclass
class _Opened:
    head: Head
    path: Path
    started_at: datetime | None
    ended_at: datetime | None


@dataclass
class _Current:
    sha256: str
    started_at: datetime | None
    ended_at: datetime | None
    last_modified: datetime


def default_db(root: Path | None = None) -> Path:
    return (archive_root() if root is None else root) / "temp" / DB_NAME


def archive_root() -> Path:
    return upload.archive_root()


def parse_key(key: str) -> tuple[str, str, str] | None:
    parts = key.split("/")
    if len(parts) != 3 or not parts[2].endswith(".jsonl.gz"):
        return None
    tool, session_id, name = parts
    digest = name[: -len(".jsonl.gz")]
    if (
        tool not in upload.TOOLS
        or len(digest) != 64
        or any(ch not in "0123456789abcdef" for ch in digest)
    ):
        return None
    if not upload.valid_session_id(session_id):
        return None
    return tool, session_id, digest


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def iso_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def field_value(column: str, record: dict) -> object:
    """Copy a normalized field. Missing and null stay None. Never coerce null to 0."""
    if column not in record:
        return None
    value = record[column]
    if value is None:
        return None
    if column in TIME_FIELDS:
        parsed = parse_time(value)
        return iso_z(parsed) if parsed else None
    if column in INT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value
    if column == "cost":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)
    if column in TEXT_FIELDS:
        return value if isinstance(value, str) else None
    return None


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    conn.executescript(SCHEMA)
    return conn


def _rank(started: datetime | None, ended: datetime | None, modified: datetime) -> tuple:
    moment = ended if ended is not None else started
    if moment is None:
        return (0, datetime.min.replace(tzinfo=timezone.utc), modified)
    return (1, moment, modified)


def _stamp(item: _Current | _Opened) -> tuple[datetime | None, datetime | None, datetime]:
    if isinstance(item, _Opened):
        return item.started_at, item.ended_at, item.head.last_modified
    return item.started_at, item.ended_at, item.last_modified


def _sha(item: _Current | _Opened) -> str:
    if isinstance(item, _Opened):
        return item.head.sha256
    return item.sha256


def _read_first(path: Path, head: Head) -> tuple[str, bytes]:
    hasher = hashlib.sha256()
    first: bytes | None = None
    try:
        with gzip.open(path, "rb") as handle:
            for line in handle:
                hasher.update(line)
                if first is None:
                    first = line
    except (OSError, EOFError):
        raise IngestError(head.key, "gzip") from None
    digest = hasher.hexdigest()
    if digest != head.sha256:
        raise IngestError(head.key, "hash-mismatch")
    if first is None or not first.endswith(b"\n"):
        raise IngestError(head.key, "truncated")
    return digest, first


def _session_times(line: bytes, head: Head) -> tuple[datetime | None, datetime | None]:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        raise IngestError(head.key, "json") from None
    if not isinstance(obj, dict) or obj.get("record") != "session":
        raise IngestError(head.key, "not-session")
    if obj.get("id") != head.session_id or obj.get("tool") != head.tool:
        raise IngestError(head.key, "identity")
    return parse_time(obj.get("started_at")), parse_time(obj.get("ended_at"))


def inspect_gzip(path: Path, head: Head) -> tuple[datetime | None, datetime | None]:
    _digest, first = _read_first(path, head)
    return _session_times(first, head)


def load_records(path: Path, head: Head) -> tuple[dict, list[dict]]:
    """Parse a gzip. The uncompressed bytes must hash to ``head.sha256``."""
    records: list[dict] = []
    hasher = hashlib.sha256()
    try:
        with gzip.open(path, "rb") as handle:
            for line in handle:
                hasher.update(line)
                if not line.endswith(b"\n"):
                    raise IngestError(head.key, "truncated")
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    raise IngestError(head.key, "json") from None
                if not isinstance(obj, dict):
                    raise IngestError(head.key, "json")
                records.append(obj)
    except IngestError:
        raise
    except (OSError, EOFError):
        raise IngestError(head.key, "gzip") from None
    if hasher.hexdigest() != head.sha256:
        raise IngestError(head.key, "hash-mismatch")
    if not records or records[0].get("record") != "session":
        raise IngestError(head.key, "not-session")
    if records[0].get("id") != head.session_id or records[0].get("tool") != head.tool:
        raise IngestError(head.key, "identity")
    events: list[dict] = []
    for obj in records[1:]:
        if obj.get("record") != "event" or obj.get("session_id") != head.session_id:
            raise IngestError(head.key, "not-event")
        tool = obj.get("tool")
        if tool is not None and tool != head.tool:
            raise IngestError(head.key, "identity")
        events.append(obj)
    return records[0], events


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _discard(path: Path, cache: Path | None) -> None:
    if cache is not None and _under(path, cache):
        path.unlink(missing_ok=True)


class BlobSource:
    """Blob objects. A gzip already in ``cache`` with the same hash is not downloaded."""

    def __init__(self, store, cache: Path):
        self.store = store
        self.cache = cache

    def heads(self) -> list[Head]:
        found: list[Head] = []
        for key, modified in self.store.list_objects():
            parsed = parse_key(key)
            if parsed is None:
                continue
            tool, session_id, digest = parsed
            if modified.tzinfo is None:
                modified = modified.replace(tzinfo=timezone.utc)
            found.append(Head(key, tool, session_id, digest, modified.astimezone(timezone.utc)))
        return found

    def open_gzip(self, head: Head) -> Path:
        dest = self.cache / head.key
        if dest.is_file():
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = dest.with_name(dest.name + f".{uuid.uuid4().hex}.partial")
        try:
            self.store.download(head.key, partial)
            os.replace(partial, dest)
        except upload.UploadError as exc:
            partial.unlink(missing_ok=True)
            raise IngestError(exc.key or head.key, exc.status) from None
        except Exception:
            partial.unlink(missing_ok=True)
            raise
        return dest


def _load_current(conn: sqlite3.Connection, tool: str, session_id: str) -> _Current | None:
    row = conn.execute(
        """SELECT content_sha256, started_at, ended_at, blob_last_modified
           FROM sessions WHERE tool = ? AND id = ?""",
        (tool, session_id),
    ).fetchone()
    if row is None:
        return None
    modified = parse_time(row["blob_last_modified"]) or datetime.min.replace(tzinfo=timezone.utc)
    return _Current(
        sha256=row["content_sha256"],
        started_at=parse_time(row["started_at"]),
        ended_at=parse_time(row["ended_at"]),
        last_modified=modified,
    )


def _replace_session(
    conn: sqlite3.Connection, session: dict, events: list[dict], head: Head
) -> None:
    tool, sid = head.tool, head.session_id
    for row in conn.execute("SELECT id FROM events WHERE tool = ? AND session_id = ?", (tool, sid)):
        conn.execute("DELETE FROM event_fts WHERE rowid = ?", (row["id"],))
    conn.execute("DELETE FROM events WHERE tool = ? AND session_id = ?", (tool, sid))
    old = conn.execute(
        "SELECT rowid FROM sessions WHERE tool = ? AND id = ?", (tool, sid)
    ).fetchone()
    if old is not None:
        conn.execute("DELETE FROM session_fts WHERE rowid = ?", (old["rowid"],))
        conn.execute("DELETE FROM sessions WHERE rowid = ?", (old["rowid"],))

    values: dict[str, object] = {column: field_value(column, session) for column in SESSION_FIELDS}
    values["tool"] = tool
    values["id"] = sid
    values["content_sha256"] = head.sha256
    values["blob_last_modified"] = iso_z(head.last_modified)
    columns = (
        "tool",
        "id",
        *SESSION_FIELDS,
        "content_sha256",
        "blob_last_modified",
    )
    conn.execute(
        f"INSERT INTO sessions ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        [values[column] for column in columns],
    )
    session_row = conn.execute(
        "SELECT rowid FROM sessions WHERE tool = ? AND id = ?",
        (tool, sid),
    ).fetchone()
    title = values.get("title")
    if isinstance(title, str) and title:
        conn.execute(
            "INSERT INTO session_fts (rowid, title) VALUES (?, ?)",
            (session_row["rowid"], title),
        )
    for seq, obj in enumerate(events):
        fields = [field_value(column, obj) for column in EVENT_FIELDS]
        cur = conn.execute(
            """INSERT INTO events (
                tool, session_id, seq, ts, role, kind, tool_name, call_id, text, model,
                tokens_in, tokens_out, tokens_cache_read, tokens_cache_write, cost
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [tool, sid, seq, *fields],
        )
        text = fields[EVENT_FIELDS.index("text")]
        if isinstance(text, str) and text:
            conn.execute("INSERT INTO event_fts (rowid, text) VALUES (?, ?)", (cur.lastrowid, text))


def _mark(
    conn: sqlite3.Connection,
    tool: str,
    session_id: str,
    opened: list[_Opened],
    winner: str,
    *,
    replaced: bool,
) -> None:
    if replaced:
        conn.execute(
            "UPDATE ingested SET indexed = 0 WHERE tool = ? AND session_id = ?", (tool, session_id)
        )
    for item in opened:
        indexed = 1 if replaced and item.head.sha256 == winner else 0
        conn.execute(
            """INSERT INTO ingested (tool, session_id, sha256, indexed)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (tool, session_id, sha256)
               DO UPDATE SET indexed = excluded.indexed""",
            (tool, session_id, item.head.sha256, indexed),
        )


def _ingest_group(
    conn: sqlite3.Connection,
    tool: str,
    session_id: str,
    opened: list[_Opened],
    cache: Path | None,
) -> tuple[int, int]:
    current = _load_current(conn, tool, session_id)
    winner: _Current | _Opened | None = current
    for item in opened:
        if winner is None or _rank(*_stamp(item)) > _rank(*_stamp(winner)):
            winner = item
    if winner is None:
        return 0, 0
    replaced = isinstance(winner, _Opened)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if isinstance(winner, _Opened):
            session, events = load_records(winner.path, winner.head)
            _replace_session(conn, session, events, winner.head)
        _mark(conn, tool, session_id, opened, _sha(winner), replaced=replaced)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    for item in opened:
        _discard(item.path, cache)
    indexed = 1 if replaced else 0
    recorded = len(opened) - indexed
    return indexed, recorded


def ingest_source(conn: sqlite3.Connection, source, cache: Path | None = None) -> Stats:
    """Index one hash per session. An older hash is recorded and does not replace the body."""
    known = {
        (row["tool"], row["session_id"], row["sha256"])
        for row in conn.execute("SELECT tool, session_id, sha256 FROM ingested")
    }
    stats = Stats()
    grouped: dict[tuple[str, str], list[Head]] = {}
    for head in source.heads():
        if (head.tool, head.session_id, head.sha256) in known:
            stats.skipped += 1
            continue
        grouped.setdefault((head.tool, head.session_id), []).append(head)

    for (tool, session_id), heads in grouped.items():
        opened: list[_Opened] = []
        failed = False
        for head in heads:
            try:
                path = source.open_gzip(head)
                try:
                    started, ended = inspect_gzip(path, head)
                except IngestError as exc:
                    if exc.status == "hash-mismatch" and cache is not None and _under(path, cache):
                        path.unlink(missing_ok=True)
                        path = source.open_gzip(head)
                        started, ended = inspect_gzip(path, head)
                    else:
                        raise
            except IngestError as exc:
                print(exc, file=sys.stderr)
                failed = True
                continue
            opened.append(_Opened(head, path, started, ended))
        if not opened:
            if failed:
                stats.errors += 1
            continue
        try:
            indexed, recorded = _ingest_group(conn, tool, session_id, opened, cache)
        except IngestError as exc:
            print(exc, file=sys.stderr)
            stats.errors += 1
            continue
        stats.indexed += indexed
        stats.recorded += recorded
        if failed:
            stats.errors += 1
    return stats


def run_ingest(source, db: Path, *, rebuild: bool, cache: Path | None = None) -> Stats:
    target = db.with_name(db.name + ".rebuild") if rebuild else db
    if rebuild:
        target.unlink(missing_ok=True)
    conn = open_db(target)
    try:
        stats = ingest_source(conn, source, cache=cache)
    except Exception:
        conn.close()
        if rebuild:
            target.unlink(missing_ok=True)
        raise
    conn.close()
    if rebuild:
        os.replace(target, db)
    return stats


def cmd_ingest(*, lock: bool = True, rebuild: bool = False, db: Path | None = None) -> int:
    root = archive_root()
    database = db or default_db(root)
    cache = root / "temp" / "objects"

    def run() -> int:
        upload.load_env_file(root / ".env")
        try:
            store = upload.connect()
        except upload.UploadError as exc:
            print(exc, file=sys.stderr)
            return 1
        source = BlobSource(store, cache)
        try:
            stats = run_ingest(source, database, rebuild=rebuild, cache=cache)
        except IngestError as exc:
            print(exc, file=sys.stderr)
            return 1
        print(stats.line())
        return 1 if stats.errors else 0

    if not lock:
        return run()
    try:
        with upload.RunLock(upload.lock_path(root)):
            return run()
    except upload.AlreadyRunning:
        print("error: upload already running", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest agent-log blobs into local SQLite")
    parser.add_argument(
        "--rebuild", action="store_true", help="rebuild the database from every object"
    )
    parser.add_argument("--db", type=Path)
    args = parser.parse_args(argv)
    try:
        return cmd_ingest(rebuild=args.rebuild, db=args.db)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())

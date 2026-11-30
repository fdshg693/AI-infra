"""Search the local archive database. This command never opens the network.

No hits exit 1, matching ``agent-logs search``. Snippets go to the terminal.
The full text is the ``show`` command. Nothing is written to a file.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import ingest
import upload

_COMMANDS = {"search", "show", "stats"}


@dataclass(frozen=True)
class Hit:
    tool: str
    session_id: str
    ts: str | None
    label: str
    snippet: str


def use_trigram(query: str) -> bool:
    return len(query) >= 3


def fts_phrase(query: str) -> str:
    return '"' + query.replace('"', '""') + '"'


def make_snippet(text: str, query: str, width: int) -> str:
    idx = text.find(query)
    if idx < 0:
        flat = text.replace("\r", " ").replace("\n", " ⏎ ")
        if len(flat) <= width:
            return flat
        return flat[: width - 1] + "…"
    half = max(width // 2, 10)
    start = max(idx - half, 0)
    end = min(idx + len(query) + half, len(text))
    body = text[start:end].replace("\r", " ").replace("\n", " ⏎ ")
    return ("…" if start > 0 else "") + body + ("…" if end < len(text) else "")


def fmt_time(value: str | None) -> str:
    parsed = ingest.parse_time(value) if value else None
    if parsed is None:
        return ""
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M")


def parse_bound(text: str, *, end: bool) -> str:
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text + ("T23:59:59Z" if end else "T00:00:00Z")
    parsed = ingest.parse_time(text)
    if parsed is None:
        raise ValueError(text)
    return ingest.iso_z(parsed)


def _label(kind: str | None, role: str | None, tool_name: str | None) -> str:
    label = kind if kind and kind != "message" else (role or "message")
    if tool_name:
        label += f" {tool_name}"
    return label


def _connect(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        print("error: search db is missing", file=sys.stderr)
        return None
    uri = "file:" + quote(path.resolve().as_posix()) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _where(tool, since, until, project, kind, *, event: bool) -> tuple[str, list]:
    clauses: list[str] = []
    params: list = []
    if tool:
        clauses.append("e.tool = ?" if event else "s.tool = ?")
        params.append(tool)
    if project:
        clauses.append("instr(lower(ifnull(s.project, '')), lower(?)) > 0")
        params.append(project)
    if event and kind:
        clauses.append("e.kind = ?")
        params.append(kind)
    time_column = "e.ts" if event else "coalesce(s.ended_at, s.started_at)"
    if since:
        clauses.append(f"{time_column} IS NOT NULL AND {time_column} >= ?")
        params.append(since)
    if until:
        clauses.append(f"{time_column} IS NOT NULL AND {time_column} <= ?")
        params.append(until)
    if not clauses:
        return "", []
    return " AND " + " AND ".join(clauses), params


def search_hits(
    conn: sqlite3.Connection,
    query: str,
    *,
    tool: str | None = None,
    since: str | None = None,
    until: str | None = None,
    project: str | None = None,
    kind: str | None = None,
    limit: int = 100,
    width: int = 120,
) -> tuple[list[Hit], bool]:
    trigram = use_trigram(query)
    match = fts_phrase(query) if trigram else query
    event_where, event_params = _where(tool, since, until, project, kind, event=True)
    title_where, title_params = _where(tool, since, until, project, None, event=False)
    fetch = None if limit == 0 else limit + 1
    limit_sql = "" if fetch is None else " LIMIT ?"

    if trigram:
        event_sql = f"""
            SELECT e.tool, e.session_id, e.ts, e.role, e.kind, e.tool_name, e.text, e.seq
            FROM event_fts
            JOIN events e ON e.id = event_fts.rowid
            JOIN sessions s ON s.tool = e.tool AND s.id = e.session_id
            WHERE event_fts MATCH ?{event_where}
            ORDER BY e.ts, e.seq
            {limit_sql}
        """
        title_sql = f"""
            SELECT s.tool, s.id, coalesce(s.ended_at, s.started_at) AS ts, s.title
            FROM session_fts
            JOIN sessions s ON s.rowid = session_fts.rowid
            WHERE session_fts MATCH ?{title_where}
            ORDER BY ts, s.id
            {limit_sql}
        """
        event_args: list = [match, *event_params]
        title_args: list = [match, *title_params]
    else:
        event_sql = f"""
            SELECT e.tool, e.session_id, e.ts, e.role, e.kind, e.tool_name, e.text, e.seq
            FROM events e
            JOIN sessions s ON s.tool = e.tool AND s.id = e.session_id
            WHERE instr(ifnull(e.text, ''), ?) > 0{event_where}
            ORDER BY e.ts, e.seq
            {limit_sql}
        """
        title_sql = f"""
            SELECT s.tool, s.id, coalesce(s.ended_at, s.started_at) AS ts, s.title
            FROM sessions s
            WHERE instr(ifnull(s.title, ''), ?) > 0{title_where}
            ORDER BY ts, s.id
            {limit_sql}
        """
        event_args = [query, *event_params]
        title_args = [query, *title_params]
    if fetch is not None:
        event_args.append(fetch)
        title_args.append(fetch)

    hits: list[Hit] = []
    for row in conn.execute(title_sql, title_args):
        title = row["title"] or ""
        hits.append(
            Hit(
                tool=row["tool"],
                session_id=row["id"],
                ts=row["ts"],
                label="title",
                snippet=make_snippet(title, query, width),
            )
        )
    for row in conn.execute(event_sql, event_args):
        text = row["text"] or ""
        hits.append(
            Hit(
                tool=row["tool"],
                session_id=row["session_id"],
                ts=row["ts"],
                label=_label(row["kind"], row["role"], row["tool_name"]),
                snippet=make_snippet(text, query, width),
            )
        )
    hits.sort(key=lambda hit: (hit.ts or "", hit.tool, hit.session_id, hit.label))
    if limit == 0 or len(hits) <= limit:
        return hits, False
    return hits[:limit], True


def render_hit(hit: Hit) -> str:
    return f"{hit.tool}:{hit.session_id}  {fmt_time(hit.ts)}  {hit.label}\n  {hit.snippet}"


def render_session(conn: sqlite3.Connection, tool: str, session_id: str) -> str | None:
    session = conn.execute(
        "SELECT * FROM sessions WHERE tool = ? AND id = ?",
        (tool, session_id),
    ).fetchone()
    if session is None:
        return None
    lines = [
        f"# {tool}:{session_id}  {session['source'] or ''}  {session['project'] or session['cwd'] or ''}"
    ]
    if session["title"]:
        lines.append(f"# {session['title']}")
    events = conn.execute(
        "SELECT * FROM events WHERE tool = ? AND session_id = ? ORDER BY seq",
        (tool, session_id),
    )
    for event in events:
        label = _label(event["kind"], event["role"], event["tool_name"])
        tok = ""
        if event["tokens_in"] is not None or event["tokens_out"] is not None:
            inn = "" if event["tokens_in"] is None else f"{event['tokens_in']:,}"
            out = "" if event["tokens_out"] is None else f"{event['tokens_out']:,}"
            tok = f"  [in={inn} out={out}]"
        lines.append("")
        lines.append(f"[{fmt_time(event['ts'])}] {label}{tok}")
        if event["text"]:
            lines.append("  " + event["text"].replace("\n", "\n  "))
    return "\n".join(lines)


def _cell(value: object, *, money: bool = False) -> str:
    if value is None:
        return ""
    if money:
        return f"{float(value):.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def stats_rows(conn: sqlite3.Connection, tool: str | None = None) -> list[tuple]:
    params: list = []
    where = ""
    if tool:
        where = " WHERE tool = ?"
        params.append(tool)
    rows = conn.execute(
        f"""SELECT tool,
                   COUNT(*) AS sessions,
                   SUM(message_count) AS message_count,
                   SUM(tool_call_count) AS tool_call_count,
                   SUM(tokens_in) AS tokens_in,
                   SUM(tokens_out) AS tokens_out,
                   SUM(tokens_cache_read) AS tokens_cache_read,
                   SUM(tokens_cache_write) AS tokens_cache_write,
                   SUM(cost) AS cost
            FROM sessions{where}
            GROUP BY tool
            ORDER BY tool""",
        params,
    ).fetchall()
    body = [
        (
            row["tool"],
            _cell(row["sessions"]),
            _cell(row["message_count"]),
            _cell(row["tool_call_count"]),
            _cell(row["tokens_in"]),
            _cell(row["tokens_out"]),
            _cell(row["tokens_cache_read"]),
            _cell(row["tokens_cache_write"]),
            _cell(row["cost"], money=True),
        )
        for row in rows
    ]
    if not rows:
        return body

    def add(column: str) -> object:
        total = None
        for row in rows:
            value = row[column]
            if value is None:
                continue
            total = value if total is None else total + value
        return total

    body.append(
        (
            "TOTAL",
            _cell(add("sessions")),
            _cell(add("message_count")),
            _cell(add("tool_call_count")),
            _cell(add("tokens_in")),
            _cell(add("tokens_out")),
            _cell(add("tokens_cache_read")),
            _cell(add("tokens_cache_write")),
            _cell(add("cost"), money=True),
        )
    )
    return body


def render_stats(rows: list[tuple]) -> str:
    head = ("TOOL", "SESSIONS", "MSGS", "TOOL CALLS", "IN", "OUT", "CACHE R", "CACHE W", "COST $")
    data = [[str(cell) for cell in row] for row in rows]
    widths = [len(cell) for cell in head]
    for row in data:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    fmt = "  ".join(f"{{:<{width}}}" for width in widths)

    def line(cells: list[str]) -> str:
        return fmt.format(*cells).rstrip()

    return "\n".join([line(list(head)), *[line(row) for row in data]])


def _split_ref(ref: str, tool: str | None) -> tuple[str | None, str]:
    if tool:
        return tool, ref
    if ":" in ref:
        name, _, session_id = ref.partition(":")
        if name in upload.TOOLS and session_id:
            return name, session_id
    return None, ref


def _resolve_show(conn: sqlite3.Connection, ref: str, tool: str | None) -> tuple[str, str] | str:
    name, session_id = _split_ref(ref, tool)
    if name:
        return name, session_id
    rows = conn.execute("SELECT tool FROM sessions WHERE id = ?", (session_id,)).fetchall()
    if not rows:
        return "missing"
    if len(rows) > 1:
        return "ambiguous"
    return rows[0]["tool"], session_id


def _db_from(args, explicit: Path | None) -> Path:
    return explicit or ingest.default_db()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] not in _COMMANDS and args[0] not in {"-h", "--help"}:
        args = ["search", *args]
    parser = argparse.ArgumentParser(description="Search the local agent-log archive")
    parser.add_argument("--db", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--tool", choices=upload.TOOLS)
    search.add_argument("--since", help="ISO date or time (UTC, Z). A date includes that day")
    search.add_argument("--until")
    search.add_argument("--project", help="case-insensitive substring of the project path")
    search.add_argument("--kind")
    search.add_argument("-n", "--limit", type=int, default=100, help="max hits (0 = all)")
    search.add_argument("--width", type=int, default=120)

    show = sub.add_parser("show")
    show.add_argument("session", help="session id or tool:session_id")
    show.add_argument("--tool", choices=upload.TOOLS)

    stats = sub.add_parser("stats")
    stats.add_argument("--tool", choices=upload.TOOLS)

    parsed = parser.parse_args(args)
    conn = _connect(_db_from(parsed, parsed.db))
    if conn is None:
        return 2
    try:
        if parsed.command == "stats":
            print(render_stats(stats_rows(conn, parsed.tool)))
            return 0
        if parsed.command == "show":
            resolved = _resolve_show(conn, parsed.session, parsed.tool)
            if resolved == "ambiguous":
                print("error: ambiguous session id", file=sys.stderr)
                return 2
            if resolved == "missing":
                print("error: session not found", file=sys.stderr)
                return 1
            tool, session_id = resolved
            text = render_session(conn, tool, session_id)
            if text is None:
                print("error: session not found", file=sys.stderr)
                return 1
            print(text)
            return 0
        if not parsed.query:
            print("error: empty query", file=sys.stderr)
            return 2
        try:
            since = parse_bound(parsed.since, end=False) if parsed.since else None
            until = parse_bound(parsed.until, end=True) if parsed.until else None
        except ValueError:
            print("error: bad time", file=sys.stderr)
            return 2
        try:
            hits, truncated = search_hits(
                conn,
                parsed.query,
                tool=parsed.tool,
                since=since,
                until=until,
                project=parsed.project,
                kind=parsed.kind,
                limit=parsed.limit,
                width=parsed.width,
            )
        except sqlite3.OperationalError as exc:
            print(f"error: query failed status={exc.__class__.__name__}", file=sys.stderr)
            return 2
        for hit in hits:
            print(render_hit(hit))
        if truncated:
            print(f"(stopped at --limit {parsed.limit})", file=sys.stderr)
        return 0 if hits else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

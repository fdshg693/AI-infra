"""Read the logs kept in S3 (called by the justfile; needs AWS credentials).

- ``logs``: the newest entries, in local time.
- ``search``: filter by time, service, label and regex.
- ``pull``: write one JSONL file per UTC date, for jq or DuckDB.
- ``list``: what is stored, per UTC date.

Two formats are read as one kind of row, ``{"ts_ns", "ts", "labels", "line"}``:

- ``otlp/yyyy/mm/dd/<sha256>.json.gz``: OTLP bodies as the clients sent them. The date is
  when they arrived, so the days around the requested ones are read too.
- ``archive/yyyy/mm/dd.jsonl.gz``: rows exported from Loki in the VM days. The date is the
  event's own. ``to_row`` names and formats things as Loki did, so one filter fits both.

Downloads are cached in ``temp/logs/`` under their S3 keys.
"""

from __future__ import annotations

import argparse
import functools
import gzip
import json
import os
import re
import subprocess
import sys
from collections import defaultdict, deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal
from pathlib import Path

import boto3
import manage
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

CACHE_DIR = manage.ROOT / "temp" / "logs"
WORKERS = 16
JST = timezone(timedelta(hours=9), "JST")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
ONE_DAY = timedelta(days=1)

_KEY = re.compile(r"(otlp|archive)/(\d{4})/(\d{2})/(\d{2})(?:/[0-9a-f]{64}\.json|\.jsonl)\.gz")
_DURATION = re.compile(r"(\d+)([smhd])")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
# What a record or an object of an unexpected shape raises while it is read.
_BAD_SHAPE = (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError)


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# --- OTLP -> row. tests/fixtures/ holds inputs with the rows Loki made of them. ---


def plain(value: dict | None) -> object:
    """An OTLP AnyValue as a Python value."""

    if not value:
        return None
    ((kind, inner),) = value.items()
    match kind:
        case "stringValue" | "bytesValue":
            return str(inner)
        case "boolValue":
            return bool(inner)
        case "intValue":  # Claude Code sends a number, Codex a string
            return int(inner)
        case "doubleValue":
            return float(inner)
        case "arrayValue":
            return [plain(item) for item in inner.get("values") or []]
        case "kvlistValue":
            return {item["key"]: plain(item.get("value")) for item in inner.get("values") or []}
    raise ValueError(f"unknown value type {kind}")


def float_text(value: float) -> str:
    """Like Go's JSON encoder: an exponent only below 1e-6 and from 1e21 up."""

    if value == 0 or 1e-6 <= abs(value) < 1e21:
        return format(Decimal(repr(value)), "f").removesuffix(".0")
    mantissa, has_exponent, exponent = repr(value).partition("e")
    if not has_exponent:  # nan, inf
        return mantissa
    return f"{mantissa.removesuffix('.0')}e{int(exponent):+d}"


def json_text(value: object) -> str:
    """Like Go's JSON encoder: no spaces, sorted keys, ``<>&`` escaped."""

    match value:
        case float():
            return float_text(value)
        case list():
            return "[" + ",".join(map(json_text, value)) + "]"
        case dict():
            items = (f"{json_text(key)}:{json_text(value[key])}" for key in sorted(value))
            return "{" + ",".join(items) + "}"
    text = json.dumps(value, ensure_ascii=False)
    return re.sub("[<>&\u2028\u2029]", lambda found: f"\\u{ord(found[0]):04x}", text)


def text_of(value: object) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json_text(value)


def label_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "_", name)
    return f"key_{name}" if name[:1].isdigit() else name


def flatten(name: str, value: object) -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from flatten(f"{name}_{key}", inner)
    else:
        yield label_name(name), text_of(value)


def detected_level(severity_text: str, severity_number: int, line: str) -> str:
    if severity_text:
        return severity_text
    if 1 <= severity_number <= 24:
        return ("trace", "debug", "info", "warn", "error", "fatal")[(severity_number - 1) // 4]
    # Loki falls back to the text, e.g. claude_code.api_error.
    return "error" if "error" in line.lower() else "unknown"


def make_row(ts_ns: int, labels: dict[str, str], line: str) -> dict:
    when = EPOCH + timedelta(microseconds=ts_ns // 1000)
    return {
        "ts_ns": str(ts_ns),
        "ts": f"{when:%Y-%m-%dT%H:%M:%S.%f}Z",
        "labels": dict(sorted(labels.items())),
        "line": line,
    }


def to_row(resource: dict, scope: dict, record: dict) -> dict:
    event_ns = int(record.get("timeUnixNano") or 0)
    observed_ns = int(record.get("observedTimeUnixNano") or 0)
    if not (event_ns or observed_ns):
        raise ValueError("no time")
    labels: dict[str, str] = {}
    for source in (resource, record, scope):  # the scope wins when a name repeats
        for attribute in source.get("attributes") or []:
            labels.update(flatten(attribute["key"], plain(attribute.get("value"))))

    line = text_of(plain(record.get("body")))
    severity_text = record.get("severityText") or ""
    severity_number = int(record.get("severityNumber") or 0)
    extra = {
        "scope_name": scope.get("name"),
        "scope_version": scope.get("version"),
        # When the event has no time of its own, the observed one is already the row's time.
        "observed_timestamp": observed_ns if event_ns else 0,
        "severity_number": severity_number,
        "severity_text": severity_text,
        "detected_level": detected_level(severity_text, severity_number, line),
    }
    labels.update({name: str(value) for name, value in extra.items() if value})
    return make_row(event_ns or observed_ns, labels, line)


def otlp_rows(raw: bytes) -> Iterator[dict | None]:
    """One row per log record, None for a record that cannot be read."""

    for resource_logs in json.loads(raw).get("resourceLogs") or []:
        resource = resource_logs.get("resource") or {}
        for scope_logs in resource_logs.get("scopeLogs") or []:
            scope = scope_logs.get("scope") or {}
            for record in scope_logs.get("logRecords") or []:
                try:
                    yield to_row(resource, scope, record)
                except _BAD_SHAPE:
                    yield None


def archive_rows(raw: bytes) -> Iterator[dict | None]:
    for line in raw.splitlines():
        try:
            row = json.loads(line)
            yield make_row(int(row["ts_ns"]), row["labels"], row["line"])
        except _BAD_SHAPE:
            yield None


# --- S3 and the local cache ---


@dataclass(frozen=True)
class Stored:
    key: str
    kind: str  # otlp / archive
    day: date
    size: int
    etag: str


def bucket_name() -> str:
    command = ["terraform", f"-chdir={manage.TF_DIR}", "output", "-raw", "logs_bucket"]
    try:
        found = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        if found.returncode == 0 and found.stdout:
            return found.stdout
    except OSError:  # no terraform here
        pass
    return manage.env_value(manage.read_local(manage.ENV_FILE), "LOGS_BUCKET")


def list_kind(
    s3, bucket: str, kind: str, first: date | None = None, last: date | None = None
) -> list[Stored]:
    """The objects dated first..last (inclusive; None leaves that end open), in key order."""

    # Keys sort by date, so listing can start right before the first day and stop after the last.
    start = {"StartAfter": f"{kind}/{first:%Y/%m/%d}"} if first else {}
    found = []
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{kind}/", **start)
    for page in pages:
        for item in page.get("Contents", []):
            match = _KEY.fullmatch(item["Key"])
            if not match or match[1] != kind:
                log(f"warning: {item['Key']} is not a log object; skipped")
                continue
            day = date(int(match[2]), int(match[3]), int(match[4]))
            if last and day > last:
                return found
            found.append(Stored(item["Key"], kind, day, item["Size"], item["ETag"]))
    return found


def list_objects(s3, bucket: str, first: date | None, last: date | None) -> list[Stored]:
    """Every object that can hold an event of first..last (UTC)."""

    return [
        *list_kind(s3, bucket, "archive", first, last),
        *list_kind(s3, bucket, "otlp", first and first - ONE_DAY, last and last + ONE_DAY),
    ]


def format_size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}GB"


def etag_path(item: Stored) -> Path:
    return CACHE_DIR / f"{item.key}.etag"


def is_cached(item: Stored) -> bool:
    if not (CACHE_DIR / item.key).is_file():
        return False
    if item.kind == "otlp":  # never rewritten: the key is the hash of the body
        return True
    return etag_path(item).is_file() and etag_path(item).read_text() == item.etag


def download(s3, bucket: str, item: Stored) -> None:
    response = s3.get_object(Bucket=bucket, Key=item.key)
    path = CACHE_DIR / item.key
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.write_bytes(response["Body"].read())
    partial.replace(path)
    if item.kind == "archive":
        etag_path(item).write_text(response["ETag"])


def sync(s3, bucket: str, objects: list[Stored]) -> None:
    missing = [item for item in objects if not is_cached(item)]
    log(
        f"{len(objects)} objects ({format_size(sum(item.size for item in objects))}): "
        f"downloading {len(missing)} ({format_size(sum(item.size for item in missing))})"
    )
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(download, s3, bucket, item) for item in missing]
        try:
            for future in futures:
                future.result()
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise


class Reader:
    """The rows of cached objects, one event day at a time, so a long range stays in memory."""

    def __init__(self, objects: list[Stored]) -> None:
        self.unreadable = 0
        self._objects: dict[tuple[str, date], list[Stored]] = defaultdict(list)
        days = set()
        for item in objects:
            self._objects[item.kind, item.day].append(item)
            near = (-1, 0, 1) if item.kind == "otlp" else (0,)
            days.update(item.day + timedelta(days=offset) for offset in near)
        self.days = sorted(days)
        # Each received day serves three event days in a row.
        self._received = functools.lru_cache(maxsize=3)(self._load_received)

    def _load(self, item: Stored) -> Iterator[dict]:
        bad = 0
        try:
            raw = gzip.decompress((CACHE_DIR / item.key).read_bytes())
            for row in otlp_rows(raw) if item.kind == "otlp" else archive_rows(raw):
                if row is None:
                    bad += 1
                else:
                    yield row
        except (OSError, EOFError, *_BAD_SHAPE):
            bad += 1
        if bad:
            self.unreadable += bad
            log(f"warning: {item.key}: skipped {bad} unreadable part(s)")

    def _load_received(self, day: date) -> list[dict]:
        rows = [row for item in self._objects.get(("otlp", day), []) for row in self._load(item)]
        near = {f"{day + timedelta(days=offset)}" for offset in (-1, 0, 1)}
        far = {row["ts"][:10] for row in rows} - near
        if far:
            log(f"warning: {day} also received events of {', '.join(sorted(far))}; not shown")
        return rows

    def day(self, day: date) -> list[dict]:
        """The rows of one UTC day in time order, without exact duplicates."""

        rows = [row for item in self._objects.get(("archive", day), []) for row in self._load(item)]
        for offset in (-1, 0, 1):
            rows += self._received(day + timedelta(days=offset))
        unique = {
            (row["ts_ns"], row["line"], frozenset(row["labels"].items())): row
            for row in rows
            if row["ts"].startswith(f"{day}")
        }
        return sorted(unique.values(), key=lambda row: int(row["ts_ns"]))


# --- Time range and filters ---


@dataclass(frozen=True)
class Window:
    """From ``since`` up to, not including, ``until``. None leaves that end open."""

    since: datetime | None = None
    until: datetime | None = None

    def utc_days(self) -> tuple[date | None, date | None]:
        last = self.until and self.until - timedelta(microseconds=1)
        return (
            self.since and self.since.astimezone(UTC).date(),
            last and last.astimezone(UTC).date(),
        )

    def covers(self, row: dict) -> bool:
        when = EPOCH + timedelta(microseconds=int(row["ts_ns"]) // 1000)
        return not (self.since and when < self.since) and not (self.until and when >= self.until)


def parse_day(text: str) -> date:
    try:
        return date.fromisoformat(text.replace("/", "-"))
    except ValueError:
        sys.exit(f"error: a date looks like 2026-12-19 (got {text!r})")


def parse_when(text: str, tz: tzinfo) -> datetime:
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        sys.exit(f"error: a time looks like 2026-12-19T09:00 (got {text!r})")
    return when if when.tzinfo else when.replace(tzinfo=tz)


def parse_duration(text: str) -> timedelta:
    match = _DURATION.fullmatch(text)
    if not match:
        sys.exit(f"error: --since looks like 30s, 15m, 2h or 1d (got {text!r})")
    return timedelta(**{_UNITS[match[2]]: int(match[1])})


def requested_window(args: argparse.Namespace, tz: tzinfo) -> Window:
    """--date / --from / --to are whole days in tz; --since / --until narrow them."""

    since, until = getattr(args, "since", ""), getattr(args, "until", "")
    if (args.date and (args.first or args.last or args.all)) or (
        args.all and (args.first or args.last)
    ):
        sys.exit("error: use only one of --date, --from/--to and --all")
    if not (args.date or args.first or args.last or args.all or since or until):
        sys.exit("error: give a range, e.g. --date 2026-12-19 or --all (see --help)")
    starts, ends = [], []
    if first := args.date or args.first:
        starts.append(datetime.combine(parse_day(first), time(), tz))
    if last := args.date or args.last:
        ends.append(datetime.combine(parse_day(last) + ONE_DAY, time(), tz))
    if since:
        starts.append(parse_when(since, tz))
    if until:
        ends.append(parse_when(until, tz))
    window = Window(max(starts, default=None), min(ends, default=None))
    if window.since and window.until and window.until <= window.since:
        sys.exit("error: the range is empty")
    return window


def shown_line(row: dict) -> str:
    """The body, or the event name: Codex leaves most bodies empty."""

    return row["line"] or row["labels"].get("event_name", "")


@dataclass(frozen=True)
class Filter:
    service: str = ""
    labels: tuple[tuple[str, str], ...] = ()
    pattern: re.Pattern | None = None

    def matches(self, row: dict) -> bool:
        labels = row["labels"]
        return (
            (not self.service or labels.get("service_name") == self.service)
            and all(labels.get(name) == value for name, value in self.labels)
            and (not self.pattern or bool(self.pattern.search(shown_line(row))))
        )


def parse_filter(args: argparse.Namespace) -> Filter:
    labels = []
    for text in args.label:
        name, equals, value = text.partition("=")
        if not (name and equals):
            sys.exit(f"error: --label looks like key=value (got {text!r})")
        labels.append((name, value))
    try:
        pattern = re.compile(args.grep, re.IGNORECASE if args.ignore_case else 0)
    except re.error as error:
        sys.exit(f"error: --grep is not a valid regex: {error}")
    return Filter(args.service, tuple(labels), pattern if args.grep else None)


# --- Commands ---


def connect():
    config = Config(max_pool_connections=WORKERS, retries={"mode": "standard"})
    return boto3.client("s3", region_name=manage.REGION, config=config), bucket_name()


def open_reader(window: Window) -> tuple[Reader, list[date]]:
    """Fill the cache for the window; a reader and the UTC days to read with it."""

    s3, bucket = connect()
    first, last = window.utc_days()
    objects = list_objects(s3, bucket, first, last)
    sync(s3, bucket, objects)
    reader = Reader(objects)
    days = [day for day in reader.days if not (first and day < first) and not (last and day > last)]
    return reader, days


def matching_rows(
    reader: Reader, days: list[date], window: Window, wanted: Filter
) -> Iterator[dict]:
    for day in days:
        yield from (row for row in reader.day(day) if window.covers(row) and wanted.matches(row))


def json_line(row: dict) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def format_row(row: dict, tz: tzinfo | None, width: int = 0) -> str:
    """One line of text. tz None is the local time zone."""

    when = datetime.fromtimestamp(int(row["ts_ns"]) // 1_000_000_000, tz)
    labels = row["labels"]
    line = shown_line(row).replace("\r", " ").replace("\n", " ")
    if width and len(line) > width:
        line = line[: width - 1] + "…"
    service, level = labels.get("service_name", "?"), labels.get("detected_level", "-")
    return f"{when:%Y-%m-%d %H:%M:%S} [{service}] [{level}] {line}"


def report(reader: Reader, count: int, note: str = "") -> None:
    log(f"({count} entries{note})")
    if reader.unreadable:
        log(f"warning: {reader.unreadable} unreadable part(s) were skipped")


def cmd_logs(args: argparse.Namespace) -> None:
    window = Window(since=datetime.now(UTC) - parse_duration(args.since))
    reader, days = open_reader(window)
    rows = matching_rows(reader, days, window, Filter(args.service))
    newest = deque(rows, maxlen=args.limit)
    for row in newest:
        print(format_row(row, None))
    report(reader, len(newest), f", last {args.since}, at most {args.limit}")


def cmd_search(args: argparse.Namespace) -> None:
    tz = JST if args.jst else UTC
    window, wanted = requested_window(args, tz), parse_filter(args)
    reader, days = open_reader(window)
    count, note = 0, ""
    for row in matching_rows(reader, days, window, wanted):
        if args.limit and count == args.limit:
            note = ", stopped at --limit"
            break
        print(json_line(row) if args.json else format_row(row, tz, args.width))
        count += 1
    report(reader, count, note)


def cmd_pull(args: argparse.Namespace) -> None:
    if args.day:
        if args.date:
            sys.exit("error: give the date once")
        args.date = args.day
    reader, days = open_reader(requested_window(args, UTC))
    directory = CACHE_DIR / "jsonl"
    directory.mkdir(parents=True, exist_ok=True)
    count = 0
    for day in days:
        rows = reader.day(day)
        if not rows:
            continue
        path = directory / f"{day}.jsonl"
        with path.open("w", encoding="utf-8", newline="\n") as file:
            file.writelines(json_line(row) + "\n" for row in rows)
        print(path)
        count += len(rows)
    report(reader, count)


def cmd_list(args: argparse.Namespace) -> None:
    first = parse_day(args.first) if args.first else None
    last = parse_day(args.last) if args.last else None
    s3, bucket = connect()
    days: dict[date, dict[str, list[int]]] = defaultdict(lambda: {"archive": [], "otlp": []})
    for kind in ("archive", "otlp"):
        for item in list_kind(s3, bucket, kind, first, last):
            days[item.day][kind].append(item.size)
    print(f"{'date (UTC)':<10}  {'archive':>9}  {'otlp':>9}  {'requests':>8}")
    for day, sizes in sorted(days.items()):
        archive, otlp = (
            format_size(sum(sizes[kind])) if sizes[kind] else "-" for kind in ("archive", "otlp")
        )
        print(f"{day}  {archive:>9}  {otlp:>9}  {len(sizes['otlp']):>8}")
    total = sum(sum(sizes["archive"]) + sum(sizes["otlp"]) for sizes in days.values())
    log(f"({len(days)} dates, {format_size(total)})")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="logs.py", description="Read the AI logs kept in S3.")
    commands = parser.add_subparsers(dest="command", required=True)

    ends = argparse.ArgumentParser(add_help=False)
    ends.add_argument("--from", dest="first", default="", metavar="DATE", help="first date")
    ends.add_argument("--to", dest="last", default="", metavar="DATE", help="last date")
    days = argparse.ArgumentParser(add_help=False, parents=[ends])
    days.add_argument("--date", default="", help="one date, YYYY-MM-DD")
    days.add_argument("--all", action="store_true", help="everything stored")

    logs = commands.add_parser("logs", help="the newest entries, in local time")
    logs.add_argument("--since", default="1h", help="how far back: 30s, 15m, 2h, 1d")
    logs.add_argument("--limit", type=int, default=200)
    logs.add_argument("--service", default="", help="exact service_name")
    logs.set_defaults(run=cmd_logs)

    search = commands.add_parser("search", parents=[days], help="filter by time, label and regex")
    search.add_argument("--jst", action="store_true", help="read and show times in JST, not UTC")
    search.add_argument("--since", default="", metavar="TIME", help="ISO time")
    search.add_argument("--until", default="", metavar="TIME", help="ISO time, not included")
    search.add_argument("--service", default="", help="exact service_name")
    search.add_argument(
        "--label", action="append", default=[], metavar="K=V", help="exact label; repeatable"
    )
    search.add_argument(
        "--grep", default="", metavar="REGEX", help="regex on the body, or the event name if empty"
    )
    search.add_argument("-i", "--ignore-case", action="store_true", help="for --grep")
    search.add_argument("--limit", type=int, default=0, help="stop after N entries (0: no limit)")
    search.add_argument("--json", action="store_true", help="print rows as JSONL")
    search.add_argument("--width", type=int, default=200, help="cut the body (0: no limit)")
    search.set_defaults(run=cmd_search)

    pull = commands.add_parser(
        "pull", parents=[days], help="write temp/logs/jsonl/<UTC date>.jsonl"
    )
    pull.add_argument("day", nargs="?", default="", help="same as --date")
    pull.set_defaults(run=cmd_pull)

    listing = commands.add_parser("list", parents=[ends], help="stored sizes per UTC date")
    listing.set_defaults(run=cmd_list)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    try:
        args.run(args)
        sys.stdout.flush()
    except BrokenPipeError:
        # e.g. `| head`: keep the final flush at exit from failing too
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except ClientError as error:
        # The code only: messages can hold the bucket name.
        sys.exit(f"error: S3 refused the request: {error.response['Error']['Code']}")
    except BotoCoreError as error:
        sys.exit(f"error: AWS is not reachable or not signed in: {type(error).__name__}")


if __name__ == "__main__":
    main()

"""Tests for scripts/logs.py. S3 is a dictionary; nothing reaches AWS."""

import gzip
import hashlib
import io
import json
from datetime import UTC, date, datetime
from pathlib import Path

import logs
import pytest

FIXTURES = Path(__file__).parent / "fixtures"


class FakeS3:
    """Keys to bodies. Lists two keys per page and records what is listed and downloaded."""

    def __init__(self):
        self.objects = {}
        self.listed = []
        self.downloaded = []

    def add_otlp(self, day, *records, service="svc"):
        attributes = [{"key": "service.name", "value": {"stringValue": service}}]
        scope_logs = [{"scope": {"name": "s"}, "logRecords": list(records)}]
        body = {"resourceLogs": [{"resource": {"attributes": attributes}, "scopeLogs": scope_logs}]}
        return self.add_raw(day, json.dumps(body).encode())

    def add_raw(self, day, raw):
        key = f"otlp/{day}/{hashlib.sha256(raw).hexdigest()}.json.gz"
        self.objects[key] = gzip.compress(raw)
        return key

    def add_archive(self, day, *rows):
        key = f"archive/{day}.jsonl.gz"
        self.objects[key] = gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode())
        return key

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix, StartAfter=""):
        keys = sorted(k for k in self.objects if k.startswith(Prefix) and k > StartAfter)
        for start in range(0, len(keys), 2):
            page = keys[start : start + 2]
            self.listed += page
            yield {
                "Contents": [
                    {"Key": k, "Size": len(self.objects[k]), "ETag": self.etag(k)} for k in page
                ]
            }
        if not keys:
            yield {}

    def etag(self, key):
        return f'"{hashlib.md5(self.objects[key]).hexdigest()}"'

    def get_object(self, Bucket, Key):
        self.downloaded.append(Key)
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": self.etag(Key)}


def ns(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()) * 10**9


def record(when, body="event", **labels):
    attributes = [{"key": k, "value": {"stringValue": v}} for k, v in labels.items()]
    return {
        "timeUnixNano": str(ns(when)),
        "body": {"stringValue": body},
        "attributes": attributes,
    }


def archived(when, body="old", **labels):
    return {
        "ts_ns": str(ns(when)),
        "ts": when,
        "labels": {"service_name": "svc", **labels},
        "line": body,
    }


@pytest.fixture
def s3(tmp_path, monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(logs, "connect", lambda: (fake, "bucket"))
    monkeypatch.setattr(logs, "CACHE_DIR", tmp_path)
    return fake


@pytest.fixture
def run(s3, monkeypatch, capsys):
    def call(*args):
        monkeypatch.setattr("sys.argv", ["logs.py", *args])
        monkeypatch.setattr("sys.stdout.reconfigure", lambda **_: None, raising=False)
        logs.main()
        return capsys.readouterr()

    return call


def lines(result):
    return [json.loads(line)["line"] for line in result.out.splitlines()]


# --- Conversion ---


@pytest.mark.parametrize("name", ["claude-code", "codex", "edge-cases"])
def test_rows_are_the_ones_loki_made(name):
    rows = list(logs.otlp_rows((FIXTURES / f"{name}.otlp.json").read_bytes()))
    text = (FIXTURES / f"{name}.loki.jsonl").read_text(encoding="utf-8")

    def ordered(items):
        return sorted(items, key=lambda row: json.dumps(row, sort_keys=True))

    assert ordered(rows) == ordered(map(json.loads, text.splitlines()))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.0, "0"),
        (-2.5, "-2.5"),
        (1e-6, "0.000001"),
        (1.5e-7, "1.5e-7"),
        (1e20, "1" + "0" * 20),
        (1e21, "1e+21"),
        (float("nan"), "nan"),
    ],
)
def test_floats(value, text):
    assert logs.float_text(value) == text


@pytest.mark.parametrize(
    ("severity", "line", "level"),
    [
        (("INFO", 17), "error", "INFO"),
        (("", 9), "error", "info"),
        (("", 0), "claude_code.api_error", "error"),
        (("", 0), "claude_code.api_request", "unknown"),
    ],
)
def test_detected_level(severity, line, level):
    assert logs.detected_level(*severity, line) == level


# --- Days, duplicates and bad data ---


def test_neighbouring_received_days_are_read(s3, run):
    s3.add_otlp("2026/12/10", record("2026-12-11T00:00:01", "fast clock"))
    s3.add_otlp("2026/12/12", record("2026-12-11T23:59:59", "late"))
    s3.add_otlp("2026/12/12", record("2026-12-12T00:00:00", "next day"))
    s3.add_archive("2026/12/11", archived("2026-12-11T12:00:00"))
    s3.add_archive("2026/12/12", archived("2026-12-12T12:00:00"))
    assert lines(run("search", "--date", "2026-12-11", "--json")) == ["fast clock", "old", "late"]
    assert len(lines(run("search", "--all", "--json"))) == 5


def test_jst_day(s3, run):
    s3.add_otlp(
        "2026/12/10",
        record("2026-12-10T14:59:59", "before"),
        record("2026-12-10T15:00:00", "first"),
    )
    s3.add_otlp(
        "2026/12/11",
        record("2026-12-11T14:59:59", "last"),
        record("2026-12-11T15:00:00", "after"),
    )
    result = run("search", "--jst", "--date", "2026-12-11")
    assert result.out.splitlines() == [
        "2026-12-11 00:00:00 [svc] [unknown] first",
        "2026-12-11 23:59:59 [svc] [unknown] last",
    ]


def test_since_and_until(s3, run):
    s3.add_otlp("2026/12/11", *(record(f"2026-12-11T0{h}:00:00", str(h)) for h in range(1, 5)))
    window = ("--since", "2026-12-11T02:00", "--until", "2026-12-11T13:00+09:00")
    assert lines(run("search", *window, "--json")) == ["2", "3"]
    assert lines(run("search", "--date", "2026-12-11", *window[:2], "--json")) == ["2", "3", "4"]


def test_only_exact_duplicates_are_dropped(s3, run):
    when = "2026-12-11T01:00:00"
    s3.add_otlp("2026/12/11", record(when, id="1"), record(when, id="2"))
    s3.add_otlp("2026/12/12", record(when, id="1"))
    result = run("search", "--date", "2026-12-11", "--json")
    assert sorted(json.loads(x)["labels"]["id"] for x in result.out.splitlines()) == ["1", "2"]


def test_bad_data_is_counted_not_fatal(s3, run):
    good = record("2026-12-11T01:00:00", "good")
    s3.add_otlp("2026/12/11", {"body": {"stringValue": "no time"}}, "not a record", good)
    s3.add_raw("2026/12/11", b"[]")
    s3.objects[f"otlp/2026/12/11/{'0' * 64}.json.gz"] = b"not gzip"
    s3.objects["otlp/2026/12/11/other.txt"] = b""
    result = run("search", "--date", "2026-12-11", "--json")
    assert lines(result) == ["good"]
    assert "warning: 4 unreadable part(s)" in result.err
    assert "other.txt is not a log object" in result.err


def test_events_far_from_their_arrival_are_reported(s3, run):
    s3.add_otlp("2026/12/14", record("2026-12-11T01:00:00"))
    result = run("search", "--all")
    assert not result.out
    assert "2026-12-14 also received events of 2026-12-11" in result.err


# --- Cache and listing ---


def test_cache(s3, run):
    otlp = s3.add_otlp("2026/12/11", record("2026-12-11T01:00:00"))
    archive = s3.add_archive("2026/12/11", archived("2026-12-11T02:00:00", "v1"))
    run("search", "--all")
    assert sorted(s3.downloaded) == [archive, otlp]
    run("search", "--all")
    assert len(s3.downloaded) == 2
    s3.add_archive("2026/12/11", archived("2026-12-11T02:00:00", "v2"))
    assert lines(run("search", "--all", "--json")) == ["event", "v2"]
    assert s3.downloaded[2:] == [archive]


def test_listing_skips_days_out_of_range(s3):
    for day in range(1, 20):
        s3.add_otlp(f"2026/12/{day:02}", record(f"2026-12-{day:02}T01:00:00"))
    found = logs.list_objects(s3, "bucket", date(2026, 12, 10), date(2026, 12, 10))
    assert [item.day.day for item in found] == [9, 10, 11]
    assert len(s3.listed) == 4


# --- Commands ---


def test_filters(s3, run):
    s3.add_otlp(
        "2026/12/11",
        record("2026-12-11T01:00:00", "api_request", model="a"),
        record("2026-12-11T02:00:00", "api_request", model="b"),
        record("2026-12-11T03:00:00", "", model="b", **{"event.name": "codex.tool"}),
    )
    s3.add_otlp("2026/12/11", record("2026-12-11T04:00:00", "other"), service="svc2")

    def hours(*args):
        result = run("search", "--all", "--json", *args)
        return [json.loads(line)["ts"][12] for line in result.out.splitlines()]

    assert hours("--service", "svc2") == ["4"]
    assert hours("--label", "model=b", "--label", "service_name=svc") == ["2", "3"]
    assert hours("--grep", "API_|codex", "-i") == ["1", "2", "3"]
    assert hours("--limit", "2") == ["1", "2"]
    assert "codex.tool" in run("search", "--all", "--service", "svc").out


def test_logs_shows_the_newest(s3, run, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 11, 3, 30, tzinfo=tz)

    monkeypatch.setattr(logs, "datetime", Clock)
    s3.add_otlp("2026/12/11", *(record(f"2026-12-11T0{h}:00:00", f"e{h}") for h in range(4)))
    result = run("logs", "--since", "3h", "--limit", "2")
    assert [line.split()[-1] for line in result.out.splitlines()] == ["e2", "e3"]


def test_pull_writes_one_file_per_day(s3, run, tmp_path):
    s3.add_otlp("2026/12/11", record("2026-12-10T23:00:00", "a"), record("2026-12-11T01:00:00"))
    s3.add_archive("2026/12/10", archived("2026-12-10T01:00:00"))
    result = run("pull", "--all")
    files = [tmp_path / "jsonl" / f"2026-12-{day}.jsonl" for day in (10, 11)]
    assert result.out.splitlines() == [str(file) for file in files]
    assert [json.loads(x)["line"] for x in files[0].read_text().splitlines()] == ["old", "a"]
    assert run("pull", "2026-12-11").out.splitlines() == [str(files[1])]


def test_list(s3, run):
    s3.add_otlp("2026/12/11", record("2026-12-11T01:00:00"))
    s3.add_otlp("2026/12/11", record("2026-12-11T02:00:00"))
    s3.add_archive("2026/12/10", archived("2026-12-10T01:00:00"))
    table = [line.split() for line in run("list").out.splitlines()[1:]]
    assert [(row[0], row[3]) for row in table] == [("2026-12-10", "0"), ("2026-12-11", "2")]
    assert len(run("list", "--from", "2026-12-11").out.splitlines()) == 2


@pytest.mark.parametrize(
    "args",
    [
        ("search",),
        ("search", "--date", "2026-12-11", "--all"),
        ("search", "--from", "2026-12-12", "--to", "2026-12-11"),
        ("search", "--date", "yesterday"),
        ("search", "--all", "--label", "model"),
        ("search", "--all", "--grep", "("),
        ("logs", "--since", "soon"),
    ],
)
def test_wrong_arguments(run, args):
    with pytest.raises(SystemExit, match="error: "):
        run(*args)


def test_bucket_name_falls_back_to_env(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("LOGS_BUCKET=from-env\n")
    monkeypatch.setattr(logs.manage, "ENV_FILE", env)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert logs.bucket_name() == "from-env"

import base64
import json
import logging
import uuid

import handler
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

NOW = 1_766_100_000
INSTALL_ID = "11111111-2222-4333-8444-555555555555"


class FakeDynamoDB:
    """In-memory table with the two conditional writes the handler uses."""

    def __init__(self):
        self.items = {}
        self.units = {}
        self.updates = 0
        self.fail_puts = False

    def _refuse(self, operation, code="ConditionalCheckFailedException"):
        raise ClientError({"Error": {"Code": code, "Message": "secret-detail"}}, operation)

    def update_item(self, *, Key, ExpressionAttributeValues, **_):
        self.updates += 1
        day = Key["pk"]["S"]
        if self.units.get(day, 0) > int(ExpressionAttributeValues[":room"]["N"]):
            self._refuse("UpdateItem")
        self.units[day] = self.units.get(day, 0) + int(ExpressionAttributeValues[":units"]["N"])

    def put_item(self, *, Item, **_):
        if self.fail_puts:
            self._refuse("PutItem", "InternalServerError")
        key = (Item["pk"]["S"], Item["sk"]["S"])
        if key in self.items:
            self._refuse("PutItem")
        self.items[key] = Item


@pytest.fixture(autouse=True)
def table(monkeypatch):
    fake = FakeDynamoDB()
    monkeypatch.setattr(handler, "dynamodb", fake)
    monkeypatch.setattr(handler, "_exhausted_day", None)
    monkeypatch.setattr(handler.time, "time", lambda: NOW)
    return fake


def event_record(**changes):
    record = {
        "schema": 1,
        "id": str(uuid.uuid4()),
        "type": "event",
        "at": NOW - 60,
        "user": None,
        "install_id": INSTALL_ID,
        "cli_version": "0.19.0",
        "os": "Darwin",
        "python": "3.14",
        "source": "local",
        "kind": "skill",
        "operation": "install",
        "target": "skills/plugins/x/skills/y/SKILL.md",
        "version": "1.0.0",
        "scope": "project",
        "mode": "copy",
        "agent": None,
        "project": "0123456789abcdef",
    }
    return record | changes


def fb_record(**changes):
    record = event_record(type="fb", kind="tool", target="web-lookup")
    for name in ("operation", "scope", "mode", "agent", "project"):
        del record[name]
    return (
        record
        | {"folder": "web-lookup", "installed_version": None, "title": "題名", "body": "本文"}
        | changes
    )


def request(body, *, key="test-ingest-key", path="/v1/ingest", method="POST", encoded=False):
    if not isinstance(body, str):
        body = json.dumps(body, ensure_ascii=False)
    if encoded:
        body = base64.b64encode(body.encode()).decode()
    return {
        "rawPath": path,
        "requestContext": {"http": {"method": method}},
        "headers": {} if key is None else {"x-ingest-key": key},
        "body": body,
        "isBase64Encoded": encoded,
    }


def call(body, **options):
    response = handler.lambda_handler(request(body, **options), None)
    return response["statusCode"], json.loads(response["body"])


def send(*records, **options):
    return call({"records": list(records)}, **options)


def test_stores_event_with_key_and_ttl(table):
    record = event_record()
    assert send(record) == (202, {"accepted": 1, "duplicate": 0, "rejected": []})
    ((pk, sk), item), *_ = table.items.items()
    assert pk == "event#skills/plugins/x/skills/y/SKILL.md"
    assert sk == f"2025-12-18T23:19:00Z#{record['id']}"
    assert item["expires_at"] == {"N": str(NOW + 400 * 86_400)}
    assert "user" not in item and "agent" not in item


def test_stores_fb_without_ttl(table):
    assert send(fb_record(body_truncated=True))[0] == 202
    ((pk, _), item), *_ = table.items.items()
    assert pk == "fb#web-lookup"
    assert "expires_at" not in item
    assert item["body"] == {"S": "本文"}
    assert item["body_truncated"] == {"BOOL": True}


@pytest.mark.parametrize("make", [event_record, fb_record])
def test_accepts_templates(table, make):
    record = make(kind="template", target="plans", version=None)
    assert send(record) == (202, {"accepted": 1, "duplicate": 0, "rejected": []})
    ((pk, _), item), *_ = table.items.items()
    assert pk == f"{record['type']}#plans"
    assert item["kind"] == {"S": "template"}


def test_resending_is_idempotent(table):
    record = event_record()
    send(record)
    assert send(record, event_record())[1] == {"accepted": 1, "duplicate": 1, "rejected": []}
    assert len(table.items) == 2


def test_base64_body(table):
    assert send(event_record(), encoded=True)[0] == 202


def test_unknown_fields_are_dropped(table):
    assert send(event_record(root="/Users/someone", pk="x"))[1]["accepted"] == 1
    item = next(iter(table.items.values()))
    assert "root" not in item and item["pk"]["S"].startswith("event#")


@pytest.mark.parametrize(
    ("options", "status"),
    [
        ({"key": None}, 403),
        ({"key": "wrong"}, 403),
        ({"key": "鍵"}, 403),
        ({"path": "/"}, 404),
        ({"method": "GET"}, 405),
    ],
)
def test_refused_requests(table, options, status):
    assert send(event_record(), **options)[0] == status
    assert table.updates == 0


@pytest.mark.parametrize(
    "body",
    ["", "{", "[]", "{}", '{"records": []}', '{"records": {}}', "[" * 60_000, '"\\ud800"'],
)
def test_malformed_body(table, body):
    assert call(body)[0] == 400
    assert table.updates == 0


def test_bad_base64(table):
    broken = request("x")
    broken |= {"body": "a", "isBase64Encoded": True}
    assert handler.lambda_handler(broken, None)["statusCode"] == 400


def test_request_limits(table):
    assert send(*[event_record()] * 51)[0] == 400
    assert call("あ" * 22_000)[0] == 413  # counted in bytes, not characters
    assert table.updates == 0


@pytest.mark.parametrize(
    ("record", "field"),
    [
        ("text", "record"),
        (event_record(schema=2), "schema"),
        (event_record(schema=True), "schema"),
        (event_record(id="x"), "id"),
        (event_record(install_id=None), "install_id"),
        (event_record(type="other"), "type"),
        (event_record(type=[]), "type"),
        (event_record(kind="tool"), "kind"),
        (event_record(kind={}), "kind"),
        (event_record(kind="other"), "kind"),
        (fb_record(kind="other"), "kind"),
        (event_record(at="now"), "at"),
        (event_record(at=True), "at"),
        (event_record(at=float("nan")), "at"),
        (event_record(at=0), "at"),
        (event_record(at=NOW + 2 * 86_400), "at"),
        (event_record(target=""), "target"),
        (event_record(target="x" * 513), "target"),
        (event_record(target="\ud800"), "target"),
        (event_record(user=1), "user"),
        (event_record(cli_version=None), "cli_version"),
        (fb_record(body="x" * 33_000), "body"),
        (fb_record(body_truncated="yes"), "body_truncated"),
    ],
)
def test_invalid_record_is_rejected_without_writing(table, record, field):
    status, payload = call(json.dumps({"records": [record]}))
    assert status == 202
    assert payload["accepted"] == 0
    assert payload["rejected"][0]["error"].startswith(f"{field}:")
    assert table.updates == 0 and not table.items


def test_valid_records_survive_an_invalid_one(table):
    bad = event_record(schema=2)
    payload = send(event_record(), bad, "text")[1]
    assert payload["accepted"] == 1
    assert [(r["index"], r["id"]) for r in payload["rejected"]] == [(1, bad["id"]), (2, None)]


def test_daily_limit_stops_writes_and_counter_updates(table):
    assert send(*[event_record() for _ in range(10)])[0] == 202
    assert send(event_record())[0] == 429
    assert table.updates == 2
    assert send(event_record())[0] == 429
    assert table.updates == 2  # remembered: no further billed write
    assert len(table.items) == 10


def test_limit_resets_the_next_day(table, monkeypatch):
    send(*[event_record() for _ in range(10)])
    assert send(event_record())[0] == 429
    monkeypatch.setattr(handler.time, "time", lambda: NOW + 86_400)
    assert send(event_record())[0] == 202


def test_batch_larger_than_the_limit(table):
    assert send(*[event_record() for _ in range(11)])[0] == 429
    assert not table.items


def test_units_follow_item_size(table):
    send(fb_record(body="x" * 5_000))
    assert list(table.units.values()) == [6]


def test_storage_error_is_500_and_logs_no_contents(table, caplog):
    caplog.set_level(logging.INFO)
    table.fail_puts = True
    assert send(fb_record(body="private words")) == (500, {"error": "storage error"})
    assert "ClientError" in caplog.text
    assert "private words" not in caplog.text and "secret-detail" not in caplog.text


def test_refusals_are_not_logged(table, caplog):
    caplog.set_level(logging.INFO)
    send(event_record(), key="wrong")
    send(event_record(schema=2))
    call("{")
    assert not caplog.records


def test_requests_match_the_dynamodb_api(monkeypatch):
    """The fake ignores most parameters; the botocore stubber checks them against the API model."""

    client = handler.boto3.client("dynamodb")
    monkeypatch.setattr(handler, "dynamodb", client)
    with Stubber(client) as stubber:
        stubber.add_response(
            "update_item",
            {},
            {
                "TableName": "test-table",
                "Key": {"pk": {"S": "quota#2025-12-18"}, "sk": {"S": "write_units"}},
                "UpdateExpression": ANY,
                "ConditionExpression": ANY,
                "ExpressionAttributeValues": ANY,
            },
        )
        stubber.add_response(
            "put_item",
            {},
            {
                "TableName": "test-table",
                "Item": ANY,
                "ConditionExpression": "attribute_not_exists(pk)",
            },
        )
        assert send(event_record())[1]["accepted"] == 1
        stubber.assert_no_pending_responses()

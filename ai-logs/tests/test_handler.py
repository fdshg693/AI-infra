"""Tests for lambda/handler.py. S3 is stubbed; nothing is sent anywhere."""

import base64
import gzip
import hashlib
import json
import logging
import re
from pathlib import Path

import handler
import pytest
from botocore.exceptions import ConnectTimeoutError
from botocore.stub import ANY, Stubber

FIXTURES = sorted((Path(__file__).parent / "fixtures").glob("*.otlp.json"))
BODY = '{"resourceLogs": []}'


def request(body=BODY, *, path="/v1/logs", method="POST", token="new-token", **headers):
    sent = {"content-type": "application/json"}
    if token is not None:
        sent["authorization"] = f"Bearer {token}"
    sent.update({name.replace("_", "-"): value for name, value in headers.items()})
    return {
        "rawPath": path,
        "requestContext": {"http": {"method": method}},
        "headers": sent,
        "body": body,
        "isBase64Encoded": False,
    }


@pytest.fixture
def s3():
    """Any S3 call a test did not announce fails it."""

    with Stubber(handler.s3) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


@pytest.fixture
def puts(monkeypatch):
    calls = []
    monkeypatch.setattr(handler.s3, "put_object", lambda **kwargs: calls.append(kwargs))
    return calls


def status(event):
    return handler.lambda_handler(event, None)["statusCode"]


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda path: path.name)
def test_stores_the_body_unchanged(puts, fixture):
    raw = fixture.read_bytes()
    response = handler.lambda_handler(request(raw.decode("utf-8")), None)
    assert (response["statusCode"], response["body"]) == (200, "{}")
    (put,) = puts
    assert gzip.decompress(put["Body"]) == raw
    digest = hashlib.sha256(raw).hexdigest()
    assert re.fullmatch(rf"otlp/\d{{4}}/\d\d/\d\d/{digest}\.json\.gz", put["Key"])
    assert put["IfNoneMatch"] == "*"


def test_same_body_gives_the_same_object(puts):
    event = request()
    encoded = request(base64.b64encode(BODY.encode()).decode()) | {"isBase64Encoded": True}
    assert status(event) == status(encoded) == 200
    assert puts[0]["Body"] == puts[1]["Body"]
    assert puts[0]["Key"].rpartition("/")[2] == puts[1]["Key"].rpartition("/")[2]


def test_every_listed_token_works(puts):
    assert status(request(token="old-token")) == 200
    assert status(request(authorization="bearer new-token")) == 200


def test_refusals(s3):
    big = json.dumps({"resourceLogs": ["x" * handler.MAX_BODY_BYTES]})
    assert status(request(path="/v1/metrics")) == 404
    assert status(request(method="GET")) == 405
    for event in (
        request(token=None),
        request(token="wrong"),
        request(token=""),
        request(authorization="new-token"),
        request(authorization="Basic new-token"),
    ):
        assert status(event) == 401
    assert status(request(content_type="application/x-protobuf")) == 415
    assert status(request(content_encoding="gzip")) == 415
    assert status(request(big)) == 413
    for body in ("", "{", "[]", "{}", '{"resourceLogs": {}}', "[" * 200_000, "\ud800"):
        assert status(request(body)) == 400
    assert status(request("%") | {"isBase64Encoded": True}) == 400


def test_refusal_order(s3):
    bad = {"content_type": "text/plain", "body": "x" * (handler.MAX_BODY_BYTES + 1)}
    assert status(request(path="/", method="GET", token=None, **bad)) == 404
    assert status(request(method="GET", token=None, **bad)) == 405
    assert status(request(token=None, **bad)) == 401
    assert status(request(**bad)) == 415
    assert status(request(bad["body"])) == 413


def test_content_type_parameters_are_accepted(puts):
    assert status(request(content_type="application/json; charset=utf-8")) == 200


def _fail(s3, code, http_status):
    s3.add_client_error(
        "put_object",
        code,
        "secret detail",
        http_status,
        expected_params={
            "Bucket": "test-bucket",
            "Key": ANY,
            "Body": ANY,
            "ContentType": "application/gzip",
            "IfNoneMatch": "*",
        },
    )


def test_already_stored_is_success(s3):
    _fail(s3, "PreconditionFailed", 412)
    assert status(request()) == 200


def test_conflict_is_retried(s3):
    _fail(s3, "ConditionalRequestConflict", 409)
    _fail(s3, "PreconditionFailed", 412)
    assert status(request()) == 200


def test_storage_failure_is_503(s3, monkeypatch, caplog):
    _fail(s3, "AccessDenied", 403)
    assert status(request()) == 503
    for _ in range(handler.CONFLICT_ATTEMPTS):
        _fail(s3, "ConditionalRequestConflict", 409)
    assert status(request()) == 503

    def timeout(**_):
        raise ConnectTimeoutError(endpoint_url="https://secret.example")

    monkeypatch.setattr(handler.s3, "put_object", timeout)
    assert status(request()) == 503
    assert "ConnectTimeoutError" in caplog.text
    assert "secret" not in caplog.text


def test_logs_only_counts(puts, caplog):
    caplog.set_level(logging.INFO)
    assert status(request('{"resourceLogs": [{"x": "private"}]}')) == 200
    assert "resource_logs=1 bytes=36" in caplog.text
    assert "private" not in caplog.text
    assert "new-token" not in caplog.text

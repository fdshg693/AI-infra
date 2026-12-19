import os
import sys
from pathlib import Path

# store.py reads these at import. The credentials are dummies: moto answers instead of AWS.
os.environ.update(
    AWS_ACCESS_KEY_ID="test",
    AWS_SECRET_ACCESS_KEY="test",
    AWS_DEFAULT_REGION="ap-northeast-1",
    TABLE_NAME="test-table",
)
os.environ.pop("AWS_PROFILE", None)
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / folder) for folder in ("lambda", "scripts", "tests")]

import boto3
import devices
import pytest
import store
from helpers import Api, Clock, create_table
from moto import mock_aws


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(store, "time", clock)
    monkeypatch.setattr(devices, "time", clock)
    monkeypatch.setattr("mailbox.time", clock)
    return clock


@pytest.fixture
def api(monkeypatch, clock):
    with mock_aws():
        client = boto3.client("dynamodb")
        create_table(client)
        monkeypatch.setattr(store, "client", client)
        yield Api()

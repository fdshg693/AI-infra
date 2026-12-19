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
from helpers import Api, Clock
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
        keys = ("pk", "sk", "index_pk", "index_sk")
        client.create_table(
            TableName="test-table",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in keys],
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": store.INDEX_NAME,
                    "KeySchema": [
                        {"AttributeName": "index_pk", "KeyType": "HASH"},
                        {"AttributeName": "index_sk", "KeyType": "RANGE"},
                    ],
                    "Projection": {
                        "ProjectionType": "INCLUDE",
                        "NonKeyAttributes": terraform_projection(),
                    },
                }
            ],
        )
        monkeypatch.setattr(store, "client", client)
        yield Api()


def terraform_projection():
    """The projected attributes as deployed, so that a missing one fails a test."""

    source = (ROOT / "terraform" / "main.tf").read_text(encoding="utf-8")
    block = source.split("non_key_attributes = [", 1)[1].split("]", 1)[0]
    return [line.split('"')[1] for line in block.splitlines() if '"' in line]

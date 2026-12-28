"""A fake clock and callers for the handler."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import devices
import handler
import store

ROOT = Path(__file__).resolve().parents[1]
AI = "https://github.com/fdshg693/AI.git"
TOOLS = "git@github.com:fdshg693/AI-tools.git"


def create_table(client):
    """The table of terraform/main.tf in a fake DynamoDB."""

    keys = ("pk", "sk", "index_pk", "index_sk")
    client.create_table(
        TableName=store.TABLE_NAME,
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


def terraform_projection():
    """The projected attributes as deployed, so that a missing one fails a test."""

    source = (ROOT / "terraform" / "main.tf").read_text(encoding="utf-8")
    block = source.split("non_key_attributes = [", 1)[1].split("]", 1)[0]
    return [line.split('"')[1] for line in block.splitlines() if '"' in line]


class Clock:
    """Time that moves one second per reading, so that everything has an order."""

    def __init__(self):
        self.now = 1_800_000_000.0

    def time(self):
        self.now += 1
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def later(self, seconds):
        """The time that many seconds from now, as a client writes it."""

        return datetime.fromtimestamp(self.now + seconds, timezone(timedelta(hours=9))).isoformat()


def new_id():
    return str(uuid.uuid4())


class Api:
    """Calls the handler as API Gateway does."""

    def __init__(self):
        self.tokens = {}
        self.response_headers = {}  # of the last call

    def raw(self, method, path, body=None, headers=None, claims=None, query=None):
        event = {
            "rawPath": path,
            "requestContext": {"http": {"method": method}},
            "headers": headers or {},
        }
        if body is not None:
            event["body"] = body if isinstance(body, str) else json.dumps(body)
        if query:
            event["queryStringParameters"] = query
        if claims is not None:
            event["requestContext"]["authorizer"] = {"jwt": {"claims": claims}}
        response = handler.lambda_handler(event, None)
        self.response_headers = response["headers"]
        return response["statusCode"], json.loads(response["body"])

    def ui(self, method, path, body=None, query=None):
        return self.raw(method, "/api/ui" + path, body, claims={"token_use": "access"}, query=query)

    def device(self, name, *, origin=AI, submodules=(), branch="main", agent="claude", **folders):
        """``folders``: ``cwd`` and ``root``. Without them it is an old client."""

        if name not in self.tokens:
            self.tokens[name] = devices.register(name)["token"]
        return Device(
            self,
            name,
            {
                "origin": origin,
                "submodules": list(submodules),
                "branch": branch,
                "agent": agent,
            }
            | folders,
        )


class Device:
    """One session on a device."""

    def __init__(self, api, name, session):
        self.api, self.name, self.session = api, name, session
        self.user_agent = None

    def headers(self):
        headers = {
            "authorization": f"Bearer {self.api.tokens[self.name]}",
            "x-agent-mailbox-device": self.name,
        }
        return headers if self.user_agent is None else headers | {"user-agent": self.user_agent}

    def get(self, path, **query):
        return self.api.raw("GET", "/api/device" + path, headers=self.headers(), query=query)

    def post(self, path, **body):
        return self._write("POST", path, body)

    def patch(self, path, **body):
        return self._write("PATCH", path, body)

    def _write(self, method, path, body):
        return self.api.raw(
            method, "/api/device" + path, {"session": self.session} | body, self.headers()
        )

    def send(self, title="title", body="body", not_before=None, **target):
        fields = {"id": new_id(), "title": title, "body": body, "not_before": not_before}
        status, payload = self.post("/requests", **fields, target=target)
        assert status == 200, payload
        return payload["request"]["id"]

    def act(self, request_id, action, body="text", message_id=None, **extra):
        name = "claim_id" if action == "claim" else "message_id"
        fields = {name: message_id or new_id()} | ({} if action == "claim" else {"body": body})
        fields |= extra
        return self.post(f"/requests/{request_id}/{action}", **fields)

    def inbox(self):
        status, payload = self.post("/inbox")
        assert status == 200, payload
        return payload

    def open_ids(self):
        return [request["id"] for request in self.inbox()["open"]]

    def reply_kinds(self):
        return [
            message["kind"] for reply in self.inbox()["replies"] for message in reply["messages"]
        ]

"""The web UI on this machine (``just dev``), without AWS.

It serves ``web/`` with the deployed Content-Security-Policy, runs the Lambda handler on an
in-memory table and stands in for the Cognito login. The data is gone when it stops.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
CLIENT_ID = "dev"

# store.py reads these at import. moto answers instead of AWS.
os.environ.update(
    AWS_ACCESS_KEY_ID="dev",
    AWS_SECRET_ACCESS_KEY="dev",
    AWS_DEFAULT_REGION="ap-northeast-1",
    TABLE_NAME="dev",
)
os.environ.pop("AWS_PROFILE", None)
sys.path[:0] = [str(ROOT / folder) for folder in ("lambda", "tests")]

import boto3
import handler
import manage
import store
from helpers import AI, TOOLS, Api, Device, create_table, new_id
from moto import mock_aws


class Login:
    """The endpoints of Cognito that the UI uses. Everybody is let in."""

    def __init__(self, origin: str, token_seconds: int) -> None:
        self.origin, self.token_seconds = origin, token_seconds
        self.codes: dict[str, str] = {}
        self.refresh_tokens: set[str] = set()
        self.access_tokens: dict[str, float] = {}

    def authorize(self, query: dict[str, str]) -> str:
        assert query["client_id"] == CLIENT_ID and query["redirect_uri"] == f"{self.origin}/"
        assert query["response_type"] == "code" and query["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self.codes[code] = query["code_challenge"]
        return f"{self.origin}/?" + urlencode({"code": code, "state": query["state"]})

    def token(self, form: dict[str, str]) -> dict | None:
        if form["grant_type"] == "authorization_code":
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if self.codes.pop(form["code"], None) != challenge:
                return None
        elif form["refresh_token"] in self.refresh_tokens:
            self.refresh_tokens.remove(form["refresh_token"])  # rotation
        else:
            return None
        access, refresh = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        self.access_tokens[access] = time.time() + self.token_seconds
        self.refresh_tokens.add(refresh)
        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": self.token_seconds,
            "token_type": "Bearer",
        }

    def accepts(self, authorization: str) -> bool:
        return self.access_tokens.get(authorization.removeprefix("Bearer "), 0) > time.time()


def hide(device: Device, request_id: str, action: str, **fields: object) -> None:
    request = device.get(f"/requests/{request_id}")[1]["request"]
    seen = {name: request[name] for name in ("version", "message_count")}
    status, payload = device.post(f"/requests/{request_id}/{action}", **seen, **fields)
    assert status == 200, payload


def sample_data() -> None:
    api = Api()
    sender, worker = api.device("laptop"), api.device("desktop", origin=TOOLS, branch="feature")
    asked = sender.send(
        "README の手順を確かめる",
        "手順どおりに動くか見てください。\n詳細: https://example.com/guide 。",
    )
    worker.act(asked, "claim")
    worker.act(asked, "messages", "2 番目の手順で止まりました。\n続けてよいですか？")
    sender.send("<script>alert(1)</script>", "<img src=x onerror=alert(1)>\n<b>太字にならない</b>")

    sender.send("公開してよいか決める", "差分を見て、可否を返信してください。", audience="human")
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    sender.send(
        "翌日の結果を確かめる", "自分宛のリマインドです。", tomorrow, device="laptop", repo=AI
    )

    helper = api.device("server")
    shared = sender.send("3 環境で調べる", "設定の違いを調べてください。", device="desktop")
    worker.act(shared, "claim")
    worker.act(shared, "messages", "server の設定も見てください。", target={"device": "server"})
    helper.act(shared, "messages", "違いはありません。", target={"device": "desktop"})
    worker.act(shared, "messages", "どちらに揃えますか？", target={"audience": "human"})

    bare = api.device("server", origin=None, branch=None, cwd="/srv/work", root=None)
    put_off = sender.send(
        "ログを整理する", "古いログを消してください。", device="server", folder="work"
    )
    bare.act(put_off, "claim")
    bare.act(put_off, "messages", "どこまで消しますか？", target={"audience": "human"})
    hide(bare, put_off, "snooze", message_id=new_id(), until=tomorrow, body="明日続けます。")
    ignored = sender.send(
        "設定ファイルを直す", "設定を直してください。", device="desktop", path="/home/me/work"
    )
    hide(worker, ignored, "dismiss", scope={"device": "desktop", "folder": "work"})
    hide(worker, ignored, "dismiss", scope={"device": "desktop", "branch": "feature"})

    issue = {"id": new_id(), "title": "設定をそろえる", "body": "3 環境の設定をそろえる作業。"}
    sender.post("/issues", **issue)
    for request_id in (asked, shared):
        sender.post(f"/requests/{request_id}/issue", issue_id=issue["id"])

    for name, token in api.tokens.items():
        print(f"device token ({name}): {token}")


def make_handler(login: Login, files: dict, csp: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status: int, content: bytes = b"", **headers: str) -> None:
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def reply_json(self, status: int, payload: dict) -> None:
            self.reply(status, json.dumps(payload).encode(), Content_Type="application/json")

        def handle_any(self) -> None:
            url = urlsplit(self.path)
            body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
            if url.path.startswith("/api/"):
                self.call_api(url.path, url.query, body)
            elif url.path.startswith("/dev-login/"):
                self.call_login(url.path, dict(parse_qsl(url.query)), dict(parse_qsl(body)))
            elif file := files.get(url.path.removeprefix("/") or "index.html"):
                self.reply(
                    200,
                    file[0],
                    Content_Type=file[1],
                    Cache_Control="no-store",
                    Content_Security_Policy=csp,
                    X_Content_Type_Options="nosniff",
                )
            else:
                self.reply(404)

        do_GET = do_POST = do_PATCH = do_DELETE = handle_any

        def call_login(self, path: str, query: dict, form: dict) -> None:
            match path.removeprefix("/dev-login"):
                case "/oauth2/authorize":
                    self.reply(302, Location=login.authorize(query))
                case "/oauth2/token":
                    tokens = login.token(form)
                    self.reply_json(200 if tokens else 400, tokens or {"error": "invalid_grant"})
                case "/oauth2/revoke":
                    login.refresh_tokens.discard(form["token"])
                    self.reply(200)
                case "/logout":
                    self.reply(302, Location=query["logout_uri"])
                case _:
                    self.reply(404)

        def call_api(self, path: str, query: str, body: str) -> None:
            context = {"http": {"method": self.command}}
            if path.startswith("/api/ui/"):
                # The JWT authorizer of the HTTP API
                if not login.accepts(self.headers.get("Authorization", "")):
                    self.reply_json(401, {"message": "Unauthorized"})
                    return
                context["authorizer"] = {"jwt": {"claims": {"token_use": "access"}}}
            response = handler.lambda_handler(
                {
                    "rawPath": path,
                    "requestContext": context,
                    "headers": {name.lower(): value for name, value in self.headers.items()},
                    "queryStringParameters": {
                        name: ",".join(values) for name, values in parse_qs(query).items()
                    },
                    "body": body,
                },
                None,
            )
            self.reply(response["statusCode"], response["body"].encode(), **response["headers"])

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--token-seconds", type=int, default=3600, help="life of an access token")
    options = parser.parse_args()
    origin = f"http://localhost:{options.port}"
    csp = (ROOT / "terraform" / "csp.tftpl").read_text(encoding="utf-8").strip()
    with mock_aws():
        store.client = boto3.client("dynamodb")
        create_table(store.client)
        sample_data()
        server = HTTPServer(
            ("127.0.0.1", options.port),
            make_handler(
                Login(origin, options.token_seconds),
                manage.web_files(f"{origin}/dev-login", CLIENT_ID),
                csp.replace("${login_url}", origin),
            ),
        )
        print(f"{origin}/  (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

import logging
import re

import handler
import pytest
import store
from helpers import ROOT, new_id

PATHS = {
    "device": ["/inbox", "/requests", f"/requests/{new_id()}", f"/requests/{new_id()}/claim"],
    "ui": ["/requests", "/devices", f"/requests/{new_id()}", "/devices/mac/token"],
}


def sample(path):
    path = path.replace(handler._ID, new_id()).replace(handler._NAME, "mac")
    return re.sub(r"\((\w+)(\|\w+)*\)", r"\1", path)


@pytest.mark.parametrize("area, method, path", [route[:3] for route in handler.ROUTES])
def test_every_route_refuses_anonymous_calls(api, area, method, path):
    path = sample(path)
    assert api.raw(method, f"/api/{area}{path}", {})[0] == 401
    # A device token does not open the UI, and a login does not open the device API.
    device = api.device("mac")
    if area == "ui":
        assert api.raw(method, f"/api/ui{path}", {}, device.headers())[0] == 401
    else:
        assert api.raw(method, f"/api/device{path}", {}, claims={"token_use": "access"})[0] == 401


def test_every_route_is_in_a_known_area():
    assert {route[0] for route in handler.ROUTES} == {"device", "ui"}


@pytest.mark.parametrize("path", ["/", "/api/", "/api/admin/requests", "/api/ui", "/other"])
def test_unknown_paths_are_refused(api, path):
    assert api.raw("GET", path)[0] == 401


def test_terraform_routes_have_the_right_authorizer():
    source = (ROOT / "terraform" / "api.tf").read_text(encoding="utf-8")
    routes = re.findall(r'resource "aws_apigatewayv2_route" .*?\n}', source, re.S)
    found = {}
    for route in routes:
        key = re.search(r'route_key\s*=\s*"(.+?)"', route)[1]
        found[key] = re.search(r'authorization_type\s*=\s*"(.+?)"', route)[1]
    assert found == {"ANY /api/device/{proxy+}": "NONE", "ANY /api/ui/{proxy+}": "JWT"}


def test_id_token_is_refused(api):
    assert api.raw("GET", "/api/ui/requests", claims={"token_use": "id"})[0] == 401


@pytest.mark.parametrize("token", ["", "x", "mac.short", "MAC." + "a" * 43, "mac." + "a" * 44])
def test_malformed_token_reads_nothing(api, monkeypatch, caplog, token):
    monkeypatch.setattr(store, "client", None)
    with caplog.at_level(logging.DEBUG, logger="root"):
        status, _ = api.raw(
            "GET", "/api/device/requests", headers={"authorization": f"Bearer {token}"}
        )
    assert status == 401
    assert not caplog.records


def test_wrong_and_unknown_tokens(api):
    api.device("mac")
    for name in ("mac", "other"):
        headers = {"authorization": f"Bearer {name}.{'a' * 43}", "x-agent-mailbox-device": name}
        assert api.raw("GET", "/api/device/requests", headers=headers)[0] == 401


def test_configuration_copied_from_another_device(api):
    headers = api.device("mac").headers()
    status, payload = api.raw(
        "GET", "/api/device/requests", headers=headers | {"x-agent-mailbox-device": "wsl"}
    )
    assert (status, payload["error"]["code"]) == (403, "device_mismatch")
    del headers["x-agent-mailbox-device"]
    assert api.raw("GET", "/api/device/requests", headers=headers)[0] == 400


def test_device_lifecycle(api):
    status, created = api.ui("POST", "/devices", {"name": "mac"})
    assert status == 200 and created["token"].startswith("mac.")
    assert created["token"] not in str(store.list_devices())
    assert api.ui("POST", "/devices", {"name": "mac"})[0] == 409
    assert api.ui("POST", "/devices", {"name": "Mac!"})[0] == 400

    api.tokens["mac"] = created["token"]
    mac = api.device("mac")
    assert mac.get("/requests")[0] == 200
    (listed,) = api.ui("GET", "/devices")[1]["devices"]
    assert listed["last_used_at"] and "token_hash" not in listed

    old = mac.headers()
    api.tokens["mac"] = api.ui("POST", "/devices/mac/token")[1]["token"]
    assert api.raw("GET", "/api/device/requests", headers=old)[0] == 401
    assert mac.get("/requests")[0] == 200
    assert api.ui("POST", "/devices/mac/revoke")[0] == 200
    assert mac.get("/requests")[0] == 401
    api.tokens["mac"] = api.ui("POST", "/devices/mac/token")[1]["token"]
    assert mac.get("/requests")[0] == 200
    assert api.ui("POST", "/devices/other/token")[0] == 404
    assert api.ui("POST", "/devices/other/revoke")[0] == 404


def test_last_use_is_written_once_an_hour(api, clock):
    mac = api.device("mac")
    mac.get("/requests")
    first = store.get_device("mac")["last_used_at"]
    mac.get("/requests")
    assert store.get_device("mac")["last_used_at"] == first
    clock.now += 3600
    mac.get("/requests")
    assert store.get_device("mac")["last_used_at"] > first


def test_unexpected_errors_hide_the_contents(api, monkeypatch, caplog):
    mac = api.device("mac")

    def fail(*_):
        raise RuntimeError("secret-title")

    monkeypatch.setattr(store, "create_request", fail)
    status, payload = mac.post("/requests", id=new_id(), title="secret-title", body="b")
    assert (status, payload["error"]["code"]) == (500, "internal")
    assert "RuntimeError at fail" in caplog.text
    assert "secret-title" not in caplog.text + str(payload)

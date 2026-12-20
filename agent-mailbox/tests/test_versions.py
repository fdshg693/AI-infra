import re

import pytest
import store
import versions
from helpers import new_id

MINIMUM = "x-agent-mailbox-minimum-cli"
RECOMMENDED = "x-agent-mailbox-recommended-cli"


@pytest.fixture
def limits(monkeypatch):
    def change(minimum, recommended):
        monkeypatch.setattr(versions, "MINIMUM_CLI", minimum)
        monkeypatch.setattr(versions, "RECOMMENDED_CLI", recommended)

    change("0.9.0", "0.10.0")
    return change


def test_declared_versions():
    for version in (versions.MINIMUM_CLI, versions.RECOMMENDED_CLI):
        assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
    assert versions.numbers(versions.RECOMMENDED_CLI) >= versions.numbers(versions.MINIMUM_CLI)


@pytest.mark.parametrize(
    "minimum, version, status",
    [
        ("0.9.0", "0.8.9", 426),
        ("0.9.0", "0.9.0", 200),
        ("0.9.0", "0.9.1", 200),
        ("0.9.0", "0.10.0", 200),
        ("0.10.0", "0.9.0", 426),
        ("0.10.0", "1.0.0", 200),
    ],
)
def test_versions_are_compared_as_numbers(api, limits, minimum, version, status):
    limits(minimum, "1.0.0")
    mac = api.device("mac")
    mac.user_agent = f"agent-mailbox/{version}"
    assert mac.get("/requests")[0] == status


@pytest.mark.parametrize(
    "user_agent",
    [
        None,
        "",
        "agent-mailbox-hook",
        "curl/8.0",
        "agent-mailbox/",
        "agent-mailbox/0.1",
        "agent-mailbox/0.1.0.0",
        "agent-mailbox/0.1.0-beta",
        "agent-mailbox/0.1.x",
        "agent-mailbox/٠.١.٠",
        "agent-mailbox/0.0." + "1" * 5000,
    ],
)
def test_callers_without_a_readable_version_pass(api, limits, user_agent):
    mac = api.device("mac")
    mac.user_agent = user_agent
    assert mac.post("/inbox")[0] == 200


def test_refusal_says_how_to_update(api, limits):
    mac = api.device("mac")
    mac.user_agent = "agent-mailbox/0.2.0"
    status, payload = mac.get("/requests")
    assert (status, payload["error"]["code"]) == (426, "cli_outdated")
    message = payload["error"]["message"]
    for part in ("0.2.0", "0.9.0", "git merge origin/main", "uv tool install"):
        assert part in message
    assert "\n" not in message


def test_refusal_changes_nothing(api, limits):
    mac, wsl = api.device("mac"), api.device("wsl")
    unclaimed = mac.send(device="wsl")
    answered = mac.send(device="wsl")
    assert wsl.act(answered, "claim")[0] == 200
    assert wsl.act(answered, "messages")[0] == 200
    (reply,) = mac.inbox()["replies"]
    read = [message["id"] for message in reply["messages"]]

    def stored():
        items = store.client.scan(TableName=store.TABLE_NAME)["Items"]
        for item in items:
            item.pop("last_used_at", None)  # authentication may write this one
        return sorted(items, key=lambda item: (item["pk"]["S"], item["sk"]["S"]))

    before = stored()
    mac.user_agent = wsl.user_agent = "agent-mailbox/0.2.0"
    fields = {"title": "t", "body": "b", "target": {}}
    assert mac.post("/requests", id=new_id(), **fields)[0] == 426
    assert wsl.act(unclaimed, "claim")[0] == 426
    assert mac.post(f"/requests/{answered}/read", message_ids=read)[0] == 426
    assert stored() == before

    # The same calls do change it once the CLI is updated.
    mac.user_agent = wsl.user_agent = "agent-mailbox/0.10.0"
    assert wsl.act(unclaimed, "claim")[0] == 200
    assert mac.post(f"/requests/{answered}/read", message_ids=read)[0] == 200
    assert stored() != before


def test_refusal_comes_before_the_route_and_the_body(api, limits):
    mac = api.device("mac")
    for user_agent, statuses in (
        ("agent-mailbox/0.2.0", [426, 426, 426]),
        ("agent-mailbox/0.9.0", [400, 404, 405]),
    ):
        mac.user_agent = user_agent
        headers = mac.headers()
        assert [
            api.raw("POST", "/api/device/inbox", "{broken", headers)[0],
            api.raw("GET", "/api/device/nowhere", headers=headers)[0],
            api.raw("GET", "/api/device/inbox", headers=headers)[0],
        ] == statuses


def test_authenticated_answers_declare_the_versions(api, limits, monkeypatch):
    mac = api.device("mac")

    def declared():
        return api.response_headers.get(MINIMUM), api.response_headers.get(RECOMMENDED)

    expected = ("0.9.0", "0.10.0")
    assert mac.get("/requests")[0] == 200 and declared() == expected
    assert mac.get("/nowhere")[0] == 404 and declared() == expected
    mac.user_agent = "agent-mailbox/0.2.0"
    assert mac.get("/requests")[0] == 426 and declared() == expected
    mac.user_agent = None

    def fail(*_):
        raise RuntimeError

    monkeypatch.setattr(store, "create_request", fail)
    assert mac.post("/requests", id=new_id(), title="t", body="b")[0] == 500
    assert declared() == expected


def test_other_answers_do_not_declare_the_versions(api, limits):
    old = {"user-agent": "agent-mailbox/0.2.0"}
    headers = api.device("mac").headers() | old
    unnamed = {name: headers[name] for name in headers if name != "x-agent-mailbox-device"}
    path = "/api/device/requests"
    for status, sent in (
        (401, old),
        (400, unnamed),
        (403, headers | {"x-agent-mailbox-device": "wsl"}),
    ):
        assert api.raw("GET", path, headers=sent)[0] == status
        assert not {MINIMUM, RECOMMENDED} & set(api.response_headers)

    access = {"token_use": "access"}
    assert api.raw("GET", "/api/ui/requests", headers=old, claims=access)[0] == 200
    assert not {MINIMUM, RECOMMENDED} & set(api.response_headers)

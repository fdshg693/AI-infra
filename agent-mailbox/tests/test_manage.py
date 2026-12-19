import sys

import devices
import manage
import pytest
import store


def test_destroyed_includes_replacements():
    plan = {
        "resource_changes": [
            {"address": "a", "change": {"actions": ["create"]}},
            {"address": "b", "change": {"actions": ["update"]}},
            {"address": "c", "change": {"actions": ["delete", "create"]}},
            {"address": "d", "change": {"actions": ["delete"]}},
        ]
    }
    assert manage.destroyed(plan) == ["c", "d"]
    assert manage.destroyed({}) == []


def run(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["manage.py", *arguments])
    manage.main()


def test_device_commands(api, monkeypatch, capsys):
    monkeypatch.setattr(manage, "device_commands", lambda: devices)
    run(monkeypatch, "device-register", "mac")
    token = capsys.readouterr().out.strip()
    assert devices.authenticate(f"Bearer {token}") == "mac"
    run(monkeypatch, "device-token", "mac")
    assert devices.authenticate(f"Bearer {capsys.readouterr().out.strip()}") == "mac"
    run(monkeypatch, "device-revoke", "mac")
    assert store.get_device("mac")["revoked_at"]
    capsys.readouterr()
    run(monkeypatch, "devices")
    assert capsys.readouterr().out.startswith("mac\trevoked")
    for arguments in (("device-register", "mac"), ("device-register", "Bad!"), ("device-token",)):
        with pytest.raises(SystemExit):
            run(monkeypatch, *arguments)

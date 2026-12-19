import json
import sys

import boto3
import devices
import manage
import pytest
import store
from moto import mock_aws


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


def test_web_files_and_upload():
    files = manage.web_files("https://login.example", "client")
    assert files["index.html"][1].startswith("text/html")
    assert files["js/main.js"][1].startswith("text/javascript")
    assert json.loads(files["config.json"][0]) == {
        "loginUrl": "https://login.example",
        "clientId": "client",
    }
    assert not [name for name in files if "test" in name or name == "package.json"]

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="site")
        s3.put_object(Bucket="site", Key="js/old.js", Body=b"")
        manage.upload(s3, "site", files)
        listed = s3.list_objects_v2(Bucket="site")["Contents"]
        assert {item["Key"] for item in listed} == set(files)
        page = s3.get_object(Bucket="site", Key="index.html")
        assert page["CacheControl"] == "no-cache"
        assert page["ContentType"] == files["index.html"][1]

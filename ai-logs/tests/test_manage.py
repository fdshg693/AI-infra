"""Tests for scripts/manage.py. Terraform, AWS and the network are not used."""

import hashlib
import re
import stat

import manage
import pytest

ENV = "# comment\nSERVER_IP=vm.example\nOTLP_AUTH_TOKEN=vm-token\n"
OLD_HASH = "a" * 64


@pytest.fixture
def files(tmp_path, monkeypatch):
    env, tfvars = tmp_path / ".env", tmp_path / "terraform.tfvars"
    env.write_text(ENV)
    tfvars.write_text('token_sha256s = []\nbudget_email  = "you@example.com"\n')
    monkeypatch.setattr(manage, "ENV_FILE", env)
    monkeypatch.setattr(manage, "TFVARS_FILE", tfvars)
    return env, tfvars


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


def test_env_value_is_replaced_or_added():
    added = manage.with_env_value(ENV, "INGEST_TOKEN", r"a\1b")
    assert added == ENV + "INGEST_TOKEN=a\\1b\n"
    assert manage.with_env_value(added, "INGEST_TOKEN", "c") == ENV + "INGEST_TOKEN=c\n"
    assert manage.with_env_value("A=1", "B", "2") == "A=1\nB=2\n"


def test_token_hashes_are_kept():
    one = manage.with_token_hash('token_sha256s = []\nx = "y"\n', OLD_HASH)
    assert one == f'token_sha256s = [\n  "{OLD_HASH}",\n]\nx = "y"\n'
    two = manage.with_token_hash(one, "b" * 64)
    assert re.findall(r'"(\w{64})"', two) == [OLD_HASH, "b" * 64]
    with pytest.raises(SystemExit):
        manage.with_token_hash("# token_sha256s = []\n", OLD_HASH)


def test_token_is_written_but_not_printed(files, capsys):
    env, tfvars = files
    manage.token()
    text = env.read_text()
    assert text.startswith(ENV)
    token = manage.env_value(text, "INGEST_TOKEN")
    digest = hashlib.sha256(token.encode()).hexdigest()
    assert digest in tfvars.read_text()
    assert token not in tfvars.read_text()
    shown = capsys.readouterr()
    assert token not in shown.out + shown.err
    assert digest not in shown.out + shown.err
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_token_changes_nothing_when_a_file_is_missing(files):
    env, tfvars = files
    tfvars.unlink()
    with pytest.raises(SystemExit):
        manage.token()
    assert env.read_text() == ENV


def test_apply_refuses_to_destroy(files, tmp_path, monkeypatch):
    plan = tmp_path / "ingest.tfplan"
    plan.write_text("")
    monkeypatch.setattr(manage, "PLAN_FILE", plan)
    shown = '{"resource_changes": [{"address": "a", "change": {"actions": ["delete"]}}]}'
    monkeypatch.setattr(manage, "capture", lambda *_: shown)
    monkeypatch.setattr(manage, "terraform", lambda *_: pytest.fail("applied"))
    with pytest.raises(SystemExit, match="refusing"):
        manage.apply()

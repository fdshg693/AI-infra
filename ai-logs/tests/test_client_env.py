"""Tests for scripts/client_env.py. Uses a temporary home; nothing is sent anywhere."""

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import client_env

TOKEN = "dummytoken0123"
ENDPOINT = "https://ai-logs.example"
ENV = f"INGEST_ENDPOINT={ENDPOINT}/\nINGEST_TOKEN={TOKEN}\n"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="exercises the macOS/Linux paths")


@pytest.fixture
def home(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(ENV)
    monkeypatch.setattr(client_env, "ENV_FILE", env_file)
    monkeypatch.setattr(
        client_env, "managed_path", lambda: tmp_path / "managed-settings.d" / "ai-logs.json"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)
    return tmp_path


@pytest.fixture
def no_sudo(monkeypatch):
    def run(script, *args):
        subprocess.run(["sh", "-c", script, "sh", *map(str, args)], check=True)

    monkeypatch.setattr(client_env, "_as_root", run)


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["client_env.py", *argv])
    client_env.main()


def write_settings(home, data, mode=0o644):
    path = home / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps(data))
    path.chmod(mode)
    return path


def mode(path):
    return path.stat().st_mode & 0o777


def test_install_keeps_other_keys_and_is_idempotent(home, monkeypatch, capsys):
    path = write_settings(home, {"model": "x", "env": {"OTHER": "1"}}, 0o640)
    run(monkeypatch, "install")
    first = path.read_bytes()
    data = json.loads(first)
    assert data["model"] == "x" and data["env"]["OTHER"] == "1"
    assert set(data["env"]) == {"OTHER", *client_env.MANAGED_KEYS}
    backup = path.with_name("settings.json.ai-logs.bak")
    assert json.loads(backup.read_text())["env"] == {"OTHER": "1"}
    assert mode(path) == mode(backup) == 0o640

    run(monkeypatch, "install")
    assert path.read_bytes() == first
    assert json.loads(backup.read_text())["env"] == {"OTHER": "1"}

    run(monkeypatch, "purge")
    assert json.loads(path.read_text()) == {"model": "x", "env": {"OTHER": "1"}}
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "settings.json",
        "settings.json.ai-logs.bak",
    ]


def test_values_for_the_receiver(home, monkeypatch):
    run(monkeypatch, "install")
    env = json.loads((home / ".claude" / "settings.json").read_text())["env"]
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == ENDPOINT  # no trailing slash
    assert env["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/json"
    assert env["OTEL_EXPORTER_OTLP_HEADERS"] == f"Authorization=Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("SERVER_IP=192.0.2.1\nOTLP_AUTH_TOKEN=old\n", "old VM"),
        (ENV.replace("https:", "http:"), "must be https"),
        (ENV.replace("example/", "example/v1/logs"), "without a path"),
    ],
)
def test_unusable_env_file_stops_before_writing(home, monkeypatch, content, message):
    (home / ".env").write_text(content)
    for action in ("install", "codex-install"):
        with pytest.raises(SystemExit, match=message):
            run(monkeypatch, action)
    assert not (home / ".claude").exists() and not (home / ".codex").exists()


def test_install_creates_private_file(home, monkeypatch):
    run(monkeypatch, "install")
    assert mode(home / ".claude" / "settings.json") == 0o600


def test_install_keeps_symlink(home, monkeypatch):
    real = home / "dotfiles.json"
    real.write_text("{}")
    link = home / ".claude" / "settings.json"
    link.parent.mkdir()
    link.symlink_to(real)
    run(monkeypatch, "install")
    assert link.is_symlink()
    assert "env" in json.loads(real.read_text())


def test_stops_when_file_changes_meanwhile(home):
    path = write_settings(home, {"new": 1})
    with pytest.raises(SystemExit, match="changed while"):
        client_env._replace_file(path, b"{}", b'{"mine": 1}')
    assert json.loads(path.read_text()) == {"new": 1}


@pytest.mark.parametrize("target", ["windows", "wsl", "all"])
def test_windows_targets_stop_before_writing(home, monkeypatch, target):
    with pytest.raises(SystemExit, match="only on Windows"):
        run(monkeypatch, "install", "--target", target)
    assert not (home / ".claude").exists()


@pytest.mark.parametrize("content", ["{broken", "[]", '{"env": ["x"]}'])
def test_invalid_settings_are_left_alone(home, monkeypatch, no_sudo, content):
    path = write_settings(home, {})
    path.write_text(content)
    for target in ("local", "managed"):
        with pytest.raises(SystemExit):
            run(monkeypatch, "install", "--target", target)
    assert path.read_text() == content
    assert not client_env.managed_path().exists()


def test_managed_moves_the_keys(home, monkeypatch, no_sudo, capsys):
    settings = write_settings(home, {"model": "x"})
    run(monkeypatch, "install")
    run(monkeypatch, "install", "--target", "managed")
    managed = client_env.managed_path()
    assert set(json.loads(managed.read_text())["env"]) == set(client_env.MANAGED_KEYS)
    assert mode(managed) == 0o600
    assert json.loads(settings.read_text()) == {"model": "x"}
    assert [p.name for p in managed.parent.iterdir()] == ["ai-logs.json"]

    with pytest.raises(SystemExit, match="wins over"):
        run(monkeypatch, "install")
    run(monkeypatch, "install", "--target", "managed")
    run(monkeypatch, "purge", "--target", "managed")
    assert not managed.exists()
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


def test_managed_file_of_someone_else_is_kept(home, monkeypatch, no_sudo):
    managed = client_env.managed_path()
    managed.parent.mkdir()
    managed.write_text('{"permissions": {}}')
    for action in ("install", "purge"):
        with pytest.raises(SystemExit, match="did not write"):
            run(monkeypatch, action, "--target", "managed")
    assert managed.read_text() == '{"permissions": {}}'


def test_refuses_sudo(home, monkeypatch):
    monkeypatch.setenv("SUDO_USER", "someone")
    with pytest.raises(SystemExit, match="without sudo"):
        run(monkeypatch, "install")


CODEX = """# top comment
model = "m"

[projects."/a b"]
trust_level = "trusted"  # keep

# about hooks
[hooks.state]
"/x/hooks.json:stop:0:0" = { trusted_hash = "h" }
"""


def write_codex(home, text):
    path = home / ".codex" / "config.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.encode())
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_codex_round_trip(home, monkeypatch, capsys, newline):
    original = CODEX.replace("\n", newline)
    path = write_codex(home, original)
    run(monkeypatch, "codex-install")
    first = path.read_bytes()
    text = first.decode()
    assert text.startswith(original)
    assert text.count("\n") == text.count(newline)
    otel = tomllib.loads(text)["otel"]
    exporter = otel["exporter"]["otlp-http"]
    assert exporter["endpoint"] == f"{ENDPOINT}/v1/logs"
    assert exporter["protocol"] == "json"
    assert otel["tool_result"] == {"max_bytes": 0}
    run(monkeypatch, "codex-install")
    assert path.read_bytes() == first
    assert mode(path) == 0o600
    run(monkeypatch, "codex-purge")
    assert path.read_bytes() == original.encode()
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


def test_codex_token_rotation_keeps_the_rest(home, monkeypatch):
    path = write_codex(home, CODEX)
    run(monkeypatch, "codex-install")
    # Codex may add tables after ours.
    path.write_text(path.read_text() + '\n# later\n[tui]\ntheme = "t"\n')
    (home / ".env").write_text(ENV.replace(TOKEN, "rotated"))
    run(monkeypatch, "codex-install")
    text = path.read_text()
    assert TOKEN not in text and "rotated" in text
    run(monkeypatch, "codex-purge")
    assert path.read_text() == CODEX + '\n# later\n[tui]\ntheme = "t"\n'


@pytest.mark.parametrize(
    "otel",
    [
        '[otel]\nexporter = "none"\n',
        'otel.environment = "dev"\n',
        '[otel]\n[otel.exporter.otlp-http]\nendpoint = "https://elsewhere.example/v1/logs"\n',
    ],
)
def test_codex_other_otel_is_left_alone(home, monkeypatch, otel):
    path = write_codex(home, otel)
    for action in ("codex-install", "codex-purge"):
        with pytest.raises(SystemExit):
            run(monkeypatch, action)
    assert path.read_text() == otel


VM_OTEL = """[otel]
environment = "production"
log_user_prompt = false

[otel.exporter.otlp-http]
endpoint = "https://192.0.2.1:4318/v1/logs"
protocol = "binary"
headers = { "Authorization" = "Bearer old" }
"""


def test_codex_vm_otel_is_replaced(home, monkeypatch):
    path = write_codex(home, CODEX + "\n" + VM_OTEL)
    run(monkeypatch, "codex-install")
    assert path.read_text().startswith(CODEX) and "192.0.2.1" not in path.read_text()
    path.write_text(CODEX + "\n" + VM_OTEL)
    run(monkeypatch, "codex-purge")
    assert path.read_text() == CODEX


def test_codex_edited_vm_otel_is_left_alone(home, monkeypatch):
    text = VM_OTEL.replace("log_user_prompt = false", "log_user_prompt = true")
    path = write_codex(home, text)
    for action in ("codex-install", "codex-purge"):
        with pytest.raises(SystemExit):
            run(monkeypatch, action)
    assert path.read_text() == text


def test_codex_other_endpoint_needs_purge(home, monkeypatch):
    path = write_codex(home, CODEX)
    run(monkeypatch, "codex-install")
    (home / ".env").write_text(ENV.replace("ai-logs.example", "new.example"))
    with pytest.raises(SystemExit, match="different"):
        run(monkeypatch, "codex-install")
    run(monkeypatch, "codex-purge")
    run(monkeypatch, "codex-install")
    assert "new.example" in path.read_text()


def test_codex_creates_private_file(home, monkeypatch):
    run(monkeypatch, "codex-install")
    assert mode(home / ".codex" / "config.toml") == 0o600


# The WSL scripts need GNU chmod/readlink, so on macOS this runs only with coreutils' gnubin.
def _gnu():
    r = subprocess.run(["chmod", "--version"], capture_output=True, text=True)
    return "GNU" in r.stdout


@pytest.mark.skipif(not (shutil.which("jq") and _gnu()), reason="needs jq and GNU coreutils")
def test_wsl_scripts(home):
    def bash(script, payload):
        r = subprocess.run(
            ["bash", "-c", script], input=json.dumps(payload), capture_output=True, text=True
        )
        assert TOKEN not in r.stdout + r.stderr
        return r

    v = client_env.derive_vars({"INGEST_ENDPOINT": ENDPOINT, "INGEST_TOKEN": TOKEN})
    path = home / ".claude" / "settings.json"
    assert bash(client_env._WSL_CHECK, None).returncode == 0
    assert bash(client_env._WSL_INSTALL, v).returncode == 0
    assert mode(path) == 0o600
    path.write_text('{"model": "x"}')
    path.chmod(0o644)
    assert bash(client_env._WSL_INSTALL, v).returncode == 0
    assert json.loads(path.read_text()) == {"model": "x", "env": v}
    assert mode(path) == 0o644
    assert "(no change)" in bash(client_env._WSL_INSTALL, v).stdout
    assert bash(client_env._WSL_PURGE, list(v)).returncode == 0
    assert json.loads(path.read_text()) == {"model": "x"}
    path.write_text("[]")
    assert bash(client_env._WSL_CHECK, None).returncode == 4

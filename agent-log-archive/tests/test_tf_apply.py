"""Unit tests for the apply helper. They do not run Terraform or call Azure."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tf_apply  # noqa: E402


def test_merge_env_does_not_overwrite_a_secret(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "AZURE_STORAGE_CONNECTION_STRING=keep-me\nAZURE_STORAGE_CONTAINER=\n",
        encoding="utf-8",
    )
    written = tf_apply.merge_env_file(
        path,
        {
            "AZURE_STORAGE_CONNECTION_STRING": "new-secret",
            "AZURE_STORAGE_CONTAINER": "sessions",
        },
    )
    text = path.read_text(encoding="utf-8")
    assert "keep-me" in text
    assert "new-secret" not in text
    assert "AZURE_STORAGE_CONTAINER=sessions" in text
    assert written == ["AZURE_STORAGE_CONTAINER"]


def test_destroy_count_is_not_a_substring_match() -> None:
    assert tf_apply.destroy_count("Plan: 1 to add, 0 to change, 0 to destroy.") == 0
    assert tf_apply.destroy_count("Plan: 0 to add, 0 to change, 10 to destroy.") == 10
    assert tf_apply.destroy_count("No changes. Infrastructure is up-to-date.") is None

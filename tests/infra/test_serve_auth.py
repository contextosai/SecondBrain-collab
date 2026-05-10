"""Tests for local serve daemon auth token persistence."""

from __future__ import annotations

import json
import stat

from brain.serve.auth import AUTH_FILE_NAME, ensure_local_auth_token
from brain.serve.tokens import (
    init_managed_auth_token,
    inspect_local_auth_token,
    rotate_managed_auth_token,
)


def _file_mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_ensure_local_auth_token_generates_token_file(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    token, path = ensure_local_auth_token()

    assert path == test_env["state"] / AUTH_FILE_NAME
    assert len(token) >= 40
    assert token != "trust-preview"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["token"] == token
    assert payload["updated_at"]
    assert _file_mode(path) == 0o600


def test_ensure_local_auth_token_rotates_trust_preview_file(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)
    path = test_env["state"] / AUTH_FILE_NAME
    path.write_text(
        json.dumps({"token": "trust-preview", "updated_at": "2026-04-25T21:01:10+00:00"}),
        encoding="utf-8",
    )
    path.chmod(0o644)

    token, returned_path = ensure_local_auth_token()

    assert returned_path == path
    assert token != "trust-preview"
    assert len(token) >= 40
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["token"] == token
    assert _file_mode(path) == 0o600


def test_ensure_local_auth_token_preserves_existing_token(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)
    path = test_env["state"] / AUTH_FILE_NAME
    path.write_text(
        json.dumps({"token": "local-custom-token", "updated_at": "2026-04-25T21:01:10+00:00"}),
        encoding="utf-8",
    )

    token, returned_path = ensure_local_auth_token()

    assert returned_path == path
    assert token == "local-custom-token"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["token"] == "local-custom-token"


def test_managed_token_rejects_weak_explicit_token(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    try:
        init_managed_auth_token(explicit_token="changeme-please")
    except ValueError as exc:
        assert "known placeholder" in str(exc)
    else:  # pragma: no cover - defensive branch
        raise AssertionError("weak token was accepted")


def test_rotate_managed_token_writes_secure_file(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    first, path, source = init_managed_auth_token()
    second, rotated_path = rotate_managed_auth_token()

    assert source == "generated"
    assert rotated_path == path
    assert second != first
    assert _file_mode(path) == 0o600
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["token"] == second


def test_inspect_local_auth_token_does_not_reveal_secret(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)
    token, _, _ = init_managed_auth_token()

    payload = inspect_local_auth_token().to_dict()

    assert payload["active_source"] == "file"
    assert payload["active_fingerprint"]
    assert token not in json.dumps(payload)
    assert "token" not in payload

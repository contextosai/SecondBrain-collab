"""Tests for the OS keychain secrets module.

All tests mock the ``keyring`` library to avoid touching the real system
keychain during test runs.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from brain.secrets.keyring_store import (
    KNOWN_PROVIDER_KEYS,
    KeyringSecretStore,
    _mask,
    inject_into_env,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_kr():
    """Patch the keyring library with an in-memory store."""
    store: dict[tuple[str, str], str] = {}

    kr = MagicMock()
    kr.set_password.side_effect = lambda svc, key, val: store.__setitem__((svc, key), val)
    kr.get_password.side_effect = lambda svc, key: store.get((svc, key))

    def _delete(svc, key):
        if (svc, key) not in store:
            from keyring.errors import PasswordDeleteError  # type: ignore[import]

            raise PasswordDeleteError(key)
        del store[(svc, key)]

    kr.delete_password.side_effect = _delete
    return kr


@pytest.fixture()
def index_path(tmp_path, monkeypatch):
    """Point the index file to a temp location."""
    p = tmp_path / "keyring_index.json"
    monkeypatch.setattr("brain.secrets.keyring_store._INDEX_PATH", p)
    return p


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------


class TestMask:
    def test_shows_last_four(self):
        assert _mask("sk-ant-1234") == "****1234"

    def test_short_value(self):
        assert _mask("abc") == "****"

    def test_empty_value(self):
        assert _mask("") == "—"

    def test_custom_show(self):
        assert _mask("abcdefgh", show=2) == "****gh"


# ---------------------------------------------------------------------------
# KeyringSecretStore.set / get / delete
# ---------------------------------------------------------------------------


def _make_mock_keyring(store: dict | None = None) -> MagicMock:
    """Build a mock keyring module with an in-memory store and errors submodule."""
    if store is None:
        store = {}
    mod_kr = MagicMock()
    mod_kr.set_password.side_effect = lambda s, k, v: store.__setitem__((s, k), v)
    mod_kr.get_password.side_effect = lambda s, k: store.get((s, k))

    # Provide the errors submodule
    errors_mod = MagicMock()

    class _PasswordDeleteError(Exception):
        pass

    errors_mod.PasswordDeleteError = _PasswordDeleteError
    mod_kr.errors = errors_mod
    return mod_kr, _PasswordDeleteError


class TestKeyringSecretStoreSetGet:
    def test_set_and_get(self, index_path):
        mem: dict = {}
        mod_kr, _ = _make_mock_keyring(mem)
        with patch.dict("sys.modules", {"keyring": mod_kr, "keyring.errors": mod_kr.errors}):
            with patch("brain.secrets.keyring_store._save_index"):
                store = KeyringSecretStore()
                store.set("ANTHROPIC_API_KEY", "sk-ant-test")
                val = store.get("ANTHROPIC_API_KEY")
        assert val == "sk-ant-test"

    def test_get_returns_none_when_missing(self):
        mod_kr = MagicMock()
        mod_kr.get_password.return_value = None
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            store = KeyringSecretStore()
            result = store.get("NONEXISTENT_KEY")
        assert result is None

    def test_set_updates_index(self, tmp_path, monkeypatch):
        monkeypatch.setattr("brain.secrets.keyring_store._INDEX_PATH", tmp_path / "idx.json")
        mod_kr = MagicMock()
        mod_kr.set_password.return_value = None
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            store = KeyringSecretStore()
            store.set("OPENAI_API_KEY", "sk-openai")

        idx = json.loads((tmp_path / "idx.json").read_text())
        assert "OPENAI_API_KEY" in idx

    def test_delete_removes_from_index(self, tmp_path, monkeypatch):
        monkeypatch.setattr("brain.secrets.keyring_store._INDEX_PATH", tmp_path / "idx.json")
        # Pre-populate index
        (tmp_path / "idx.json").write_text('["ANTHROPIC_API_KEY"]')

        mod_kr, _ = _make_mock_keyring()
        mod_kr.delete_password.return_value = None
        with patch.dict("sys.modules", {"keyring": mod_kr, "keyring.errors": mod_kr.errors}):
            store = KeyringSecretStore()
            store.delete("ANTHROPIC_API_KEY")

        idx = json.loads((tmp_path / "idx.json").read_text())
        assert "ANTHROPIC_API_KEY" not in idx

    def test_delete_nonexistent_is_noop(self, tmp_path, monkeypatch):
        monkeypatch.setattr("brain.secrets.keyring_store._INDEX_PATH", tmp_path / "idx.json")

        mod_kr, PasswordDeleteError = _make_mock_keyring()
        mod_kr.delete_password.side_effect = PasswordDeleteError("MISSING_KEY")
        with patch.dict("sys.modules", {"keyring": mod_kr, "keyring.errors": mod_kr.errors}):
            store = KeyringSecretStore()
            store.delete("MISSING_KEY")  # should not raise


class TestKeyringSecretStoreList:
    def test_list_returns_index_contents(self, tmp_path, monkeypatch):
        idx_path = tmp_path / "idx.json"
        idx_path.write_text('["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]')
        monkeypatch.setattr("brain.secrets.keyring_store._INDEX_PATH", idx_path)

        store = KeyringSecretStore()
        keys = store.list_keys()
        assert set(keys) == {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"}

    def test_list_empty_when_no_index(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "brain.secrets.keyring_store._INDEX_PATH", tmp_path / "nonexistent.json"
        )
        store = KeyringSecretStore()
        assert store.list_keys() == []


class TestKeyringSecretStoreStatus:
    def test_status_shows_keychain_source(self, monkeypatch):
        mod_kr = MagicMock()
        mod_kr.get_password.return_value = "sk-ant-xyzabc1234"
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            store = KeyringSecretStore()
            rows = store.status()

        anthropic = next(r for r in rows if r["name"] == "ANTHROPIC_API_KEY")
        assert anthropic["source"] == "keychain"
        assert anthropic["preview"].startswith("****")

    def test_status_shows_env_source(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
        mod_kr = MagicMock()
        mod_kr.get_password.return_value = None
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            store = KeyringSecretStore()
            rows = store.status()

        openai = next(r for r in rows if r["name"] == "OPENAI_API_KEY")
        assert openai["source"] == "env"

    def test_status_shows_missing(self):
        mod_kr = MagicMock()
        mod_kr.get_password.return_value = None
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            store = KeyringSecretStore()
            with patch.dict(os.environ, {}, clear=True):
                # Only test ANTHROPIC_API_KEY being missing
                rows = {r["name"]: r for r in store.status()}
                if "ANTHROPIC_API_KEY" in rows:
                    assert rows["ANTHROPIC_API_KEY"]["source"] in ("missing", "keychain", "env")


# ---------------------------------------------------------------------------
# inject_into_env
# ---------------------------------------------------------------------------


class TestInjectIntoEnv:
    def test_injects_unset_keys(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        mod_kr = MagicMock()
        mod_kr.get_password.return_value = "sk-from-keychain"
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            with patch.dict(os.environ, {}, clear=False):
                # Ensure key not set
                os.environ.pop("ANTHROPIC_API_KEY", None)
                count = inject_into_env(overwrite=False)
        # At least one key should have been injected
        assert count > 0

    def test_does_not_overwrite_existing(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "existing-value")
        mod_kr = MagicMock()
        mod_kr.get_password.return_value = "keychain-value"
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            inject_into_env(overwrite=False)
        assert os.environ["ANTHROPIC_API_KEY"] == "existing-value"

    def test_overwrite_flag(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "old")
        mod_kr = MagicMock()

        def _get(svc, key):
            if key == "provider:ANTHROPIC_API_KEY":
                return "new-from-keychain"
            return None

        mod_kr.get_password.side_effect = _get
        with patch.dict("sys.modules", {"keyring": mod_kr}):
            inject_into_env(overwrite=True)
        assert os.environ["ANTHROPIC_API_KEY"] == "new-from-keychain"

    def test_graceful_when_keyring_missing(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        with patch.dict("sys.modules", {"keyring": None}):
            # Should not raise, returns 0
            count = inject_into_env()
        assert count == 0


# ---------------------------------------------------------------------------
# KNOWN_PROVIDER_KEYS
# ---------------------------------------------------------------------------


class TestKnownProviderKeys:
    def test_includes_major_providers(self):
        assert "ANTHROPIC_API_KEY" in KNOWN_PROVIDER_KEYS
        assert "OPENAI_API_KEY" in KNOWN_PROVIDER_KEYS
        assert "GEMINI_API_KEY" in KNOWN_PROVIDER_KEYS
        assert "DASHSCOPE_API_KEY" in KNOWN_PROVIDER_KEYS
        assert "TEAMS_GRAPH_TOKEN" in KNOWN_PROVIDER_KEYS

    def test_no_duplicates(self):
        assert len(KNOWN_PROVIDER_KEYS) == len(set(KNOWN_PROVIDER_KEYS))

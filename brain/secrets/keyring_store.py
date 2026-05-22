"""OS keychain backend for SecondBrain provider secrets.

Design:
  - Service name: ``"secondbrain"``
  - Key format:   ``"provider:{key_name}"``  (e.g. ``"provider:ANTHROPIC_API_KEY"``)
  - Index file:   ``~/.config/secondbrain/keyring_index.json``
    (plaintext list of stored key names so ``list_keys()`` doesn't need to
    enumerate the system keychain)

The index is written atomically via ``atomic_write_json`` so it is crash-safe.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_SERVICE = "secondbrain"
_KEY_PREFIX = "provider:"
_INDEX_PATH = Path.home() / ".config" / "secondbrain" / "keyring_index.json"

# Well-known provider environment variable names — used for ``sb keys status``
KNOWN_PROVIDER_KEYS: list[str] = [
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "HUGGINGFACE_API_KEY",
    "HF_TOKEN",
    "GROQ_API_KEY",
    "MISTRAL_API_KEY",
    "DASHSCOPE_API_KEY",
    "COHERE_API_KEY",
    "TEAMS_GRAPH_TOKEN",
]


class KeyringUnavailableError(RuntimeError):
    """Raised when no working keyring backend is available."""


def _keyring_key(name: str) -> str:
    """Build the keychain account/username string for *name*."""
    return _KEY_PREFIX + name


def _load_index() -> list[str]:
    """Return the list of stored key names from the index file."""
    try:
        if _INDEX_PATH.exists():
            data = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(k) for k in data]
    except Exception as exc:
        logger.debug("keyring: could not read index: %s", exc)
    return []


def _save_index(keys: list[str]) -> None:
    """Persist *keys* to the index file atomically."""
    from brain.utils.atomic_write import atomic_write_json

    try:
        atomic_write_json(_INDEX_PATH, sorted(set(keys)), mode=0o600)
    except Exception as exc:
        logger.warning("keyring: could not save index: %s", exc)


class KeyringSecretStore:
    """Read/write provider API keys from the OS keychain.

    Gracefully degrades when the keyring backend is unavailable:
    - ``get()`` returns ``None``
    - ``set()`` / ``delete()`` raise ``KeyringUnavailableError``

    Usage::

        store = KeyringSecretStore()
        if store.available():
            store.set("ANTHROPIC_API_KEY", "sk-ant-...")
            key = store.get("ANTHROPIC_API_KEY")
    """

    def available(self) -> bool:
        """Return True if the keyring backend can store and retrieve values."""
        try:
            import keyring as _kr

            # Attempt a dummy round-trip to verify the backend works
            _kr.set_password(_SERVICE, "__sb_probe__", "1")
            val = _kr.get_password(_SERVICE, "__sb_probe__")
            _kr.delete_password(_SERVICE, "__sb_probe__")
            return val == "1"
        except Exception:
            return False

    def set(self, name: str, value: str) -> None:
        """Store *value* under *name* in the OS keychain.

        Also updates the index file so ``list_keys()`` can enumerate stored names.

        Raises:
            KeyringUnavailableError: The system keyring is not accessible.
        """
        try:
            import keyring as _kr
        except ImportError as exc:
            raise KeyringUnavailableError(
                "keyring library not installed. Run: pip install keyring"
            ) from exc

        try:
            _kr.set_password(_SERVICE, _keyring_key(name), value)
        except Exception as exc:
            raise KeyringUnavailableError(f"keyring backend unavailable: {exc}") from exc

        # Update index
        keys = _load_index()
        if name not in keys:
            keys.append(name)
            _save_index(keys)
        logger.debug("keyring: stored %s", name)

    def get(self, name: str) -> Optional[str]:
        """Retrieve *name* from the OS keychain. Returns ``None`` if not stored."""
        try:
            import keyring as _kr
        except ImportError:
            return None

        try:
            return _kr.get_password(_SERVICE, _keyring_key(name))
        except Exception as exc:
            logger.debug("keyring: get %s failed: %s", name, exc)
            return None

    def delete(self, name: str) -> None:
        """Remove *name* from the OS keychain and the index.

        Raises:
            KeyringUnavailableError: The system keyring is not accessible.
        """
        try:
            import keyring as _kr
        except ImportError as exc:
            raise KeyringUnavailableError(
                "keyring library not installed. Run: pip install keyring"
            ) from exc

        try:
            _kr.delete_password(_SERVICE, _keyring_key(name))
        except Exception as exc:
            # PasswordDeleteError / PasswordNotFoundError mean the key didn't exist — no-op.
            # Identified by class name so we don't need to import the errors submodule.
            cls_name = type(exc).__name__
            if "PasswordDeleteError" not in cls_name and "NotFound" not in cls_name:
                raise KeyringUnavailableError(f"keyring backend unavailable: {exc}") from exc

        # Remove from index
        keys = [k for k in _load_index() if k != name]
        _save_index(keys)
        logger.debug("keyring: deleted %s", name)

    def list_keys(self) -> list[str]:
        """Return the names of all keys stored via SecondBrain (from index)."""
        return _load_index()

    def status(self) -> list[dict[str, str]]:
        """Return status for all well-known provider keys.

        Each entry has ``name``, ``source`` (``"keychain"``, ``"env"``, or
        ``"missing"``), and a masked ``preview`` of the value.
        """
        rows = []
        for name in KNOWN_PROVIDER_KEYS:
            kr_val = self.get(name)
            env_val = os.environ.get(name)
            if kr_val:
                rows.append(
                    {
                        "name": name,
                        "source": "keychain",
                        "preview": _mask(kr_val),
                    }
                )
            elif env_val:
                rows.append(
                    {
                        "name": name,
                        "source": "env",
                        "preview": _mask(env_val),
                    }
                )
            else:
                rows.append({"name": name, "source": "missing", "preview": "—"})
        return rows


def _mask(value: str, show: int = 4) -> str:
    """Return a masked string showing only the last *show* characters."""
    if not value:
        return "—"
    if len(value) <= show:
        return "****"
    return "****" + value[-show:]


# ---------------------------------------------------------------------------
# Module-level convenience functions
# ---------------------------------------------------------------------------

_store = KeyringSecretStore()


def get_secret(name: str) -> Optional[str]:
    """Retrieve *name* from the OS keychain. Returns ``None`` if not found."""
    return _store.get(name)


def set_secret(name: str, value: str) -> None:
    """Store *value* under *name* in the OS keychain."""
    _store.set(name, value)


def delete_secret(name: str) -> None:
    """Remove *name* from the OS keychain."""
    _store.delete(name)


def list_secret_keys() -> list[str]:
    """Return names of all keys stored via SecondBrain."""
    return _store.list_keys()


def inject_into_env(*, overwrite: bool = False) -> int:
    """Load keychain secrets into ``os.environ`` for keys not already set.

    This is called at CLI startup so provider API keys stored in the keychain
    are available to all sub-systems without requiring a ``.env`` file.

    Args:
        overwrite: If True, overwrite existing env vars with keychain values.

    Returns:
        Number of keys injected.
    """
    injected = 0
    for name in KNOWN_PROVIDER_KEYS:
        if not overwrite and os.environ.get(name):
            continue  # already set
        val = get_secret(name)
        if val:
            os.environ[name] = val
            injected += 1
            logger.debug("keyring: injected %s into env", name)
    return injected

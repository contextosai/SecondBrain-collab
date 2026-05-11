"""Secrets management — OS keychain integration for SecondBrain.

Provider API keys are sensitive credentials.  Storing them in plaintext ``.env``
files is convenient but leaves them readable by any process with filesystem
access.  This module stores and retrieves secrets from the OS keychain:

  - macOS  → Keychain via Security framework
  - Linux  → Secret Service (libsecret / GNOME Keyring)
  - Windows → Windows Credential Manager

Fallback: if the keyring backend is unavailable (e.g. headless CI), operations
degrade gracefully — ``get()`` returns ``None``, ``set()`` raises
``KeyringUnavailableError`` so the caller can warn rather than crash.

The module also maintains a plaintext *index* of stored key names
(``~/.config/secondbrain/keyring_index.json``) so ``list_keys()`` works without
querying the keychain for every possible name.

Usage::

    from brain.secrets import KeyringSecretStore

    store = KeyringSecretStore()
    store.set("ANTHROPIC_API_KEY", "sk-ant-...")
    val = store.get("ANTHROPIC_API_KEY")   # returns None if not stored
    store.delete("ANTHROPIC_API_KEY")
    print(store.list_keys())               # ["ANTHROPIC_API_KEY"]
"""

from brain.secrets.keyring_store import (
    KeyringSecretStore,
    KeyringUnavailableError,
    delete_secret,
    get_secret,
    inject_into_env,
    list_secret_keys,
    set_secret,
)

__all__ = [
    "KeyringSecretStore",
    "KeyringUnavailableError",
    "get_secret",
    "set_secret",
    "delete_secret",
    "list_secret_keys",
    "inject_into_env",
]

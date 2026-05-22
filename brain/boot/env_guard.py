"""Environment variable guard — fast-fail checks for required provider keys."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from brain.config import get_config_path, get_vault_dir

# Mapping from provider name -> required env var (None = no key needed)
_PROVIDER_ENV: dict[str, str | None] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GOOGLE_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "huggingface": "HF_TOKEN",
    "hf": "HF_TOKEN",
    "ollama": None,
    "local": None,
}

_PLACEHOLDER_PREFIXES = ("sk-placeholder",)
_PLACEHOLDER_SUBSTRINGS = ("your-key", "INSERT", "REPLACE", "TODO")
_PLACEHOLDER_EXACT = {"xxx"}


def _is_placeholder(value: str) -> bool:
    """Return True if the value looks like an unfilled placeholder."""
    for prefix in _PLACEHOLDER_PREFIXES:
        if value.startswith(prefix):
            return True
    for sub in _PLACEHOLDER_SUBSTRINGS:
        if sub in value:
            return True
    if value in _PLACEHOLDER_EXACT:
        return True
    return False


@dataclass(frozen=True)
class EnvVarCheck:
    name: str
    present: bool
    placeholder: bool
    provider: str

    @property
    def ok(self) -> bool:
        return self.present and not self.placeholder


@dataclass(frozen=True)
class EnvGuardResult:
    checks: tuple[EnvVarCheck, ...]
    vault_ok: bool
    vault_path: Path
    config_ok: bool
    config_path: Path

    @property
    def all_ok(self) -> bool:
        return all(c.ok for c in self.checks) and self.vault_ok and self.config_ok

    @property
    def missing(self) -> list[EnvVarCheck]:
        return [c for c in self.checks if not c.present and not c.placeholder]

    @property
    def placeholders(self) -> list[EnvVarCheck]:
        return [c for c in self.checks if c.placeholder]


def check_required_env(settings=None) -> EnvGuardResult:
    """Probe env vars for all configured providers + vault + config."""
    # Determine which providers to check
    providers_to_check: list[str] = []

    if settings is None:
        try:
            from brain.config import get_settings as _get_settings

            settings = _get_settings()
        except Exception:
            settings = None

    if settings is not None:
        try:
            providers_to_check = list(settings.resilience.providers)
        except Exception:
            pass

    if not providers_to_check:
        # Fall back to checking all known providers from env
        providers_to_check = list(_PROVIDER_ENV.keys())

    checks: list[EnvVarCheck] = []
    seen_vars: set[str] = set()

    for provider in providers_to_check:
        provider_lc = provider.strip().lower()
        env_var = _PROVIDER_ENV.get(provider_lc)
        if env_var is None:
            # No key required for this provider (ollama, local)
            checks.append(
                EnvVarCheck(
                    name=f"(no key required for {provider_lc})",
                    present=True,
                    placeholder=False,
                    provider=provider_lc,
                )
            )
            continue
        if env_var in seen_vars:
            continue
        seen_vars.add(env_var)
        value = os.environ.get(env_var, "")
        present = bool(value)
        placeholder = present and _is_placeholder(value)
        checks.append(
            EnvVarCheck(
                name=env_var,
                present=present,
                placeholder=placeholder,
                provider=provider_lc,
            )
        )

    # Vault check
    vault_path = get_vault_dir()
    vault_ok = vault_path.exists()

    # Config check
    config_path = get_config_path()
    config_ok = config_path.exists()

    return EnvGuardResult(
        checks=tuple(checks),
        vault_ok=vault_ok,
        vault_path=vault_path,
        config_ok=config_ok,
        config_path=config_path,
    )

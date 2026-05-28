"""Process-singleton catalog of :class:`ProviderInfo` entries.

The kernel ships a hand-authored built-in catalog at
``contracts/model_providers.builtin.toml``. At import time it is
parsed into :class:`ProviderInfo` records and cached on a
:class:`ProviderRegistry` singleton. Users can overlay extra entries
from ``~/.secondbrain/model_providers.toml`` to add new providers,
override pricing, or tune retry policy without editing the source.

Lookup is the one operation hot paths perform — every adapter call
that wants a max_tokens default, every cost estimate, every
curator sweep policy decision. The registry is therefore a flat
dict and not a streaming reader.

TOML schema (documented in
``contracts/model_providers.builtin.toml``)::

    [provider.anthropic]
    display_name = "Anthropic"
    base_url = "https://api.anthropic.com"
    env_key = "ANTHROPIC_API_KEY"
    wire_api = "messages"
    auth_kind = "api_key"
    default_model = "claude-opus-4-7"

    [provider.anthropic.retry]
    request_max_retries = 5
    stream_idle_timeout_ms = 300000

    [provider.anthropic.models.claude-opus-4-7]
    family = "opus"
    max_context_window = 1000000
    max_output_tokens = 32000
    cost_per_1m_input_tokens = 5.0
    cost_per_1m_cached_input_tokens = 0.5
    cost_per_1m_output_tokens = 25.0
    aliases = ["opus", "claude-opus-4-7[1m]"]

    [provider.anthropic.models.claude-opus-4-7.capabilities]
    vision = true
    thinking = true
    prompt_caching = true
    structured_output = true

The loader is strict about unknown top-level keys (typo guard) but
permissive about unknown capability keys (forward-compat — a newer
:class:`ModelCapabilities` field added downstream shouldn't break
older overlays).
"""

from __future__ import annotations

import logging
import threading
import tomllib
from dataclasses import fields
from pathlib import Path
from typing import Any, Mapping

from brain.kernel.profile_home import current_kernel_home
from brain.kernel.provider_info import (
    ModelCapabilities,
    ModelInfo,
    ProviderInfo,
    ProviderRetryPolicy,
)

logger = logging.getLogger(__name__)


__all__ = [
    "BUILTIN_CATALOG_PATH",
    "ProviderRegistry",
    "ProviderRegistryError",
    "USER_OVERLAY_FILENAME",
    "get_default_registry",
    "load_provider_info_from_toml",
    "reset_default_registry",
]


BUILTIN_CATALOG_PATH = (
    Path(__file__).resolve().parents[2] / "contracts" / "model_providers.builtin.toml"
)
"""Repo-root path to the built-in catalog. Resolved relative to this
file so the catalog ships with the package and is testable without
installing."""


USER_OVERLAY_FILENAME = "model_providers.toml"
"""Filename of the user overlay under :class:`KernelHome.root`."""


_PROVIDER_INFO_FIELDS = {f.name for f in fields(ProviderInfo)}
_RETRY_FIELDS = {f.name for f in fields(ProviderRetryPolicy)}
_MODEL_FIELDS = {f.name for f in fields(ModelInfo)}
_CAPABILITY_FIELDS = {f.name for f in fields(ModelCapabilities)}


class ProviderRegistryError(ValueError):
    """Raised on hard catalog errors — schema, validation, conflicts."""


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def _parse_capabilities(data: Mapping[str, Any], *, provider: str, model: str) -> ModelCapabilities:
    if not isinstance(data, Mapping):
        raise ProviderRegistryError(
            f"provider {provider!r} model {model!r}: capabilities must be a table"
        )
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        if key not in _CAPABILITY_FIELDS:
            # Forward-compat: log + skip rather than fail.
            logger.debug(
                "provider_registry: ignoring unknown capability %r on %s/%s",
                key,
                provider,
                model,
            )
            continue
        if not isinstance(value, bool):
            raise ProviderRegistryError(
                f"provider {provider!r} model {model!r}: capability "
                f"{key!r} must be bool, got {type(value).__name__}"
            )
        kwargs[key] = value
    return ModelCapabilities(**kwargs)


def _parse_model(model_id: str, data: Mapping[str, Any], *, provider: str) -> ModelInfo:
    if not isinstance(data, Mapping):
        raise ProviderRegistryError(f"provider {provider!r}: model {model_id!r} must be a table")
    kwargs: dict[str, Any] = {"id": model_id}
    for key, value in data.items():
        if key == "capabilities":
            kwargs["capabilities"] = _parse_capabilities(value, provider=provider, model=model_id)
            continue
        if key == "aliases":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ProviderRegistryError(
                    f"provider {provider!r} model {model_id!r}: aliases must be a list[str]"
                )
            kwargs["aliases"] = tuple(value)
            continue
        if key == "id":
            # Allow but verify — keys are canonical, id must match if given.
            if value != model_id:
                raise ProviderRegistryError(
                    f"provider {provider!r}: model table key {model_id!r} "
                    f"disagrees with id {value!r}"
                )
            continue
        if key not in _MODEL_FIELDS:
            raise ProviderRegistryError(
                f"provider {provider!r} model {model_id!r}: unknown field {key!r}"
            )
        kwargs[key] = value
    return ModelInfo(**kwargs)


def _parse_retry(data: Mapping[str, Any], *, provider: str) -> ProviderRetryPolicy:
    if not isinstance(data, Mapping):
        raise ProviderRegistryError(f"provider {provider!r}: retry must be a table")
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        if key not in _RETRY_FIELDS:
            raise ProviderRegistryError(f"provider {provider!r}: unknown retry field {key!r}")
        kwargs[key] = value
    return ProviderRetryPolicy(**kwargs)


def _parse_provider(name: str, data: Mapping[str, Any]) -> ProviderInfo:
    if not isinstance(data, Mapping):
        raise ProviderRegistryError(f"provider {name!r}: top-level value must be a table")

    kwargs: dict[str, Any] = {"name": name}
    for key, value in data.items():
        if key == "models":
            if not isinstance(value, Mapping):
                raise ProviderRegistryError(f"provider {name!r}: models must be a table")
            kwargs["models"] = {
                mid: _parse_model(mid, mdata, provider=name) for mid, mdata in value.items()
            }
            continue
        if key == "retry":
            kwargs["retry"] = _parse_retry(value, provider=name)
            continue
        if key == "name":
            if value != name:
                raise ProviderRegistryError(
                    f"provider table key {name!r} disagrees with name field {value!r}"
                )
            continue
        if key not in _PROVIDER_INFO_FIELDS:
            raise ProviderRegistryError(f"provider {name!r}: unknown field {key!r}")
        kwargs[key] = value
    return ProviderInfo(**kwargs)


def load_provider_info_from_toml(path: str | Path) -> dict[str, ProviderInfo]:
    """Parse *path* and return ``{name: ProviderInfo}``.

    Raises :class:`ProviderRegistryError` on schema mismatches. The
    file's top-level table must be ``[provider.<name>] …``; any other
    top-level key is rejected so typos surface immediately.
    """

    path = Path(path)
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    if not isinstance(raw, dict):
        raise ProviderRegistryError(f"{path}: top-level must be a TOML table")
    providers_section = raw.get("provider")
    if providers_section is None:
        # Empty overlays are legal.
        unexpected = sorted(k for k in raw if k != "provider")
        if unexpected:
            raise ProviderRegistryError(
                f"{path}: unexpected top-level keys {unexpected!r} "
                "(expected `[provider.<name>]` sections only)"
            )
        return {}
    if not isinstance(providers_section, Mapping):
        raise ProviderRegistryError(f"{path}: `provider` must be a table")
    unexpected = sorted(k for k in raw if k != "provider")
    if unexpected:
        raise ProviderRegistryError(
            f"{path}: unexpected top-level keys {unexpected!r} alongside `provider`"
        )

    out: dict[str, ProviderInfo] = {}
    for name, body in providers_section.items():
        key = str(name).strip().lower()
        if not key:
            raise ProviderRegistryError(f"{path}: provider name must be non-empty")
        info = _parse_provider(key, body)
        out[key] = info
    return out


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class ProviderRegistry:
    """Lookup catalog: provider name → :class:`ProviderInfo`.

    Thread-safe for concurrent reads and writes; writes are
    serialised via an internal lock.

    Construction is empty by default — call
    :meth:`load_builtin` to populate the shipped catalog, then
    :meth:`overlay_from_toml` to layer user TOML on top.
    :func:`get_default_registry` does both for you.
    """

    def __init__(self) -> None:
        self._providers: dict[str, ProviderInfo] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def register(self, info: ProviderInfo) -> None:
        """Insert or replace a :class:`ProviderInfo`.

        Validates first via :meth:`ProviderInfo.validate` and raises
        :class:`ProviderRegistryError` if there are hard errors (missing
        default model, inverted cache cost, etc.). Warning-only entries
        (missing env var) are logged at info level instead of raising
        — operators run the catalog without keys set all the time.
        """

        issues = info.validate()
        hard = [i for i in issues if "no env_key" not in i]
        if hard:
            raise ProviderRegistryError(
                f"refusing to register provider {info.name!r}: " + "; ".join(hard)
            )
        soft = [i for i in issues if i not in hard]
        if soft:
            for issue in soft:
                logger.info("provider_registry: %s", issue)
        with self._lock:
            self._providers[info.name.lower()] = info

    def register_many(self, infos: dict[str, ProviderInfo]) -> int:
        """Insert every entry in *infos*. Returns count registered."""
        count = 0
        for info in infos.values():
            self.register(info)
            count += 1
        return count

    def remove(self, name: str) -> bool:
        """Drop *name* from the catalog. Returns True if present."""
        with self._lock:
            return self._providers.pop(name.strip().lower(), None) is not None

    def clear(self) -> None:
        """Drop every entry — intended for tests."""
        with self._lock:
            self._providers.clear()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    def load_builtin(self, *, path: Path | str | None = None) -> int:
        """Load the built-in catalog. Returns count registered.

        ``path`` overrides :data:`BUILTIN_CATALOG_PATH` — handy for
        tests. The file is considered required: a missing built-in
        catalog raises :class:`ProviderRegistryError` because the
        kernel would otherwise have no provider info at all.
        """

        chosen = Path(path) if path is not None else BUILTIN_CATALOG_PATH
        if not chosen.exists():
            raise ProviderRegistryError(f"built-in provider catalog not found at {chosen}")
        infos = load_provider_info_from_toml(chosen)
        return self.register_many(infos)

    def overlay_from_toml(self, path: str | Path) -> int:
        """Layer extra entries from *path* on top of existing ones.

        Returns the number of providers loaded. Missing files are a
        no-op (returns 0) so user-overlay paths can be probed
        unconditionally.
        """

        target = Path(path)
        if not target.exists():
            return 0
        infos = load_provider_info_from_toml(target)
        return self.register_many(infos)

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def get(self, name: str) -> ProviderInfo | None:
        """Return the :class:`ProviderInfo` for *name* or ``None``."""
        if not name:
            return None
        key = name.strip().lower()
        if not key:
            return None
        with self._lock:
            return self._providers.get(key)

    def list_providers(self) -> list[str]:
        """Provider names in stable (sorted) order."""
        with self._lock:
            return sorted(self._providers.keys())

    def resolve_model(self, name: str, model_id: str) -> tuple[ProviderInfo, ModelInfo] | None:
        """Look up ``(provider_info, model_info)`` for the pair.

        Returns ``None`` when the provider isn't catalogued *or* when
        the provider has no matching model id/alias. Callers can
        distinguish ``provider unknown`` from ``model unknown`` by
        calling :meth:`get` first if they care.
        """

        provider = self.get(name)
        if provider is None:
            return None
        model = provider.get_model(model_id)
        if model is None:
            return None
        return provider, model


# ---------------------------------------------------------------------------
# Default registry (singleton)
# ---------------------------------------------------------------------------


_default_lock = threading.Lock()
_default_registry: ProviderRegistry | None = None


def get_default_registry() -> ProviderRegistry:
    """Return the process-wide :class:`ProviderRegistry`.

    First call loads the built-in catalog and overlays
    ``<KernelHome.root>/model_providers.toml`` when present.
    Subsequent calls return the same instance — register more entries
    via :meth:`ProviderRegistry.register` if you need to extend it
    after first use.

    Built-in load failures raise; user-overlay failures are *logged*
    and ignored so a typo in the user file doesn't break the kernel.
    """

    global _default_registry
    with _default_lock:
        if _default_registry is not None:
            return _default_registry
        registry = ProviderRegistry()
        registry.load_builtin()
        try:
            home = current_kernel_home()
            overlay = home.root / USER_OVERLAY_FILENAME
            if overlay.exists():
                count = registry.overlay_from_toml(overlay)
                logger.info(
                    "provider_registry: loaded %d overlay providers from %s",
                    count,
                    overlay,
                )
        except (ProviderRegistryError, OSError, tomllib.TOMLDecodeError) as exc:
            logger.warning(
                "provider_registry: ignoring user overlay (%s): %s",
                type(exc).__name__,
                exc,
            )
        _default_registry = registry
        return registry


def reset_default_registry() -> None:
    """Drop the cached singleton so the next call to
    :func:`get_default_registry` rebuilds it. Intended for tests."""

    global _default_registry
    with _default_lock:
        _default_registry = None

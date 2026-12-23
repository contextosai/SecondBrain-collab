"""ModelRouter — tier-based provider selection wrapping ProviderChain.

Tiers:
  FAST      → extraction / classification / critique  (haiku-class)
  DEEP      → planning / reasoning                    (sonnet/opus-class)
  FALLBACK  → offline / dev                           (LocalEchoProvider)

Config via ``~/.config/secondbrain/config.toml`` ``[model_router]`` section.
Without it, the provider the user set as their default serves both tiers. The
tiers above apply when the user has set neither.
"""

from __future__ import annotations

import logging
from enum import Enum
from pathlib import Path
from typing import Any

from brain.config import get_settings

from . import LocalEchoProvider, make_provider_chain
from .base import LLMProvider
from .model_profiles import (
    ModelProfileDecision,
    ModelProfileRequirement,
    best_local_model_profile,
    rank_model_profiles,
)
from .provider_registry import provider_names, self_model_provider_names

logger = logging.getLogger(__name__)

_CONFIG_PATH = Path.home() / ".config" / "secondbrain" / "config.toml"

_DEFAULTS: dict[str, dict[str, Any]] = {
    "fast": {
        "providers": ["anthropic", "openai", "local"],
        "model": "claude-haiku-4-5-20251001",
    },
    "deep": {
        "providers": ["anthropic", "openai", "local"],
        "model": "claude-sonnet-4-6",
    },
}


class ModelTier(str, Enum):
    FAST = "fast"
    DEEP = "deep"
    FALLBACK = "fallback"


def _load_toml_section(section: str) -> dict[str, Any]:
    if not _CONFIG_PATH.exists():
        return {}
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ImportError:
            return {}
    try:
        data = tomllib.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
        return data.get(section, {})
    except Exception as exc:  # noqa: BLE001
        logger.debug("ModelRouter: could not read config: %s", exc)
        return {}


_KNOWN_PROVIDERS: frozenset[str] = frozenset(provider_names())

# These providers manage their own model selection (env vars / local defaults).
# When used as an override, passing the tier's cloud model name is wrong —
# pass None instead so the provider uses its own default.
_SELF_MODEL_PROVIDERS: frozenset[str] = frozenset(self_model_provider_names())


class ModelRouter:
    """Select LLMProvider based on tier.

    Usage::

        router = ModelRouter()
        provider = router.for_planning()     # DEEP
        provider = router.for_extraction()   # FAST
        provider = router.for_critique()     # FAST

        # Override backend while keeping tier model selection:
        router = ModelRouter(override_provider="openai")
        provider = router.for_planning()   # DEEP model, OpenAI backend
        provider = router.for_critique()   # FAST model, OpenAI backend
    """

    def __init__(
        self, override_provider: str | None = None, override_model: str | None = None
    ) -> None:
        self._cfg: dict[str, Any] | None = None
        self._override_model = override_model
        if override_provider is not None and override_provider not in _KNOWN_PROVIDERS:
            raise ValueError(
                f"Unknown provider {override_provider!r}. Valid options: {sorted(_KNOWN_PROVIDERS)}"
            )
        self._override_provider = override_provider

    def for_planning(self) -> LLMProvider:
        return self.route(ModelTier.DEEP)

    def for_extraction(self) -> LLMProvider:
        return self.route(ModelTier.FAST)

    def for_critique(self) -> LLMProvider:
        return self.route(ModelTier.FAST)

    def for_critique_deep(self) -> LLMProvider:
        """DEEP-tier critique — use for complex plans where richer reasoning matters."""
        return self.route(ModelTier.DEEP)

    def for_task(
        self,
        *,
        task_type: str = "general",
        estimated_context_tokens: int = 0,
        requires_tools: bool = False,
        reasoning_depth: str | None = None,
        latency_sensitive: bool = False,
    ) -> LLMProvider:
        settings = get_settings()
        policy = settings.model_routing
        depth = (reasoning_depth or policy.default_reasoning_depth).lower()
        tier = ModelTier.DEEP

        if depth == "low":
            tier = ModelTier.FAST
        if (
            latency_sensitive
            and policy.prefer_fast_for_latency_sensitive
            and estimated_context_tokens <= policy.cheap_tier_max_context_tokens
        ):
            tier = ModelTier.FAST
        if (
            task_type in {"classify", "extract", "summarize"}
            and estimated_context_tokens <= policy.cheap_tier_max_context_tokens
        ):
            tier = ModelTier.FAST
        if requires_tools and policy.prefer_deep_when_tools_required:
            tier = ModelTier.DEEP
        if estimated_context_tokens > policy.cheap_tier_max_context_tokens:
            tier = ModelTier.DEEP

        logger.info(
            "ModelRouter: task route task_type=%s context=%s requires_tools=%s depth=%s latency_sensitive=%s tier=%s",  # noqa: E501
            task_type,
            estimated_context_tokens,
            requires_tools,
            depth,
            latency_sensitive,
            tier.value,
        )
        return self.route(tier)

    def local_profile_decisions(
        self,
        *,
        estimated_context_tokens: int = 0,
        requires_tools: bool = False,
        allow_cpu: bool = True,
    ) -> list[ModelProfileDecision]:
        """Return hardware-aware local model decisions without changing routing."""

        settings = get_settings()
        requirement = ModelProfileRequirement(
            require_local=True,
            min_context_tokens=estimated_context_tokens,
            requires_tools=requires_tools,
            allow_cpu=allow_cpu,
            preferred_profile_id=settings.model_routing.preferred_local_profile,
        )
        return rank_model_profiles(requirement=requirement)

    def best_local_profile(
        self,
        *,
        estimated_context_tokens: int = 0,
        requires_tools: bool = False,
        allow_cpu: bool = True,
    ) -> ModelProfileDecision | None:
        """Return the highest-scoring local model profile for this host."""

        settings = get_settings()
        requirement = ModelProfileRequirement(
            require_local=True,
            min_context_tokens=estimated_context_tokens,
            requires_tools=requires_tools,
            allow_cpu=allow_cpu,
            preferred_profile_id=settings.model_routing.preferred_local_profile,
        )
        return best_local_model_profile(requirement=requirement)

    def for_private_task(
        self,
        *,
        task_type: str = "general",
        estimated_context_tokens: int = 0,
        requires_tools: bool = False,
        reasoning_depth: str | None = None,
        latency_sensitive: bool = False,
        allow_cpu: bool = True,
        allow_cloud_fallback: bool = False,
    ) -> LLMProvider:
        """Route privacy-sensitive work to a hardware-fit local profile first."""

        decision = self.best_local_profile(
            estimated_context_tokens=estimated_context_tokens,
            requires_tools=requires_tools,
            allow_cpu=allow_cpu,
        )
        if decision is not None and decision.profile.provider != "local":
            try:
                logger.info(
                    "ModelRouter: private task route profile=%s status=%s score=%s",
                    decision.profile.profile_id,
                    decision.status,
                    decision.score,
                )
                return make_provider_chain(
                    [decision.profile.provider],
                    model=decision.profile.model,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "ModelRouter: failed to build local profile provider %s (%s)",
                    decision.profile.profile_id,
                    exc,
                )

        if allow_cloud_fallback:
            return self.for_task(
                task_type=task_type,
                estimated_context_tokens=estimated_context_tokens,
                requires_tools=requires_tools,
                reasoning_depth=reasoning_depth,
                latency_sensitive=latency_sensitive,
            )
        return LocalEchoProvider()

    def route(self, tier: ModelTier) -> LLMProvider:
        if tier == ModelTier.FALLBACK:
            return LocalEchoProvider()
        cfg = self._get_config()
        tier_key = tier.value
        defaults = _DEFAULTS[tier_key]
        chosen = self._chosen_provider()
        if self._override_provider is not None:
            provider_names: list[str] = [self._override_provider]
            # Local providers manage their own model selection via env vars /
            # built-in defaults.  Passing a cloud tier model name to them
            # (e.g. "claude-sonnet-4-6" → Ollama) causes a 404.  Pass the model
            # the user set for that provider, or None for its own default.
            if self._override_provider in _SELF_MODEL_PROVIDERS:
                same = chosen is not None and chosen[0] == self._override_provider
                model: str | None = chosen[1] if same else None
            else:
                model = cfg.get(f"{tier_key}_model", defaults["model"])
        elif chosen is not None and f"{tier_key}_providers" not in cfg:
            provider_names = [chosen[0]]
            # The tier models are Claude models, which only Anthropic serves.
            tier_model = defaults["model"] if chosen[0] == "anthropic" else chosen[1]
            model = cfg.get(f"{tier_key}_model", tier_model)
        else:
            provider_names = cfg.get(f"{tier_key}_providers", defaults["providers"])
            model = cfg.get(f"{tier_key}_model", defaults["model"])
        if self._override_model:
            model = self._override_model
        try:
            return make_provider_chain(provider_names, model=model)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "ModelRouter: failed to build %s chain (%s) — falling back to local", tier_key, exc
            )
            return LocalEchoProvider()

    @staticmethod
    def _chosen_provider() -> tuple[str, str | None] | None:
        """Return the user's default provider and model, or None if they set none."""
        chat = get_settings().chat
        if "default_provider" not in chat.model_fields_set:
            return None
        name = str(chat.default_provider or "").strip().lower()
        return (name, chat.default_model) if name in _KNOWN_PROVIDERS else None

    def _get_config(self) -> dict[str, Any]:
        if self._cfg is None:
            self._cfg = _load_toml_section("model_router")
        return self._cfg

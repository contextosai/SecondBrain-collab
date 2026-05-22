"""Hardware-aware local model profiles for deterministic routing decisions."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal

from brain.runtime.hardware import HardwareSnapshot, detect_hardware_snapshot

ProfileLocality = Literal["local", "remote"]
ProfileFitStatus = Literal["fit", "degraded", "unavailable"]
ContextPolicy = Literal["fixed", "ollama-vram"]

_GIB = 1024**3


def gib(value: float) -> int:
    """Return *value* GiB as bytes."""

    return int(value * _GIB)


@dataclass(frozen=True)
class ModelProfile:
    """Static model metadata used for local fit checks.

    Values are conservative runtime envelopes rather than benchmark claims. They
    intentionally keep model choice explainable without probing a live daemon or
    importing heavyweight ML libraries.
    """

    profile_id: str
    provider: str
    model: str
    backend: str
    locality: ProfileLocality
    parameter_count_b: float | None = None
    quantization: str = "unknown"
    weight_format: str = "unknown"
    context_tokens: int = 4096
    context_policy: ContextPolicy = "fixed"
    min_ram_bytes: int | None = None
    recommended_ram_bytes: int | None = None
    min_vram_bytes: int | None = None
    recommended_vram_bytes: int | None = None
    supports_native_tool_calling: bool = False
    supports_streaming: bool = True
    notes: tuple[str, ...] = field(default_factory=tuple)
    source: str = "builtin"

    @property
    def is_local(self) -> bool:
        return self.locality == "local"

    def to_dict(self) -> dict[str, object]:
        return {
            "profile_id": self.profile_id,
            "provider": self.provider,
            "model": self.model,
            "backend": self.backend,
            "locality": self.locality,
            "parameter_count_b": self.parameter_count_b,
            "quantization": self.quantization,
            "weight_format": self.weight_format,
            "context_tokens": self.context_tokens,
            "context_policy": self.context_policy,
            "min_ram_bytes": self.min_ram_bytes,
            "recommended_ram_bytes": self.recommended_ram_bytes,
            "min_vram_bytes": self.min_vram_bytes,
            "recommended_vram_bytes": self.recommended_vram_bytes,
            "supports_native_tool_calling": self.supports_native_tool_calling,
            "supports_streaming": self.supports_streaming,
            "notes": list(self.notes),
            "source": self.source,
        }


@dataclass(frozen=True)
class ModelProfileRequirement:
    """Routing requirement for selecting a model profile."""

    require_local: bool = True
    min_context_tokens: int = 0
    requires_tools: bool = False
    prefer_native_tool_calling: bool = True
    allow_cpu: bool = True
    preferred_profile_id: str | None = None


@dataclass(frozen=True)
class ModelProfileDecision:
    """Scored decision for one model profile on one hardware snapshot."""

    profile: ModelProfile
    status: ProfileFitStatus
    score: int
    effective_context_tokens: int
    reasons: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def available(self) -> bool:
        return self.status != "unavailable"

    def to_dict(self) -> dict[str, object]:
        return {
            "profile": self.profile.to_dict(),
            "status": self.status,
            "score": self.score,
            "effective_context_tokens": self.effective_context_tokens,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
        }


def builtin_model_profiles() -> tuple[ModelProfile, ...]:
    """Return SecondBrain's built-in local model profiles."""

    return (
        ModelProfile(
            profile_id="ollama-gemma3-4b-q4",
            provider="ollama",
            model="gemma3:4b",
            backend="ollama",
            locality="local",
            parameter_count_b=4,
            quantization="q4-managed",
            weight_format="gguf",
            context_policy="ollama-vram",
            min_ram_bytes=gib(6),
            recommended_ram_bytes=gib(8),
            min_vram_bytes=gib(4),
            recommended_vram_bytes=gib(6),
            supports_native_tool_calling=False,
            notes=("small local drafting/extraction profile",),
        ),
        ModelProfile(
            profile_id="ollama-llama3.1-8b-q4",
            provider="ollama",
            model="llama3.1:8b",
            backend="ollama",
            locality="local",
            parameter_count_b=8,
            quantization="q4-managed",
            weight_format="gguf",
            context_policy="ollama-vram",
            min_ram_bytes=gib(8),
            recommended_ram_bytes=gib(12),
            min_vram_bytes=gib(6),
            recommended_vram_bytes=gib(8),
            supports_native_tool_calling=True,
            notes=("general local agent profile with native tool calls",),
        ),
        ModelProfile(
            profile_id="ollama-qwen3.5-9b-q4",
            provider="ollama",
            model="qwen3.5:9b",
            backend="ollama",
            locality="local",
            parameter_count_b=9,
            quantization="q4-managed",
            weight_format="gguf",
            context_policy="ollama-vram",
            min_ram_bytes=gib(10),
            recommended_ram_bytes=gib(16),
            min_vram_bytes=gib(8),
            recommended_vram_bytes=gib(12),
            supports_native_tool_calling=True,
            notes=("default local reasoning profile with native tool calls",),
        ),
        ModelProfile(
            profile_id="ollama-mistral-nemo-12b-q4",
            provider="ollama",
            model="mistral-nemo:12b",
            backend="ollama",
            locality="local",
            parameter_count_b=12,
            quantization="q4-managed",
            weight_format="gguf",
            context_policy="ollama-vram",
            min_ram_bytes=gib(14),
            recommended_ram_bytes=gib(20),
            min_vram_bytes=gib(10),
            recommended_vram_bytes=gib(16),
            supports_native_tool_calling=True,
            notes=("larger local planning profile",),
        ),
        ModelProfile(
            profile_id="huggingface-qwen2.5-7b-fp16",
            provider="huggingface",
            model="Qwen/Qwen2.5-7B-Instruct",
            backend="transformers",
            locality="local",
            parameter_count_b=7,
            quantization="fp16/bf16",
            weight_format="safetensors",
            context_tokens=32768,
            min_ram_bytes=gib(16),
            recommended_ram_bytes=gib(24),
            min_vram_bytes=gib(14),
            recommended_vram_bytes=gib(18),
            supports_native_tool_calling=False,
            notes=("local transformers fallback; tool calls are flattened into text",),
        ),
        ModelProfile(
            profile_id="local-echo-dev",
            provider="local",
            model="local-echo",
            backend="dev",
            locality="local",
            context_tokens=4096,
            min_ram_bytes=0,
            recommended_ram_bytes=0,
            supports_native_tool_calling=False,
            supports_streaming=False,
            notes=("development-only fallback; not a reasoning model",),
        ),
    )


def configured_model_profiles(settings: object | None = None) -> tuple[ModelProfile, ...]:
    """Return built-in profiles merged with configured profile overrides."""

    profiles = {profile.profile_id: profile for profile in builtin_model_profiles()}
    for item in _configured_profile_rows(settings):
        profile = model_profile_from_settings(item)
        profiles[profile.profile_id] = profile
    return tuple(profiles.values())


def model_profile_from_settings(item: object) -> ModelProfile:
    """Build a :class:`ModelProfile` from config or mapping-like data."""

    profile_id = str(_read_attr(item, "profile_id", "")).strip()
    provider = str(_read_attr(item, "provider", "")).strip()
    model = str(_read_attr(item, "model", "")).strip()
    if not profile_id:
        raise ValueError("local model profile requires profile_id")
    if not provider:
        raise ValueError(f"local model profile {profile_id!r} requires provider")
    if not model:
        raise ValueError(f"local model profile {profile_id!r} requires model")

    backend = str(_read_attr(item, "backend", "") or provider).strip()
    notes = _read_attr(item, "notes", ()) or ()
    return ModelProfile(
        profile_id=profile_id,
        provider=provider,
        model=model,
        backend=backend,
        locality=_read_attr(item, "locality", "local"),
        parameter_count_b=_read_attr(item, "parameter_count_b", None),
        quantization=str(_read_attr(item, "quantization", "unknown")),
        weight_format=str(_read_attr(item, "weight_format", "unknown")),
        context_tokens=int(_read_attr(item, "context_tokens", 4096)),
        context_policy=_read_attr(item, "context_policy", "fixed"),
        min_ram_bytes=_gib_attr(item, "min_ram_gib"),
        recommended_ram_bytes=_gib_attr(item, "recommended_ram_gib"),
        min_vram_bytes=_gib_attr(item, "min_vram_gib"),
        recommended_vram_bytes=_gib_attr(item, "recommended_vram_gib"),
        supports_native_tool_calling=bool(_read_attr(item, "supports_native_tool_calling", False)),
        supports_streaming=bool(_read_attr(item, "supports_streaming", True)),
        notes=tuple(str(note) for note in notes),
        source="config",
    )


def evaluate_model_profile(
    profile: ModelProfile,
    hardware: HardwareSnapshot | None = None,
    requirement: ModelProfileRequirement | None = None,
) -> ModelProfileDecision:
    """Evaluate whether *profile* is a good fit for *hardware*."""

    snapshot = hardware or detect_hardware_snapshot()
    req = requirement or ModelProfileRequirement()
    reasons: list[str] = []
    warnings: list[str] = []
    score = 100
    unavailable = False
    degraded = False
    effective_context = _effective_context_tokens(profile, snapshot)

    if req.require_local and not profile.is_local:
        unavailable = True
        reasons.append("remote profile rejected because local execution is required")

    if req.min_context_tokens and effective_context < req.min_context_tokens:
        unavailable = True
        reasons.append(
            f"context {effective_context} below required {req.min_context_tokens} tokens"
        )

    if req.requires_tools and not profile.supports_native_tool_calling:
        if req.prefer_native_tool_calling:
            unavailable = True
            reasons.append("native tool calling is required but the profile does not support it")
        else:
            degraded = True
            score -= 20
            warnings.append("tool calls will be flattened or mediated outside the model")

    if profile.profile_id == "local-echo-dev":
        degraded = True
        score -= 70
        warnings.append("local echo is a deterministic development fallback, not an LLM")

    total_ram = snapshot.total_ram_bytes
    if profile.min_ram_bytes is not None and total_ram is not None:
        if total_ram < profile.min_ram_bytes:
            unavailable = True
            reasons.append(
                "host RAM below minimum "
                f"({total_ram // _GIB} GiB < {profile.min_ram_bytes // _GIB} GiB)"
            )
        elif (
            profile.recommended_ram_bytes is not None and total_ram < profile.recommended_ram_bytes
        ):
            degraded = True
            score -= 10
            warnings.append(
                "host RAM below recommended "
                f"({total_ram // _GIB} GiB < {profile.recommended_ram_bytes // _GIB} GiB)"
            )
    elif profile.min_ram_bytes:
        degraded = True
        score -= 5
        warnings.append("host RAM is unknown")

    effective_vram = snapshot.effective_vram_bytes()
    if profile.min_vram_bytes:
        if effective_vram is None:
            if not req.allow_cpu:
                unavailable = True
                reasons.append("no accelerator memory detected and CPU fallback is disabled")
            else:
                degraded = True
                score -= 25
                warnings.append("no accelerator memory detected; CPU fallback may be slow")
        elif effective_vram < profile.min_vram_bytes:
            if snapshot.unified_memory and req.allow_cpu:
                degraded = True
                score -= 20
                warnings.append(
                    "unified memory below minimum VRAM envelope; local execution may spill to CPU"
                )
            else:
                unavailable = True
                reasons.append(
                    "accelerator memory below minimum "
                    f"({effective_vram // _GIB} GiB < {profile.min_vram_bytes // _GIB} GiB)"
                )
        elif (
            profile.recommended_vram_bytes is not None
            and effective_vram < profile.recommended_vram_bytes
        ):
            degraded = True
            score -= 10
            warnings.append(
                "accelerator memory below recommended "
                f"({effective_vram // _GIB} GiB < {profile.recommended_vram_bytes // _GIB} GiB)"
            )

    score = max(0, min(score, 100))
    status: ProfileFitStatus
    if unavailable:
        status = "unavailable"
        score = min(score, 10)
    elif degraded:
        status = "degraded"
        score = min(score, 89)
    else:
        status = "fit"

    if not reasons:
        reasons.append("profile satisfies deterministic hardware and routing requirements")

    return ModelProfileDecision(
        profile=profile,
        status=status,
        score=score,
        effective_context_tokens=effective_context,
        reasons=tuple(reasons),
        warnings=tuple(warnings),
    )


def rank_model_profiles(
    profiles: tuple[ModelProfile, ...] | None = None,
    hardware: HardwareSnapshot | None = None,
    requirement: ModelProfileRequirement | None = None,
) -> list[ModelProfileDecision]:
    """Return profile decisions ordered by availability and score."""

    snapshot = hardware or detect_hardware_snapshot()
    decisions = [
        evaluate_model_profile(profile, snapshot, requirement)
        for profile in (profiles or configured_model_profiles())
    ]
    return sorted(
        decisions,
        key=lambda item: (
            item.status == "unavailable",
            item.profile.profile_id != (requirement.preferred_profile_id if requirement else None),
            -item.score,
            item.profile.provider != "ollama",
            item.profile.parameter_count_b or 0,
            item.profile.profile_id,
        ),
    )


def best_local_model_profile(
    profiles: tuple[ModelProfile, ...] | None = None,
    hardware: HardwareSnapshot | None = None,
    requirement: ModelProfileRequirement | None = None,
) -> ModelProfileDecision | None:
    """Return the best available local profile for *requirement*."""

    for decision in rank_model_profiles(profiles, hardware, requirement):
        if decision.available and decision.profile.is_local:
            return decision
    return None


def _effective_context_tokens(profile: ModelProfile, hardware: HardwareSnapshot) -> int:
    if profile.context_policy != "ollama-vram":
        return profile.context_tokens

    configured = _context_override()
    if configured is not None:
        return configured

    vram = hardware.effective_vram_bytes()
    if vram is None or vram < gib(24):
        return 4096
    if vram < gib(48):
        return 32768
    return 256000


def _context_override() -> int | None:
    raw = os.environ.get("OLLAMA_CONTEXT_LENGTH") or os.environ.get("SB_OLLAMA_CONTEXT_LENGTH")
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def _configured_profile_rows(settings: object | None = None) -> tuple[object, ...]:
    if settings is None:
        try:
            from brain.config import get_settings

            settings = get_settings()
        except Exception:
            return ()
    models = getattr(settings, "models", None)
    return tuple(getattr(models, "local_profiles", ()) or ())


def _read_attr(item: object, name: str, default: object) -> object:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _gib_attr(item: object, name: str) -> int | None:
    value = _read_attr(item, name, None)
    if value is None:
        return None
    return gib(float(value))


__all__ = [
    "ModelProfile",
    "ModelProfileDecision",
    "ModelProfileRequirement",
    "ProfileFitStatus",
    "builtin_model_profiles",
    "best_local_model_profile",
    "configured_model_profiles",
    "evaluate_model_profile",
    "gib",
    "model_profile_from_settings",
    "rank_model_profiles",
]

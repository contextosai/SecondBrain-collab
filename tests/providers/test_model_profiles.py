"""Tests for hardware-aware local model profile scoring."""

from __future__ import annotations

from types import SimpleNamespace

from brain.config_types_runtime import LocalModelProfileSettings
from brain.providers.model_profiles import (
    ModelProfileRequirement,
    builtin_model_profiles,
    configured_model_profiles,
    evaluate_model_profile,
    gib,
    model_profile_from_settings,
    rank_model_profiles,
)
from brain.runtime.hardware import AcceleratorSnapshot, HardwareSnapshot


def _hardware(*, ram_gib: int, vram_gib: int | None = None) -> HardwareSnapshot:
    accelerators = ()
    if vram_gib is not None:
        accelerators = (
            AcceleratorSnapshot(
                kind="cuda",
                name="test gpu",
                memory_bytes=gib(vram_gib),
                source="test",
            ),
        )
    return HardwareSnapshot(
        system="Linux",
        machine="x86_64",
        cpu_count=16,
        total_ram_bytes=gib(ram_gib),
        accelerators=accelerators,
    )


def _profile(profile_id: str):
    return next(item for item in builtin_model_profiles() if item.profile_id == profile_id)


def test_qwen_profile_fits_tool_work_on_24g_vram():
    decision = evaluate_model_profile(
        _profile("ollama-qwen3.5-9b-q4"),
        _hardware(ram_gib=64, vram_gib=24),
        ModelProfileRequirement(min_context_tokens=32768, requires_tools=True),
    )

    assert decision.status == "fit"
    assert decision.effective_context_tokens == 32768
    assert decision.score == 100


def test_low_vram_default_context_fails_large_context_requirement():
    decision = evaluate_model_profile(
        _profile("ollama-qwen3.5-9b-q4"),
        _hardware(ram_gib=32, vram_gib=12),
        ModelProfileRequirement(min_context_tokens=64000, requires_tools=True),
    )

    assert decision.status == "unavailable"
    assert "context 4096 below required 64000 tokens" in decision.reasons


def test_ollama_context_override_is_honored(monkeypatch):
    monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "64000")

    decision = evaluate_model_profile(
        _profile("ollama-qwen3.5-9b-q4"),
        _hardware(ram_gib=32, vram_gib=12),
        ModelProfileRequirement(min_context_tokens=64000, requires_tools=True),
    )

    assert decision.available is True
    assert decision.effective_context_tokens == 64000


def test_ollama_context_override_does_not_change_fixed_profiles(monkeypatch):
    monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "64000")

    decision = evaluate_model_profile(
        _profile("huggingface-qwen2.5-7b-fp16"),
        _hardware(ram_gib=64, vram_gib=24),
    )

    assert decision.effective_context_tokens == 32768


def test_native_tool_requirement_rejects_flattened_huggingface_profile():
    decision = evaluate_model_profile(
        _profile("huggingface-qwen2.5-7b-fp16"),
        _hardware(ram_gib=64, vram_gib=24),
        ModelProfileRequirement(requires_tools=True, prefer_native_tool_calling=True),
    )

    assert decision.status == "unavailable"
    assert "native tool calling is required" in " ".join(decision.reasons)


def test_rank_profiles_puts_available_profiles_before_unavailable():
    decisions = rank_model_profiles(
        hardware=_hardware(ram_gib=64, vram_gib=24),
        requirement=ModelProfileRequirement(min_context_tokens=32768, requires_tools=True),
    )

    assert decisions[0].available is True
    assert decisions[0].profile.provider == "ollama"
    assert decisions[-1].available is False


def test_model_profile_from_settings_converts_gib_fields():
    profile = model_profile_from_settings(
        LocalModelProfileSettings(
            profile_id="custom-q4",
            provider="ollama",
            model="custom:7b",
            backend="ollama",
            quantization="Q4_K_M",
            weight_format="gguf",
            min_ram_gib=8,
            recommended_vram_gib=12,
            supports_native_tool_calling=True,
            notes=["custom profile"],
        )
    )

    assert profile.profile_id == "custom-q4"
    assert profile.source == "config"
    assert profile.min_ram_bytes == gib(8)
    assert profile.recommended_vram_bytes == gib(12)
    assert profile.notes == ("custom profile",)


def test_configured_profiles_override_builtin_profile():
    settings = SimpleNamespace(
        models=SimpleNamespace(
            local_profiles=[
                LocalModelProfileSettings(
                    profile_id="ollama-qwen3.5-9b-q4",
                    provider="ollama",
                    model="qwen-custom:9b",
                    backend="ollama",
                    quantization="Q5_K_M",
                )
            ]
        )
    )

    profiles = configured_model_profiles(settings)
    profile = next(item for item in profiles if item.profile_id == "ollama-qwen3.5-9b-q4")

    assert profile.model == "qwen-custom:9b"
    assert profile.quantization == "Q5_K_M"
    assert profile.source == "config"


def test_preferred_profile_is_ranked_first_when_available():
    decisions = rank_model_profiles(
        profiles=builtin_model_profiles(),
        hardware=_hardware(ram_gib=64, vram_gib=24),
        requirement=ModelProfileRequirement(
            min_context_tokens=4096,
            preferred_profile_id="ollama-mistral-nemo-12b-q4",
        ),
    )

    assert decisions[0].profile.profile_id == "ollama-mistral-nemo-12b-q4"


def test_model_router_private_task_uses_best_local_profile(monkeypatch):
    from brain.providers.router import ModelRouter

    provider = object()
    calls = {}
    profile = SimpleNamespace(
        provider="ollama",
        model="llama3.1:8b",
        profile_id="test-local",
    )
    decision = SimpleNamespace(profile=profile, status="fit", score=100)

    def fake_best_local_model_profile(*, requirement):
        calls["requirement"] = requirement
        return decision

    def fake_make_provider_chain(providers, *, model):  # noqa: ANN001
        calls["providers"] = providers
        calls["model"] = model
        return provider

    monkeypatch.setattr(
        "brain.providers.router.best_local_model_profile",
        fake_best_local_model_profile,
    )
    monkeypatch.setattr("brain.providers.router.make_provider_chain", fake_make_provider_chain)

    routed = ModelRouter().for_private_task(
        estimated_context_tokens=8192,
        requires_tools=True,
        allow_cpu=False,
    )

    assert routed is provider
    assert calls["providers"] == ["ollama"]
    assert calls["model"] == "llama3.1:8b"
    assert calls["requirement"].min_context_tokens == 8192
    assert calls["requirement"].requires_tools is True
    assert calls["requirement"].allow_cpu is False

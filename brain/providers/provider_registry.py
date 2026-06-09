"""Declarative provider registry shared across runtime, CLI, and docs wiring."""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_OPENAI_MODEL = "gpt-5.5"
DEFAULT_ANTHROPIC_MODEL = "claude-opus-4-8"
DEFAULT_GEMINI_MODEL = "gemini-3.1-pro-preview"
DEFAULT_BEDROCK_MODEL = "anthropic.claude-opus-4-8"
DEFAULT_CEREBRAS_MODEL = "gpt-oss-120b"
DEFAULT_COHERE_MODEL = "command-a-03-2025"
DEFAULT_FIREWORKS_MODEL = "accounts/fireworks/models/gpt-oss-120b"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_MISTRAL_MODEL = "mistral-medium-3-5"
DEFAULT_NEBIUS_MODEL = "openai/gpt-oss-120b"
DEFAULT_OPENROUTER_MODEL = "openai/gpt-5.5"
DEFAULT_PARASAIL_MODEL = "parasail-deepseek-r1"
DEFAULT_PERPLEXITY_MODEL = "sonar-pro"
DEFAULT_QWEN_MODEL = "qwen3-coder-plus"
DEFAULT_REPLICATE_MODEL = "openai/gpt-oss-120b"
DEFAULT_VERTEX_MODEL = "gemini-3.1-pro-preview"
DEFAULT_XAI_MODEL = "grok-4.3"


@dataclass(frozen=True)
class ProviderSpec:
    """Configuration metadata for a named provider."""

    name: str
    family: str
    api_key_env: str | None = None
    model_env: str | None = None
    default_model: str | None = None
    api_base_env: str | None = None
    default_api_base: str | None = None
    api_version_env: str | None = None
    default_api_version: str | None = None
    supports_model_discovery: bool = False
    self_model_provider: bool = False
    api_key_optional: bool = False
    extra_headers: dict[str, str] = field(default_factory=dict)


_PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "openai": ProviderSpec(
        name="openai",
        family="openai",
        api_key_env="OPENAI_API_KEY",
        model_env="SB_OPENAI_MODEL",
        default_model=DEFAULT_OPENAI_MODEL,
        api_base_env="SB_OPENAI_API_BASE",
        default_api_base="https://api.openai.com",
        supports_model_discovery=True,
    ),
    "anthropic": ProviderSpec(
        name="anthropic",
        family="anthropic",
        api_key_env="ANTHROPIC_API_KEY",
        model_env="SB_ANTHROPIC_MODEL",
        default_model=DEFAULT_ANTHROPIC_MODEL,
        supports_model_discovery=True,
    ),
    "gemini": ProviderSpec(
        name="gemini",
        family="gemini",
        api_key_env="GOOGLE_API_KEY",
        model_env="SB_GEMINI_MODEL",
        default_model=DEFAULT_GEMINI_MODEL,
        supports_model_discovery=True,
    ),
    "local": ProviderSpec(
        name="local",
        family="local",
        model_env="SB_LOCAL_MODEL",
        default_model="local-echo",
        self_model_provider=True,
    ),
    "huggingface": ProviderSpec(
        name="huggingface",
        family="huggingface",
        model_env="SB_HF_MODEL",
        self_model_provider=True,
    ),
    "hf": ProviderSpec(
        name="hf",
        family="huggingface",
        model_env="SB_HF_MODEL",
        self_model_provider=True,
    ),
    "ollama": ProviderSpec(
        name="ollama",
        family="ollama",
        model_env="SB_OLLAMA_MODEL",
        default_model="qwen3.5:9b",
        api_base_env="SB_OLLAMA_HOST",
        default_api_base="http://localhost:11434",
        supports_model_discovery=True,
        self_model_provider=True,
        api_key_optional=True,
    ),
    "azure": ProviderSpec(
        name="azure",
        family="azure_openai",
        api_key_env="AZURE_API_KEY",
        model_env="SB_AZURE_MODEL",
        api_base_env="SB_AZURE_API_BASE",
        api_version_env="SB_AZURE_API_VERSION",
        default_api_version="2024-10-21",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "bedrock": ProviderSpec(
        name="bedrock",
        family="bedrock",
        model_env="SB_BEDROCK_MODEL",
        default_model=DEFAULT_BEDROCK_MODEL,
        self_model_provider=True,
        api_key_optional=True,
    ),
    "cerebras": ProviderSpec(
        name="cerebras",
        family="openai_compatible",
        api_key_env="CEREBRAS_API_KEY",
        model_env="SB_CEREBRAS_MODEL",
        default_model=DEFAULT_CEREBRAS_MODEL,
        api_base_env="SB_CEREBRAS_API_BASE",
        default_api_base="https://api.cerebras.ai",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "cohere": ProviderSpec(
        name="cohere",
        family="cohere",
        api_key_env="COHERE_API_KEY",
        model_env="SB_COHERE_MODEL",
        default_model=DEFAULT_COHERE_MODEL,
        api_base_env="SB_COHERE_API_BASE",
        default_api_base="https://api.cohere.ai",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "fireworks": ProviderSpec(
        name="fireworks",
        family="openai_compatible",
        api_key_env="FIREWORKS_API_KEY",
        model_env="SB_FIREWORKS_MODEL",
        default_model=DEFAULT_FIREWORKS_MODEL,
        api_base_env="SB_FIREWORKS_API_BASE",
        default_api_base="https://api.fireworks.ai/inference",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "groq": ProviderSpec(
        name="groq",
        family="openai_compatible",
        api_key_env="GROQ_API_KEY",
        model_env="SB_GROQ_MODEL",
        default_model=DEFAULT_GROQ_MODEL,
        api_base_env="SB_GROQ_API_BASE",
        default_api_base="https://api.groq.com/openai",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "mistral": ProviderSpec(
        name="mistral",
        family="openai_compatible",
        api_key_env="MISTRAL_API_KEY",
        model_env="SB_MISTRAL_MODEL",
        default_model=DEFAULT_MISTRAL_MODEL,
        api_base_env="SB_MISTRAL_API_BASE",
        default_api_base="https://api.mistral.ai",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "nebius": ProviderSpec(
        name="nebius",
        family="openai_compatible",
        api_key_env="NEBIUS_API_KEY",
        model_env="SB_NEBIUS_MODEL",
        default_model=DEFAULT_NEBIUS_MODEL,
        api_base_env="SB_NEBIUS_API_BASE",
        default_api_base="https://api.tokenfactory.nebius.com",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "openrouter": ProviderSpec(
        name="openrouter",
        family="openai_compatible",
        api_key_env="OPENROUTER_API_KEY",
        model_env="SB_OPENROUTER_MODEL",
        default_model=DEFAULT_OPENROUTER_MODEL,
        api_base_env="SB_OPENROUTER_API_BASE",
        default_api_base="https://openrouter.ai/api",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "parasail": ProviderSpec(
        name="parasail",
        family="openai_compatible",
        api_key_env="PARASAIL_API_KEY",
        model_env="SB_PARASAIL_MODEL",
        default_model=DEFAULT_PARASAIL_MODEL,
        api_base_env="SB_PARASAIL_API_BASE",
        default_api_base="https://api.parasail.io",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "perplexity": ProviderSpec(
        name="perplexity",
        family="openai_compatible",
        api_key_env="PERPLEXITY_API_KEY",
        model_env="SB_PERPLEXITY_MODEL",
        default_model=DEFAULT_PERPLEXITY_MODEL,
        api_base_env="SB_PERPLEXITY_API_BASE",
        default_api_base="https://api.perplexity.ai",
        supports_model_discovery=False,
        self_model_provider=True,
    ),
    "qwen": ProviderSpec(
        name="qwen",
        family="openai_compatible",
        api_key_env="DASHSCOPE_API_KEY",
        model_env="SB_QWEN_MODEL",
        default_model=DEFAULT_QWEN_MODEL,
        api_base_env="SB_QWEN_API_BASE",
        default_api_base="https://dashscope-intl.aliyuncs.com/compatible-mode",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
    "replicate": ProviderSpec(
        name="replicate",
        family="replicate",
        api_key_env="REPLICATE_API_TOKEN",
        model_env="SB_REPLICATE_MODEL",
        default_model=DEFAULT_REPLICATE_MODEL,
        api_base_env="SB_REPLICATE_API_BASE",
        default_api_base="https://api.replicate.com",
        supports_model_discovery=False,
        self_model_provider=True,
    ),
    "sgl": ProviderSpec(
        name="sgl",
        family="openai_compatible",
        api_key_env="SGL_API_KEY",
        model_env="SB_SGL_MODEL",
        api_base_env="SB_SGL_API_BASE",
        supports_model_discovery=True,
        self_model_provider=True,
        api_key_optional=True,
    ),
    "vertex": ProviderSpec(
        name="vertex",
        family="vertex_openai",
        model_env="SB_VERTEX_MODEL",
        default_model=DEFAULT_VERTEX_MODEL,
        api_base_env="SB_VERTEX_API_BASE",
        supports_model_discovery=False,
        self_model_provider=True,
        api_key_optional=True,
    ),
    "vllm": ProviderSpec(
        name="vllm",
        family="openai_compatible",
        api_key_env="VLLM_API_KEY",
        model_env="SB_VLLM_MODEL",
        api_base_env="SB_VLLM_API_BASE",
        supports_model_discovery=True,
        self_model_provider=True,
        api_key_optional=True,
    ),
    "xai": ProviderSpec(
        name="xai",
        family="openai_compatible",
        api_key_env="XAI_API_KEY",
        model_env="SB_XAI_MODEL",
        default_model=DEFAULT_XAI_MODEL,
        api_base_env="SB_XAI_API_BASE",
        default_api_base="https://api.x.ai",
        supports_model_discovery=True,
        self_model_provider=True,
    ),
}


def get_provider_spec(name: str) -> ProviderSpec | None:
    return _PROVIDER_SPECS.get(str(name or "").strip().lower())


def provider_specs() -> dict[str, ProviderSpec]:
    return dict(_PROVIDER_SPECS)


def provider_names() -> list[str]:
    return sorted(_PROVIDER_SPECS)


def self_model_provider_names() -> set[str]:
    return {name for name, spec in _PROVIDER_SPECS.items() if spec.self_model_provider}


def chat_provider_names() -> list[str]:
    """Return providers exposed in chat/runtime surfaces."""
    return [name for name in provider_names() if name not in {"hf"}]

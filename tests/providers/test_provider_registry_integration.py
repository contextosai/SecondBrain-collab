"""Regression coverage for expanded provider registry wiring."""

from __future__ import annotations

import email.message
import io
import json
import urllib.error

import pytest

from brain.errors import RateLimitError
from brain.providers import make_provider
from brain.providers.model_catalog import list_provider_models
from brain.providers.openai_compatible import OpenAICompatibleProvider
from brain.providers.provider_registry import get_provider_spec
from brain.providers.setup_hints import provider_requirement_status
from brain.runtime.provider_diagnostics import build_provider_capability

pytestmark = [pytest.mark.slow]


def test_provider_registry_defaults_to_current_high_capability_models():
    expected = {
        "openai": "gpt-5.5",
        "anthropic": "claude-opus-4-7",
        "gemini": "gemini-3.1-pro-preview",
        "bedrock": "anthropic.claude-opus-4-7",
        "cerebras": "gpt-oss-120b",
        "cohere": "command-a-03-2025",
        "fireworks": "accounts/fireworks/models/gpt-oss-120b",
        "groq": "openai/gpt-oss-120b",
        "mistral": "mistral-medium-3-5",
        "nebius": "openai/gpt-oss-120b",
        "openrouter": "openai/gpt-5.5",
        "parasail": "parasail-deepseek-r1",
        "perplexity": "sonar-pro",
        "qwen": "qwen3-coder-plus",
        "replicate": "openai/gpt-oss-120b",
        "vertex": "gemini-3.1-pro-preview",
        "xai": "grok-4.3",
    }

    for provider, model in expected.items():
        spec = get_provider_spec(provider)
        assert spec is not None
        assert spec.default_model == model


def test_provider_diagnostics_report_current_default_context_limits(monkeypatch):
    for env_name in (
        "SB_OPENAI_MODEL",
        "SB_ANTHROPIC_MODEL",
        "SB_GEMINI_MODEL",
        "SB_GROQ_MODEL",
        "SB_PERPLEXITY_MODEL",
        "SB_QWEN_MODEL",
        "SB_VERTEX_MODEL",
    ):
        monkeypatch.delenv(env_name, raising=False)

    expected = {
        "openai": ("gpt-5.5", 1_050_000),
        "anthropic": ("claude-opus-4-7", 1_000_000),
        "gemini": ("gemini-3.1-pro-preview", 1_048_576),
        "groq": ("openai/gpt-oss-120b", 131_072),
        "perplexity": ("sonar-pro", 200_000),
        "qwen": ("qwen3-coder-plus", 1_000_000),
        "vertex": ("gemini-3.1-pro-preview", 1_048_576),
    }

    for provider, (model, input_tokens) in expected.items():
        row = build_provider_capability(provider)
        assert row is not None
        assert row["default_model"] == model
        assert row["limits"]["input_tokens"] == input_tokens
        assert row["capabilities"]["context_window"] == "supported"


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __iter__(self):
        return iter(())

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        _ = (exc_type, exc, tb)
        return False


def test_make_provider_supports_groq_chat_backend(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://api.groq.com/openai/v1/chat/completions"
        payload = {
            "choices": [
                {
                    "message": {
                        "content": "Need a fast answer.",
                        "tool_calls": [
                            {
                                "id": "call_123",
                                "type": "function",
                                "function": {
                                    "name": "lookup",
                                    "arguments": '{"topic":"routing"}',
                                },
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7},
        }
        return _FakeHTTPResponse(payload)

    monkeypatch.setattr("brain.providers.openai_compatible.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("groq", "llama-3.3-70b-versatile")
    result = provider.generate(
        messages=[{"role": "user", "content": "route this"}],
        tools=[
            {
                "type": "function",
                "name": "lookup",
                "description": "lookup",
                "parameters": {"type": "object", "properties": {"topic": {"type": "string"}}},
            }
        ],
    )

    assert result.text == "Need a fast answer."
    assert result.tool_calls[0].name == "lookup"
    assert result.tool_calls[0].arguments["topic"] == "routing"


def test_openai_compatible_provider_extracts_cache_usage_and_normalized_cost(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://openrouter.ai/api/v1/chat/completions"
        return _FakeHTTPResponse(
            {
                "choices": [{"message": {"content": "OpenRouter okay."}}],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 25},
                },
            }
        )

    monkeypatch.setattr("brain.providers.openai_compatible.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("openrouter", "openai/gpt-5-mini")
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.text == "OpenRouter okay."
    assert result.cache_read_tokens == 25
    assert result.usage_available is True
    assert result.cost_usd > 0.0


def test_openai_compatible_rate_limit_accepts_date_retry_after():
    spec = get_provider_spec("groq")
    assert spec is not None
    provider = OpenAICompatibleProvider(spec, model="llama-3.3-70b-versatile")
    headers = email.message.Message()
    headers["retry-after"] = "Wed, 21 Oct 2015 07:28:00 GMT"
    error = urllib.error.HTTPError(
        url="https://api.groq.com/openai/v1/chat/completions",
        code=429,
        msg="Too Many Requests",
        hdrs=headers,
        fp=io.BytesIO(b'{"error":{"message":"slow down"}}'),
    )

    with pytest.raises(RateLimitError) as exc_info:
        provider._raise_http_error(error)

    assert exc_info.value.provider == "groq"
    assert exc_info.value.retry_after == 0.0
    assert "slow down" in str(exc_info.value)


def test_openai_compatible_rate_limit_preserves_numeric_retry_after():
    spec = get_provider_spec("groq")
    assert spec is not None
    provider = OpenAICompatibleProvider(spec, model="llama-3.3-70b-versatile")
    headers = email.message.Message()
    headers["retry-after"] = "12.5"
    error = urllib.error.HTTPError(
        url="https://api.groq.com/openai/v1/chat/completions",
        code=429,
        msg="Too Many Requests",
        hdrs=headers,
        fp=io.BytesIO(b'{"error":"rate limited"}'),
    )

    with pytest.raises(RateLimitError) as exc_info:
        provider._raise_http_error(error)

    assert exc_info.value.retry_after == 12.5


def test_make_provider_supports_azure_deployment_url(monkeypatch):
    monkeypatch.setenv("AZURE_API_KEY", "azure-test")
    monkeypatch.setenv("SB_AZURE_API_BASE", "https://example.openai.azure.com")
    monkeypatch.setenv("SB_AZURE_API_VERSION", "2024-10-21")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert "openai/deployments/gpt-4o-prod/chat/completions" in req.full_url
        assert "api-version=2024-10-21" in req.full_url
        assert req.headers["Api-key"] == "azure-test"
        return _FakeHTTPResponse({"choices": [{"message": {"content": "Azure okay."}}]})

    monkeypatch.setattr("brain.providers.openai_compatible.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("azure", "gpt-4o-prod")
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.text == "Azure okay."


def test_list_provider_models_supports_openrouter(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://openrouter.ai/api/v1/models"
        return _FakeHTTPResponse(
            {
                "data": [
                    {"id": "openai/gpt-4o-mini"},
                    {"id": "anthropic/claude-3.7-sonnet"},
                ]
            }
        )

    monkeypatch.setattr("brain.providers.model_catalog.urllib.request.urlopen", _fake_urlopen)

    catalog = list_provider_models("openrouter")

    assert catalog.error is None
    assert catalog.models == ["anthropic/claude-3.7-sonnet", "openai/gpt-4o-mini"]


def test_make_provider_supports_qwen_coder_backend(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == (
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"
        )
        payload = {
            "choices": [{"message": {"content": "Qwen Coder okay."}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
        return _FakeHTTPResponse(payload)

    monkeypatch.setattr("brain.providers.openai_compatible.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("qwen", None)
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.text == "Qwen Coder okay."
    assert result.input_tokens == 10
    assert result.output_tokens == 5


def test_qwen_accepts_official_openai_compatible_v1_base(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope-test")
    monkeypatch.setenv("SB_QWEN_API_BASE", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == (
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"
        )
        return _FakeHTTPResponse({"choices": [{"message": {"content": "Qwen base okay."}}]})

    monkeypatch.setattr("brain.providers.openai_compatible.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("qwen", "qwen-coder")
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.text == "Qwen base okay."


def test_list_provider_models_supports_qwen(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope-test")
    monkeypatch.setenv("SB_QWEN_API_BASE", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/models"
        return _FakeHTTPResponse(
            {
                "data": [
                    {"id": "qwen3-coder-plus"},
                    {"id": "qwen3-coder-next"},
                    {"id": "qwen-omni-turbo"},
                ]
            }
        )

    monkeypatch.setattr("brain.providers.model_catalog.urllib.request.urlopen", _fake_urlopen)

    catalog = list_provider_models("qwen")

    assert catalog.error is None
    assert catalog.models == ["qwen-omni-turbo", "qwen3-coder-next", "qwen3-coder-plus"]


def test_list_provider_models_falls_back_to_env_for_perplexity(monkeypatch):
    monkeypatch.setenv("SB_PERPLEXITY_MODEL", "sonar-pro")

    catalog = list_provider_models("perplexity")

    assert catalog.error is None
    assert catalog.source == "env"
    assert catalog.models == ["sonar-pro"]


def test_provider_requirement_status_accepts_vertex_project(monkeypatch):
    monkeypatch.setenv("SB_VERTEX_PROJECT", "demo-project")

    ready, detail = provider_requirement_status("vertex")

    assert ready is True
    assert detail == "vertex"


def test_make_provider_supports_cohere_chat_backend(monkeypatch):
    monkeypatch.setenv("COHERE_API_KEY", "co-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://api.cohere.ai/v2/chat"
        assert req.headers["Authorization"] == "Bearer co-test"
        return _FakeHTTPResponse(
            {
                "message": {
                    "content": [{"type": "text", "text": "Cohere okay."}],
                    "tool_calls": [
                        {
                            "id": "call_cohere",
                            "function": {
                                "name": "search",
                                "arguments": '{"q":"routing"}',
                            },
                        }
                    ],
                },
                "usage": {"tokens": {"input_tokens": 9, "output_tokens": 4}},
            }
        )

    monkeypatch.setattr("brain.providers.cohere_chat.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("cohere", "command-r-plus")
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.text == "Cohere okay."
    assert result.tool_calls[0].name == "search"
    assert result.tool_calls[0].arguments["q"] == "routing"
    assert result.input_tokens == 9
    assert result.output_tokens == 4
    assert result.cost_usd > 0.0


def test_cohere_provider_prefers_billed_usage_for_cost(monkeypatch):
    monkeypatch.setenv("COHERE_API_KEY", "co-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        return _FakeHTTPResponse(
            {
                "message": {"content": [{"type": "text", "text": "Cohere billed."}]},
                "usage": {
                    "tokens": {"input_tokens": 100, "output_tokens": 80},
                    "billed_units": {"input_tokens": 8, "output_tokens": 3},
                },
            }
        )

    monkeypatch.setattr("brain.providers.cohere_chat.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("cohere", "command-r-plus")
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.input_tokens == 8
    assert result.output_tokens == 3
    assert result.cost_usd > 0.0


def test_list_provider_models_supports_cohere(monkeypatch):
    monkeypatch.setenv("COHERE_API_KEY", "co-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://api.cohere.ai/v1/models"
        return _FakeHTTPResponse(
            {
                "models": [
                    {"name": "command-r-plus"},
                    {"name": "command-a-03-2025"},
                ]
            }
        )

    monkeypatch.setattr("brain.providers.model_catalog.urllib.request.urlopen", _fake_urlopen)

    catalog = list_provider_models("cohere")

    assert catalog.error is None
    assert catalog.models == ["command-a-03-2025", "command-r-plus"]


def test_list_provider_models_filters_non_chat_xai_models(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://api.x.ai/v1/models"
        return _FakeHTTPResponse(
            {
                "data": [
                    {"id": "grok-3-mini"},
                    {"id": "grok-4.20-multi-agent-0309"},
                    {"id": "grok-imagine-image"},
                    {"id": "grok-imagine-video"},
                ]
            }
        )

    monkeypatch.setattr("brain.providers.model_catalog.urllib.request.urlopen", _fake_urlopen)

    catalog = list_provider_models("xai")

    assert catalog.error is None
    assert catalog.models == ["grok-3-mini"]


def test_make_provider_supports_bedrock_converse_backend(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-example")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert (
            req.full_url == "https://bedrock-runtime.us-east-1.amazonaws.com/"
            "model/anthropic.claude-3-7-sonnet-v1:0/converse"
        )
        assert req.headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
        assert req.headers["X-amz-content-sha256"]
        return _FakeHTTPResponse(
            {
                "output": {
                    "message": {
                        "content": [
                            {"text": "Bedrock okay."},
                            {
                                "toolUse": {
                                    "toolUseId": "tool_123",
                                    "name": "lookup",
                                    "input": {"topic": "aws"},
                                }
                            },
                        ]
                    }
                },
                "usage": {
                    "inputTokens": 15,
                    "outputTokens": 6,
                    "cacheReadInputTokens": 2,
                    "cacheWriteInputTokens": 1,
                },
            }
        )

    monkeypatch.setattr("brain.providers.bedrock_converse.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("bedrock", "anthropic.claude-3-7-sonnet-v1:0")
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.text == "Bedrock okay."
    assert result.tool_calls[0].name == "lookup"
    assert result.tool_calls[0].arguments["topic"] == "aws"
    assert result.cache_read_tokens == 2
    assert result.cache_creation_tokens == 1
    assert result.usage_available is True
    assert result.cost_usd > 0.0


def test_make_provider_supports_replicate_prediction_polling(monkeypatch):
    monkeypatch.setenv("REPLICATE_API_TOKEN", "rep-test")
    monkeypatch.setattr("brain.providers.replicate.time.sleep", lambda _seconds: None)

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        if req.get_method() == "POST":
            assert req.full_url == "https://api.replicate.com/v1/models/meta/llama-3-8b/predictions"
            return _FakeHTTPResponse(
                {
                    "id": "pred_123",
                    "status": "starting",
                    "urls": {"get": "https://api.replicate.com/v1/predictions/pred_123"},
                }
            )
        assert req.full_url == "https://api.replicate.com/v1/predictions/pred_123"
        return _FakeHTTPResponse(
            {
                "id": "pred_123",
                "status": "succeeded",
                "output": ["Repli", "cate"],
                "logs": "Input token count: 14\nOutput token count: 6",
            }
        )

    monkeypatch.setattr("brain.providers.replicate.urllib.request.urlopen", _fake_urlopen)

    provider = make_provider("replicate", "meta/llama-3-8b")
    result = provider.generate(messages=[{"role": "user", "content": "ping"}], tools=[])

    assert result.text == "Replicate"
    assert result.input_tokens == 14
    assert result.output_tokens == 6
    assert result.usage_available is True


def test_provider_requirement_status_requires_bedrock_credentials(monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)

    ready, detail = provider_requirement_status("bedrock")

    assert ready is False
    assert "AWS_ACCESS_KEY_ID" in detail

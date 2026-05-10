# Providers API

SecondBrain uses a shared provider interface so runtime surfaces can swap between local and cloud-backed models.

## Purpose

- keep the provider contract consistent across runtime surfaces
- support local fallback and optional failover
- centralize model/provider selection logic

## Basic Usage

```python
from brain.providers import get_provider, LocalEchoProvider

provider = LocalEchoProvider()
provider = get_provider("openai")
provider = get_provider("anthropic")
provider = get_provider("gemini")
provider = get_provider("ollama")
provider = get_provider("groq")
provider = get_provider("openrouter")
provider = get_provider("azure")
provider = get_provider("cohere")
provider = get_provider("bedrock")
provider = get_provider("replicate")
```

## Failover

```python
from brain.providers import make_provider_chain

provider = make_provider_chain(["openai", "anthropic", "local"])
```

## Environment Inputs

| Provider | Input |
| --- | --- |
| OpenAI | `OPENAI_API_KEY`, optional `SB_OPENAI_MODEL`, `SB_OPENAI_API_REGION`, `SB_OPENAI_API_BASE`, `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID`, `SB_OPENAI_MAX_RETRIES` |
| Anthropic | `ANTHROPIC_API_KEY`, optional `SB_ANTHROPIC_MODEL`, `SB_ANTHROPIC_API_BASE` |
| Gemini | `GOOGLE_API_KEY`, optional `SB_GEMINI_MODEL`, `SB_GEMINI_API_BASE` |
| Azure OpenAI | `AZURE_API_KEY`, `SB_AZURE_API_BASE`, `SB_AZURE_MODEL` |
| Bedrock | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `AWS_SESSION_TOKEN`, `SB_BEDROCK_MODEL` |
| Cohere | `COHERE_API_KEY`, optional `SB_COHERE_MODEL`, `SB_COHERE_API_BASE` |
| Groq / OpenRouter / Mistral / xAI / Cerebras / Fireworks / Nebius / Parasail / Perplexity | `<PROVIDER>_API_KEY` plus optional `SB_<PROVIDER>_MODEL` and `SB_<PROVIDER>_API_BASE` |
| Replicate | `REPLICATE_API_TOKEN`, optional `SB_REPLICATE_MODEL`, `SB_REPLICATE_API_BASE` |
| Vertex AI | ADC plus `SB_VERTEX_MODEL` or `SB_VERTEX_PROJECT` / `GOOGLE_CLOUD_PROJECT` |
| vLLM / SGLang | `SB_VLLM_API_BASE` / `SB_SGL_API_BASE` and model env vars |
| Ollama | local host/model settings |
| Local | no cloud key |

OpenAI defaults to the global API base `https://api.openai.com/v1`. Set
`SB_OPENAI_API_REGION=us` to target the US regional API base
`https://us.api.openai.com/v1`, or set `SB_OPENAI_API_BASE` for an explicit
override. If only a bare OpenAI origin is configured, SecondBrain appends `/v1`
before constructing the OpenAI SDK client. `OPENAI_BASE_URL` is accepted as a
fallback when `SB_OPENAI_API_BASE` is unset. `OPENAI_ORG_ID` and
`OPENAI_PROJECT_ID` are passed into the OpenAI SDK client when set, and
`SB_OPENAI_MAX_RETRIES` controls the SDK retry count. When `SB_OPENAI_MODEL` is
set, OpenAI model discovery includes that explicit model even if the models API
does not return it, which supports gated-access models.

## Built-in Chat Provider Names

SecondBrain now registers the following runtime provider names:

- `openai`, `anthropic`, `gemini`
- `azure`, `bedrock`, `cohere`, `groq`, `openrouter`, `mistral`, `xai`
- `cerebras`, `fireworks`, `nebius`, `parasail`, `perplexity`
- `replicate`, `vertex`, `vllm`, `sgl`
- `ollama`, `huggingface`, `local`

Use `sb models --provider <name>` to discover models where the provider exposes a models API.

## Built-in Default Models

When no explicit `--model` or `SB_<PROVIDER>_MODEL` override is set, chat
surfaces use the provider registry default. Current high-capability defaults
include:

| Provider | Default model |
| --- | --- |
| OpenAI | `gpt-5.5` |
| Anthropic | `claude-opus-4-7` |
| Gemini | `gemini-3.1-pro-preview` |
| Bedrock | `anthropic.claude-opus-4-7` |
| Cerebras | `gpt-oss-120b` |
| Cohere | `command-a-03-2025` |
| Fireworks | `accounts/fireworks/models/gpt-oss-120b` |
| Groq | `openai/gpt-oss-120b` |
| Mistral | `mistral-medium-3-5` |
| Nebius | `openai/gpt-oss-120b` |
| OpenRouter | `openai/gpt-5.5` |
| Parasail | `parasail-deepseek-r1` |
| Perplexity | `sonar-pro` |
| Replicate | `openai/gpt-oss-120b` |
| Vertex AI | `gemini-3.1-pro-preview` |
| xAI | `grok-4.3` |

Deployment-backed providers such as Azure OpenAI, vLLM, SGLang, Hugging Face,
and custom local endpoints still use deployment-specific model environment
variables because there is no single portable model ID for those endpoints.

## Quota And Usage Accounting

Provider results carry token usage, cache-read/cache-creation tokens when the
upstream API exposes them, estimated cost, and a `usage_available` flag. The
quota runtime uses the same payload across chat, serve, background sessions, and
agent runtime events.

Cost estimates come from the local provider pricing table and normalize common
router/cloud model IDs, including OpenRouter-style `openai/gpt-5.5`,
Gemini/Vertex-style `google/gemini-2.5-flash`, and Bedrock-style
`anthropic.claude-...` IDs. Unknown model prices stay at `0.0` while token
usage still counts toward token quotas.

## Modality Notes

- `elevenlabs` is supported under the voice runtime, not the generic chat provider registry.
- `runway` is not registered as a chat provider because SecondBrain does not yet expose a video-provider abstraction alongside `LLMProvider`.

## Related Docs

- [../getting-started/provider-keys.md](../getting-started/provider-keys.md)
- [../guides/chat.md](../guides/chat.md)

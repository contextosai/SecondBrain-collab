"""LLM-powered auto-builder for AgentManifest + prompt files.

Given a one-line description, AutoAgentBuilder uses an LLM to:
  1. Design a complete AgentManifest (capabilities, runtime, memory, eval).
  2. Generate production-quality prompt files (system, instructions, examples, tool_guides).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from brain.prompts import PromptStore as _PromptStore

from .models import (
    AgentManifest,
    CapabilitiesSpec,
    EvalSpec,
    IOContract,
    MemorySpec,
    PromptFilesSpec,
    PromptPackManifest,
    PromptsSpec,
    RuntimeSpec,
    ToolsSpec,
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class AutoBuildError(Exception):
    """Raised when the LLM returns an unparseable response."""

    def __init__(self, message: str, *, raw_output: str = "") -> None:
        super().__init__(message)
        self.raw_output = raw_output


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------


@dataclass
class AutoBuildResult:
    """Output from AutoAgentBuilder.expand()."""

    manifest: AgentManifest
    prompt_contents: dict[str, str]  # "prompts/system.md" → content
    prompt_pack: PromptPackManifest
    raw_llm_output: str = field(default="")


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_STORE = _PromptStore(allow_overrides=False)
_SYSTEM_PROMPT: str = _STORE.resolve("agent.autobuild.system").text or ""


def _build_prompt(description: str, name: str | None) -> tuple[str, str]:
    name_hint = f'\nAgent name hint: "{name}"' if name else ""
    rendered = _STORE.render(
        "agent.autobuild.user",
        variables={"description": description, "name_hint": name_hint},
    )
    return _SYSTEM_PROMPT, rendered.rendered_text or ""


# ---------------------------------------------------------------------------
# JSON extraction helpers
# ---------------------------------------------------------------------------


def _strip_fences(text: str) -> str:
    """Remove markdown code fences (```json ... ```)."""
    text = text.strip()
    fence_re = re.compile(r"^```(?:json)?\s*\n?([\s\S]*?)\n?```\s*$", re.MULTILINE)
    m = fence_re.search(text)
    if m:
        return m.group(1).strip()
    return text


def _extract_json(text: str) -> dict[str, Any]:
    """Parse JSON from text, with brace-extraction fallback."""
    cleaned = _strip_fences(text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # Brace extraction: find outermost { ... }
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            pass
    raise AutoBuildError(
        "LLM returned unparseable JSON",
        raw_output=text,
    )


# ---------------------------------------------------------------------------
# Manifest builder
# ---------------------------------------------------------------------------


def _build_manifest_from_parsed(parsed: dict[str, Any], description: str) -> AgentManifest:
    """Build an AgentManifest from the parsed LLM JSON with safe defaults."""
    m = parsed.get("manifest", {})
    name = str(m.get("name") or "UnnamedAgent")
    desc = str(m.get("description") or description)
    version = str(m.get("version") or "0.1.0")
    author = m.get("author") or None

    caps = m.get("capabilities") or {}
    intents = [str(i) for i in (caps.get("intents") or [])]
    tags = [str(t) for t in (caps.get("tags") or [])]
    io_raw = caps.get("io_contract") or {}
    inputs = {str(k): str(v) for k, v in (io_raw.get("inputs") or {}).items()}
    outputs = {str(k): str(v) for k, v in (io_raw.get("outputs") or {}).items()}

    rt = m.get("runtime") or {}
    model_policy = rt.get("model_policy") or []
    max_turns = int(rt.get("max_turns") or 10)
    timeout_s = int(rt.get("timeout_s") or 300)

    tools_raw = m.get("tools") or {}
    tool_allowlist = [str(t) for t in (tools_raw.get("tool_allowlist") or [])]

    mem = m.get("memory") or {}
    valid_needs = {"short_term", "episodic", "long_term"}
    mem_needs = [n for n in (mem.get("needs") or []) if n in valid_needs]
    mem_namespace = str(mem.get("namespace") or "")
    retention_raw = mem.get("retention_days")
    retention_days: int | None = int(retention_raw) if retention_raw is not None else None

    ev = m.get("eval") or {}
    golden_tests = [str(t) for t in (ev.get("golden_tests") or [])]
    smoke = [str(s) for s in (ev.get("smoke") or [])]

    return AgentManifest(
        name=name,
        description=desc,
        version=version,
        author=author,
        capabilities=CapabilitiesSpec(
            intents=intents,
            tags=tags,
            io_contract=IOContract(inputs=inputs, outputs=outputs),
        ),
        runtime=RuntimeSpec(
            model_policy=model_policy,
            max_turns=max_turns,
            timeout_s=timeout_s,
        ),
        tools=ToolsSpec(
            tool_allowlist=tool_allowlist,
        ),
        memory=MemorySpec(
            needs=mem_needs,  # type: ignore[arg-type]
            namespace=mem_namespace,
            retention_days=retention_days,
        ),
        eval=EvalSpec(
            golden_tests=golden_tests,
            smoke=smoke,
        ),
        prompts=PromptsSpec(
            files=PromptFilesSpec(
                system="prompts/system.md",
                instructions="prompts/instructions.md",
            ),
        ),
    )


def _build_prompt_contents(
    parsed: dict[str, Any],
    manifest: AgentManifest,
    description: str,
) -> dict[str, str]:
    """Build prompt_contents dict from parsed LLM JSON."""
    prompts = parsed.get("prompts") or {}
    system = str(prompts.get("system") or "").strip()
    instructions = str(prompts.get("instructions") or "").strip()
    examples = prompts.get("examples")
    tool_guides = prompts.get("tool_guides")

    # Fallbacks
    if not system:
        system = f"# {manifest.name}\n\n{description}\n\n## Supported Intents\n" + "\n".join(
            f"- {i}" for i in manifest.capabilities.intents
        )
    if not instructions:
        instructions = (
            f"# Instructions for {manifest.name}\n\n"
            "1. Identify the user's intent.\n"
            "2. Use available tools to fulfil the request.\n"
            "3. Respond clearly and concisely.\n"
        )

    contents: dict[str, str] = {
        "prompts/system.md": system,
        "prompts/instructions.md": instructions,
    }
    if examples and str(examples).strip():
        contents["prompts/examples.md"] = str(examples).strip()
    if tool_guides and str(tool_guides).strip():
        contents["prompts/tool_guides.md"] = str(tool_guides).strip()

    return contents


# ---------------------------------------------------------------------------
# Provider construction
# ---------------------------------------------------------------------------


def _build_default_provider() -> Any:
    """Build the default LLM provider from settings (same as cognitive coordinator)."""
    from brain.config import get_settings
    from brain.providers import make_provider, make_provider_chain

    settings = get_settings()
    names = list(settings.resilience.providers)
    if len(names) > 1:
        return make_provider_chain(names)
    return make_provider(names[0] if names else "local", None)


# ---------------------------------------------------------------------------
# AutoAgentBuilder
# ---------------------------------------------------------------------------


class AutoAgentBuilder:
    """LLM-powered builder that expands a description into an AgentManifest + prompts."""

    def __init__(self, provider: Any | None = None) -> None:
        self._provider = provider  # lazy-built on first use

    def _get_provider(self) -> Any:
        if self._provider is None:
            self._provider = _build_default_provider()
        return self._provider

    def expand(self, description: str, *, name: str | None = None) -> AutoBuildResult:
        """Call the LLM to expand *description* into a full AgentManifest + prompts.

        Args:
            description: One-line description of what the agent should do.
            name: Optional PascalCase name hint.

        Returns:
            AutoBuildResult with manifest, prompt_contents, prompt_pack, raw_llm_output.

        Raises:
            AutoBuildError: If the LLM response cannot be parsed.
        """
        system_prompt, user_prompt = _build_prompt(description, name)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        provider = self._get_provider()
        result = provider.generate(
            messages=messages,
            tools=[],
            tool_choice="auto",
            stream=False,
            timeout_s=120,
        )
        raw = str(getattr(result, "text", "") or "").strip()

        try:
            parsed = _extract_json(raw)
        except AutoBuildError:
            raise
        except Exception as exc:
            raise AutoBuildError(str(exc), raw_output=raw) from exc

        manifest = _build_manifest_from_parsed(parsed, description)
        prompt_contents = _build_prompt_contents(parsed, manifest, description)

        prompt_pack = PromptPackManifest(
            pack_id=manifest.prompts.pack_id,
            agent_id=manifest.id,
            version=manifest.version,
            system_path="prompts/system.md",
            instructions_path="prompts/instructions.md",
            examples_path=(
                "prompts/examples.md" if "prompts/examples.md" in prompt_contents else None
            ),
            tool_guides_path=(
                "prompts/tool_guides.md" if "prompts/tool_guides.md" in prompt_contents else None
            ),
        )

        return AutoBuildResult(
            manifest=manifest,
            prompt_contents=prompt_contents,
            prompt_pack=prompt_pack,
            raw_llm_output=raw,
        )

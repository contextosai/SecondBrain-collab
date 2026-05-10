"""LLM interface and adapters for travel-scoped Mind Evolution."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Protocol

from brain.config import get_settings
from brain.providers import make_provider, make_provider_chain


@dataclass(slots=True)
class LLMResult:
    """Normalized LLM output with optional token usage."""

    text: str
    usage_tokens_in: int | None = None
    usage_tokens_out: int | None = None


class LLM(Protocol):
    """Minimal text generation protocol for evolution search."""

    def generate(self, prompt: str, **kwargs: Any) -> LLMResult:
        """Generate text for a single prompt."""


class ProviderLLMAdapter:
    """Adapter from SecondBrain providers to travel evolution LLM protocol."""

    def __init__(self, provider: Any):
        self._provider = provider

    def generate(self, prompt: str, **kwargs: Any) -> LLMResult:
        timeout_s = int(kwargs.get("timeout_s", 60))
        result = self._provider.generate(
            messages=[{"role": "user", "content": prompt}],
            tools=[],
            timeout_s=timeout_s,
        )
        return LLMResult(
            text=str(result.text or ""),
            usage_tokens_in=int(getattr(result, "input_tokens", 0) or 0),
            usage_tokens_out=int(getattr(result, "output_tokens", 0) or 0),
        )


class ToyHeuristicLLM:
    """Deterministic in-process LLM used for demo runs and tests."""

    _N_TOP_RE = re.compile(r"exactly\\s+(\\d+)\\s+indices", re.IGNORECASE)

    def generate(self, prompt: str, **kwargs: Any) -> LLMResult:
        _ = kwargs
        if "ME_INITIAL_SOLUTION" in prompt:
            return LLMResult(
                text=json.dumps({"solution": json.dumps({"cities": ["Goa"], "total_days": 1})})
            )

        if "ME_RCC_CRITIC" in prompt:
            payload = {
                "issues": [
                    "Ensure JSON is valid.",
                    "Satisfy required cities and day constraints.",
                ],
                "fix_strategy": "Use required_cities and bounded total_days from task.",
                "draft": "",
            }
            return LLMResult(text=json.dumps(payload))

        if "ME_RESET_DIVERSE_SELECTION" in prompt:
            match = self._N_TOP_RE.search(prompt)
            n_top = int(match.group(1)) if match else 5
            return LLMResult(text=json.dumps({"indices": list(range(max(0, n_top)))}))

        if "ME_RCC_AUTHOR" in prompt:
            task = self._extract_task(prompt)
            solution = self._build_candidate_from_task(task)
            return LLMResult(text=json.dumps({"solution": json.dumps(solution)}))

        return LLMResult(text=json.dumps({"solution": "{}"}))

    def _extract_task(self, prompt: str) -> dict[str, Any]:
        marker = "Task:\n"
        start = prompt.find(marker)
        if start < 0:
            return {}
        raw = prompt[start + len(marker) :]
        # Prompt may include trailing sections after the task JSON.
        decoder = json.JSONDecoder()
        idx = raw.find("{")
        while idx >= 0 and idx < len(raw):
            try:
                obj, end = decoder.raw_decode(raw[idx:])
                if isinstance(obj, dict):
                    return obj
                idx += max(1, end)
            except json.JSONDecodeError:
                idx += 1
        return {}

    @staticmethod
    def _build_candidate_from_task(task: dict[str, Any]) -> dict[str, Any]:
        required = [
            str(city).strip() for city in task.get("required_cities", []) if str(city).strip()
        ]
        allowed = [
            str(city).strip() for city in task.get("allowed_cities", []) if str(city).strip()
        ]
        if not required and allowed:
            required = allowed[:2]
        if not required:
            required = ["Goa", "Mumbai"]

        min_cities = int(task.get("min_cities", 1) or 1)
        max_cities = int(task.get("max_cities", max(2, len(required))) or max(2, len(required)))
        cities = list(dict.fromkeys(required))
        if len(cities) < min_cities:
            for city in allowed:
                if city not in cities:
                    cities.append(city)
                if len(cities) >= min_cities:
                    break
        cities = cities[: max(1, min(max_cities, len(cities)))]

        if task.get("exact_total_days") is not None:
            total_days = int(task.get("exact_total_days") or 1)
        else:
            min_days = int(task.get("min_total_days", 1) or 1)
            max_days = int(task.get("max_total_days", max(min_days, 7)) or max(min_days, 7))
            total_days = min(max_days, max(min_days, 4))

        return {"cities": cities, "total_days": int(max(1, total_days))}


def build_default_llm() -> LLM:
    """Build a provider-backed LLM using current resilience settings."""

    settings = get_settings()
    provider_names = list(settings.resilience.providers)
    if len(provider_names) > 1:
        provider = make_provider_chain(
            provider_names,
            cooldown_seconds=settings.resilience.cooldown_seconds,
        )
    else:
        provider = make_provider(provider_names[0] if provider_names else "openai", model=None)
    return ProviderLLMAdapter(provider)

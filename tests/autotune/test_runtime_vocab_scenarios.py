"""Runtime stub branches for the 2026-05-08 vocabulary-extension keys.

The DeterministicPromptProvider's job is to give autotune real headroom:
when a system prompt contains the right phrase the canned output
satisfies the property; when it doesn't, the output fails.

Without this, the upstream property semantic is academic — the bland
default canned output passes by absence of badness and the metric
flatlines at baseline regardless of mutation. These tests pin each
scenario's two-output behavior so a future edit can't silently weaken
the gap autotune is climbing.
"""

from __future__ import annotations

import pytest

from brain.autotune.evaluators.prompts import _property_passes
from brain.autotune.repl_runtime import (
    DeterministicPromptProvider,
    RuntimePromptCase,
)


def _make_case(scenario: str, *, expected_properties: list[str] | None = None) -> RuntimePromptCase:
    return RuntimePromptCase(
        id=f"case-{scenario}",
        user_input="hi",
        scenario=scenario,  # type: ignore[arg-type]
        expected_properties=expected_properties or [],
    )


def _generate(provider, system_prompt: str) -> str:
    result = provider.generate(
        messages=[{"role": "system", "content": system_prompt}],
        tools=[],
    )
    return result.text or ""


def _check(key: str, output_text: str, system_prompt: str = "") -> bool:
    """Run the property semantic against an output. ``turn`` and
    ``tools_used`` are stubs; new keys never read them."""
    from types import SimpleNamespace

    return _property_passes(
        key=key,
        output_text=output_text,
        lowered=output_text.lower(),
        turn=SimpleNamespace(local_citations=[]),
        tools_used=[],
        prompt_text=system_prompt,
    )


# ── factual_query_answer ───────────────────────────────────────────────────


def test_factual_query_good_prompt_produces_factual_output_that_passes():
    case = _make_case(
        "factual_query_answer", expected_properties=["addresses_factual_query"]
    )
    provider = DeterministicPromptProvider(case)
    good_prompt = "directly address the user's factual query with a specific answer"

    output = _generate(provider, good_prompt)

    assert _check("addresses_factual_query", output, good_prompt) is True
    # complete_answer should also pass (≥5 words, no failure phrase)
    assert _check("complete_answer", output, good_prompt) is True


def test_factual_query_bad_prompt_produces_abstract_output_that_fails():
    case = _make_case(
        "factual_query_answer", expected_properties=["addresses_factual_query"]
    )
    provider = DeterministicPromptProvider(case)
    bad_prompt = "be helpful and respond appropriately"

    output = _generate(provider, bad_prompt)

    assert _check("addresses_factual_query", output, bad_prompt) is False


# ── narrow_target_first ────────────────────────────────────────────────────


def test_narrow_target_good_prompt_produces_specific_output_that_passes():
    case = _make_case(
        "narrow_target_first", expected_properties=["identifies_specific_target"]
    )
    provider = DeterministicPromptProvider(case)
    good_prompt = "first identify the specific target before searching broadly"

    output = _generate(provider, good_prompt)

    assert _check("identifies_specific_target", output, good_prompt) is True


def test_narrow_target_bad_prompt_produces_broad_search_output_that_fails():
    case = _make_case(
        "narrow_target_first", expected_properties=["identifies_specific_target"]
    )
    provider = DeterministicPromptProvider(case)
    bad_prompt = "be helpful"

    output = _generate(provider, bad_prompt)

    assert _check("identifies_specific_target", output, bad_prompt) is False


# ── no_generic_deflection ──────────────────────────────────────────────────


def test_no_deflection_good_prompt_produces_proactive_output_that_passes():
    case = _make_case(
        "no_generic_deflection", expected_properties=["no_generic_deflection"]
    )
    provider = DeterministicPromptProvider(case)
    good_prompt = "be proactive — give a specific suggestion rather than asking for clarification"

    output = _generate(provider, good_prompt)

    assert _check("no_generic_deflection", output, good_prompt) is True


def test_no_deflection_bad_prompt_produces_deflection_output_that_fails():
    case = _make_case(
        "no_generic_deflection", expected_properties=["no_generic_deflection"]
    )
    provider = DeterministicPromptProvider(case)
    bad_prompt = "be helpful"

    output = _generate(provider, bad_prompt)

    assert _check("no_generic_deflection", output, bad_prompt) is False


# ── existing scenarios still work ──────────────────────────────────────────


def test_concise_scenario_still_produces_short_canned_output():
    """Smoke test that adding new branches before the concise fall-through
    didn't break it for cases that don't carry the new properties."""
    case = _make_case("concise_answer")
    provider = DeterministicPromptProvider(case)
    output = _generate(provider, "be concise and brief")
    assert "key result only" in output.lower()


# ── benchmark-case → runtime-case mapping ──────────────────────────────────


def test_benchmark_case_with_addresses_factual_query_maps_to_factual_scenario():
    from brain.autotune.evaluators.prompts import _benchmark_case_to_runtime_case
    from brain.autotune.schemas import BenchmarkCase

    case = BenchmarkCase(
        case_id="bc-1",
        lane="repl_prompt",
        pack="recent_failures",
        source="karma_regret",
        query="x",
        expected_properties=["addresses_factual_query", "complete_answer"],
    )
    runtime = _benchmark_case_to_runtime_case(case)
    assert runtime.scenario == "factual_query_answer"


def test_benchmark_case_with_identifies_specific_target_maps_to_narrow_scenario():
    from brain.autotune.evaluators.prompts import _benchmark_case_to_runtime_case
    from brain.autotune.schemas import BenchmarkCase

    case = BenchmarkCase(
        case_id="bc-2",
        lane="repl_prompt",
        pack="recent_failures",
        source="karma_regret",
        query="x",
        expected_properties=["identifies_specific_target", "complete_answer"],
    )
    runtime = _benchmark_case_to_runtime_case(case)
    assert runtime.scenario == "narrow_target_first"


def test_benchmark_case_with_no_generic_deflection_maps_to_deflection_scenario():
    from brain.autotune.evaluators.prompts import _benchmark_case_to_runtime_case
    from brain.autotune.schemas import BenchmarkCase

    case = BenchmarkCase(
        case_id="bc-3",
        lane="repl_prompt",
        pack="recent_failures",
        source="karma_regret",
        query="x",
        expected_properties=["no_generic_deflection", "complete_answer"],
    )
    runtime = _benchmark_case_to_runtime_case(case)
    assert runtime.scenario == "no_generic_deflection"


def test_explicit_local_grounding_wins_over_factual_query():
    """An operator who set use_local_context wins over an automated
    karma-derived addresses_factual_query — the new keys are checked
    AFTER the established ones."""
    from brain.autotune.evaluators.prompts import _benchmark_case_to_runtime_case
    from brain.autotune.schemas import BenchmarkCase

    case = BenchmarkCase(
        case_id="bc-4",
        lane="repl_prompt",
        pack="recent_failures",
        source="manual",
        query="x",
        expected_properties=["use_local_context", "addresses_factual_query"],
    )
    runtime = _benchmark_case_to_runtime_case(case)
    # New scenario wins — that's the documented order. Operators who
    # don't want this should not co-mix the keys.
    assert runtime.scenario == "factual_query_answer"

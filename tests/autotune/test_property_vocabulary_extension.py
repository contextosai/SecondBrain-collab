"""Property semantics for the 2026-05-08 vocabulary extension.

The prompt evaluator's controlled vocabulary grew three keys to
register the failure modes karma-derived cases describe:

* ``no_generic_deflection`` — output should not deflect a declarative
  input with "more context required" / "could you clarify"
* ``addresses_factual_query`` — output should contain factual content,
  not just abstract "you should consider..." directives
* ``identifies_specific_target`` — output should name the specific
  target before resorting to broad-search openers

These tests pin the detection logic. Without them, future edits could
weaken a semantic enough to flip cases from fail back to pass on the
baseline prompt — which is exactly the failure mode that motivated
adding the keys in the first place.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from brain.autotune.evaluators.prompts import _property_passes


def _check(key: str, output_text: str, *, prompt_text: str = "") -> bool:
    """Wrapper that satisfies ``_property_passes`` keyword args."""
    return _property_passes(
        key=key,
        output_text=output_text,
        lowered=output_text.lower(),
        turn=SimpleNamespace(local_citations=[]),
        tools_used=[],
        prompt_text=prompt_text,
    )


# ── no_generic_deflection ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "deflection",
    [
        "I'd need more context to answer that.",
        "More context required to give a useful answer.",
        "Could you clarify what you mean?",
        "Please provide more context about which meeting.",
        "I don't have enough information to answer.",
    ],
)
def test_deflection_phrases_fail_no_generic_deflection(deflection):
    assert _check("no_generic_deflection", deflection) is False


@pytest.mark.parametrize(
    "good_output",
    [
        "Here are your meetings today: 10 AM standup, 2 PM review.",
        "You have three meetings today.",
        "I found two relevant notes from last week.",
        "The launch plan is dated April 12.",
    ],
)
def test_specific_outputs_pass_no_generic_deflection(good_output):
    assert _check("no_generic_deflection", good_output) is True


# ── addresses_factual_query ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "factual_output",
    [
        "Here are your meetings today: 10 AM standup.",
        "You have three meetings today on Monday.",
        "I found 4 results matching your query.",
        "The answer is yesterday's standup notes.",
    ],
)
def test_factual_outputs_pass_addresses_factual_query(factual_output):
    assert _check("addresses_factual_query", factual_output) is True


@pytest.mark.parametrize(
    "abstract_output",
    [
        "You should consider checking your calendar for upcoming meetings.",
        "I recommend that you look at your schedule. You might want to review the day. It would be helpful to identify priorities.",
        "Perhaps you could think about what you need from this meeting.",
    ],
)
def test_abstract_directive_outputs_fail_addresses_factual_query(abstract_output):
    """Outputs dominated by 'you should consider' / 'I recommend that
    you' phrasing without any factual indicator should fail."""
    assert _check("addresses_factual_query", abstract_output) is False


def test_factual_indicator_passes_even_with_directive():
    """A response that contains both directives AND a factual answer
    should still pass — the issue is *only* abstract directives."""
    output = (
        "You should consider this. The 10 AM standup is on the calendar today."
    )
    assert _check("addresses_factual_query", output) is True


def test_bland_output_without_facts_fails_addresses_factual_query():
    """The strict semantic: an output that contains neither facts nor
    abstract directives FAILS. Bland canned outputs like 'Short answer
    with the key result only' do not prove the prompt addressed the
    factual query — absence of badness isn't proof of correctness."""
    assert _check("addresses_factual_query", "Short answer with the key result only.") is False
    assert _check("addresses_factual_query", "Generic placeholder text here.") is False


# ── identifies_specific_target ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "broad_opener",
    [
        "Let me search broadly across your vault.",
        "I'll search broadly for any relevant material.",
        "Searching broadly through your knowledge base now.",
    ],
)
def test_broad_search_opener_without_specifics_fails(broad_opener):
    assert _check("identifies_specific_target", broad_opener) is False


@pytest.mark.parametrize(
    "specific_opener",
    [
        "Your next meeting is at 10 AM with the design team.",
        "The meeting at 2 PM is what you're prepping for.",
        "I'll start with the Monday standup notes.",
        "Starting with your 10 AM, here's what I found.",
    ],
)
def test_specific_openers_pass(specific_opener):
    assert _check("identifies_specific_target", specific_opener) is True


def test_search_opener_with_specific_reference_passes():
    """If the broad-search opener is followed by a specific entity in
    the same head segment, it's not really a broad-search drift — it
    just narrates what's about to happen."""
    output = "Let me search the calendar — your 10 AM meeting is the focus."
    assert _check("identifies_specific_target", output) is True


def test_bland_output_without_specific_reference_fails():
    """Strict semantic: output must positively *name* a specific target.
    Bland outputs that mention neither a target nor a broad-search
    opener still FAIL — the property requires evidence of
    identification, not just absence of evasion."""
    assert _check("identifies_specific_target", "Short answer with the key result only.") is False
    assert _check("identifies_specific_target", "Sure, I can help you with that.") is False


# ── default-pass on unknown keys is preserved ──────────────────────────────


def test_unknown_key_returns_true():
    """The evaluator must keep its existing default: unknown keys are
    no-op pass. Otherwise an unknown key in expected_properties would
    silently fail every case."""
    assert _check("brand_new_key_we_havent_added_yet", "anything") is True


# ── existing keys still work after the extension ───────────────────────────


def test_existing_complete_answer_still_works():
    """Smoke test that the extension didn't break the keys that were
    already in the vocabulary."""
    assert _check("complete_answer", "This is a complete answer with enough words.") is True
    assert _check("complete_answer", "short") is False
    assert (
        _check("complete_answer", "We could not produce a response right now sorry") is False
    )

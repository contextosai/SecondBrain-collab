"""Facts taken from a note must not lose the end of their sentence.

Sentences used to end at any full stop, including the one inside a number. "We
decided to raise the budget to $1.5M" was stored as an active fact that the
budget was "$1".
"""

from __future__ import annotations

import pytest

from brain.ingest.distillation import _extract_decision_sentences, _extract_preferences
from brain.ingest.extractor import extract_structure


@pytest.mark.parametrize(
    ("text", "decisions"),
    [
        (
            "We decided to raise the budget to $1.5M for Q3.",
            ["We decided to raise the budget to $1.5M for Q3"],
        ),
        (
            "The team agreed on node.js 22.4 for v0.1. Nobody objected.",
            ["The team agreed on node.js 22.4 for v0.1"],
        ),
        ("We resolved it. We approved 2.5 percent.", ["We resolved it", "We approved 2.5 percent"]),
        ("Last line without a full stop: approved", ["Last line without a full stop: approved"]),
        ("Nothing was settled here.", []),
    ],
)
def test_decisions_keep_their_numbers(text, decisions):
    assert _extract_decision_sentences(text) == decisions


def test_preferences_keep_their_versions():
    assert _extract_preferences("I prefer Python 3.13. I prefer tea.") == ["Python 3.13", "tea"]


def test_structure_keeps_numbers_in_decisions_and_actions():
    structure = extract_structure(
        "# Plan\n\nWe decided to spend $1.5M in Q3.\nBen will send v2.1 by Friday.\n"
    )
    assert any("$1.5M in Q3" in decision for decision in structure.decisions)
    assert any("v2.1 by Friday" in action for action in structure.action_items)

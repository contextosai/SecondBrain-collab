"""Dates and amounts survive the reading of a transcript."""

from __future__ import annotations

import pytest

from brain.meeting.tools import _extract_date_hint, extract_actions


@pytest.mark.parametrize(
    ("sentence", "date"),
    [
        ("Priya will book it by 2026-01-05", "2026-01-05"),
        ("Priya will book it by Friday 2026-01-09", "2026-01-09"),
        ("Sam will send it by 9 March", "9 March"),
        ("Sam will send it by the 5th of March", "5th of March"),
        ("Sam will send it by March 9th", "March 9th"),
        ("Sam will send it on 5/1/2026", "5/1/2026"),
        ("Sam will send it by Friday", "Friday"),
        ("Ana will ship version 1.2-3 today", "today"),
        ("Ana will ship it", ""),
    ],
)
def test_date_hint(sentence, date):
    assert _extract_date_hint(sentence) == date


def test_a_decimal_point_does_not_split_an_action():
    [action] = extract_actions("Sam will send the $1.5M invoice by Friday.")["actions"]

    assert action["description"] == "Sam will send the $1.5M invoice by Friday"
    assert action["due_date"] == "Friday"

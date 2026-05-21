"""CLI-side dedup for the artifact-store open-loops list.

The artifact store keeps near-duplicate entries of the same logical loop
(``[Follow-up]``, ``[Follow-up] - [Follow-up]``, ``"[Follow-up] ..."`` etc).
``_loop_dedup_key`` collapses these into a single key so the table doesn't
flood with the same loop wearing different prefixes.
"""

from __future__ import annotations

from brain.cli.open_loops import _loop_dedup_key


def test_stacked_follow_up_prefix_collapses():
    """Variants that differ only in marker/quote wrapping must share a key.

    These three are how the meeting extractor stores the same logical follow-up
    (no truncation difference, just nested ``[Follow-up]`` and quotes)."""
    body = "Schedule: Three working sessions covering engineering deep-dive"
    a = body
    b = "[Follow-up] " + body
    c = "[Follow-up] - [Follow-up] " + body
    d = f'[Follow-up] - "[Follow-up] {body}"'
    assert _loop_dedup_key(a) == _loop_dedup_key(b) == _loop_dedup_key(c) == _loop_dedup_key(d)


def test_distinct_loops_keep_distinct_keys():
    a = "[Risk] Risk Profile: Revenue impact is direct, but requires"
    b = "[Risk] Risk Profile: High trust requirement, but clear success"
    assert _loop_dedup_key(a) != _loop_dedup_key(b)


def test_quote_only_variant_collapses_to_same_key():
    a = "[Risk] Optional Future Bet C: Marketing decisioning automation"
    b = '"[Risk] Optional Future Bet C: Marketing decisioning automation"'
    assert _loop_dedup_key(a) == _loop_dedup_key(b)


def test_empty_or_marker_only_yields_empty_key():
    assert _loop_dedup_key("[Follow-up]") == ""
    assert _loop_dedup_key("[Follow-up] - [Follow-up]") == ""
    assert _loop_dedup_key('"[Risk]"') == ""


def test_key_is_lowercased_and_punct_stripped():
    assert _loop_dedup_key("Schedule: THREE Sessions!") == "schedule three sessions"

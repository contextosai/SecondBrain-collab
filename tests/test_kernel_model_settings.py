"""Tests for ModelSettings merge/override semantics."""

from __future__ import annotations

import pytest

from brain.kernel.model_settings import ModelSettings


def test_defaults_are_all_none_or_empty():
    s = ModelSettings()
    assert s.temperature is None
    assert s.max_tokens is None
    assert s.extra_headers == {}
    assert s.extra_body == {}


def test_merge_override_wins_on_scalar_fields():
    base = ModelSettings(temperature=0.7, max_tokens=500)
    override = ModelSettings(temperature=0.0)
    merged = base.merge(override)
    assert merged.temperature == 0.0
    assert merged.max_tokens == 500  # base preserved


def test_merge_none_value_does_not_clobber():
    base = ModelSettings(temperature=0.7)
    override = ModelSettings()  # all None
    merged = base.merge(override)
    assert merged.temperature == 0.7


def test_merge_extra_headers_shallow_merged_override_wins():
    base = ModelSettings(extra_headers={"X-A": "1", "X-B": "2"})
    override = ModelSettings(extra_headers={"X-B": "overridden", "X-C": "3"})
    merged = base.merge(override)
    assert merged.extra_headers == {"X-A": "1", "X-B": "overridden", "X-C": "3"}


def test_merge_extra_body_shallow_merged():
    base = ModelSettings(extra_body={"k1": 1})
    override = ModelSettings(extra_body={"k2": 2})
    merged = base.merge(override)
    assert merged.extra_body == {"k1": 1, "k2": 2}


def test_merge_with_none_returns_copy():
    base = ModelSettings(temperature=0.5, extra_headers={"A": "B"})
    merged = base.merge(None)
    assert merged == base
    assert merged is not base
    # Mutating the copy doesn't affect the original.
    merged.extra_headers["NEW"] = "X"
    assert "NEW" not in base.extra_headers


def test_with_overrides_kwargs():
    base = ModelSettings(temperature=0.7)
    merged = base.with_overrides(temperature=0.0, max_tokens=100)
    assert merged.temperature == 0.0
    assert merged.max_tokens == 100


def test_with_overrides_unknown_field_rejected():
    with pytest.raises(AttributeError, match="unknown ModelSettings field"):
        ModelSettings().with_overrides(bogus=1)


def test_to_dict_drops_none_by_default():
    s = ModelSettings(temperature=0.7)
    d = s.to_dict()
    assert d == {"temperature": 0.7}


def test_to_dict_keep_none():
    s = ModelSettings(temperature=0.7)
    d = s.to_dict(drop_none=False)
    assert "max_tokens" in d
    assert d["max_tokens"] is None


def test_to_dict_serialises_stop_list():
    s = ModelSettings(stop=["END", "STOP"])
    d = s.to_dict()
    assert d["stop"] == ["END", "STOP"]


def test_from_dict_round_trip():
    original = ModelSettings(
        temperature=0.5,
        max_tokens=100,
        extra_headers={"X-K": "V"},
        extra_body={"a": 1},
    )
    restored = ModelSettings.from_dict(original.to_dict())
    assert restored.temperature == original.temperature
    assert restored.max_tokens == original.max_tokens
    assert restored.extra_headers == original.extra_headers
    assert restored.extra_body == original.extra_body


def test_from_dict_ignores_unknown_keys():
    s = ModelSettings.from_dict({"temperature": 0.5, "bogus": "x"})
    assert s.temperature == 0.5

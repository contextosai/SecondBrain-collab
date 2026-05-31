"""Tests for the release tuple (audit #35)."""

from __future__ import annotations

from brain.kernel.release_tuple import ReleaseTuple


def test_fingerprint_identifies_same_release():
    a = ReleaseTuple(prompt_version="p1", model="opus", policy_bundle="pol1")
    b = ReleaseTuple(prompt_version="p1", model="opus", policy_bundle="pol1")
    assert a.fingerprint() == b.fingerprint()
    assert a.is_same_release(b)


def test_fingerprint_changes_with_any_dimension():
    base = ReleaseTuple(model="opus")
    assert base.fingerprint() != ReleaseTuple(model="haiku").fingerprint()
    assert base.fingerprint() != ReleaseTuple(model="opus", policy_bundle="x").fingerprint()


def test_diff_names_changed_dimensions():
    a = ReleaseTuple(model="opus", policy_bundle="pol1", prompt_version="p1")
    b = ReleaseTuple(model="haiku", policy_bundle="pol1", prompt_version="p2")
    d = a.diff(b)
    assert d == {"model": ("opus", "haiku"), "prompt_version": ("p1", "p2")}


def test_as_versions_feeds_replay_packet():
    rt = ReleaseTuple(model="opus", provider="anthropic")
    v = rt.as_versions()
    assert v["model"] == "opus" and v["provider"] == "anthropic"
    assert set(v) >= {"prompt_version", "model", "policy_bundle", "context_pack_version"}


def test_from_dict_ignores_unknown_keys():
    rt = ReleaseTuple.from_dict({"model": "opus", "bogus": "x"})
    assert rt.model == "opus"

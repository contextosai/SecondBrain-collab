"""GET /v1/cognitive/uplift — JSON-window aggregation of cognitive counters."""

from __future__ import annotations
import pytest

from fastapi.testclient import TestClient

from brain.serve import create_serve_app
from brain.serve.metrics import (
    record_autotune_mutation,
    record_chitta_synthesis,
    record_karma_outcome,
    record_manas_preload,
    record_viveka_block,
)

pytestmark = [pytest.mark.integration]


_TOKEN = "uplift-test-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


def _client(test_env):
    _ = test_env
    return TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))


# ── Auth + envelope shape ──────────────────────────────────────────────────


def test_cognitive_uplift_requires_auth(test_env):
    client = _client(test_env)
    r = client.get("/v1/cognitive/uplift")
    assert r.status_code == 401


def test_cognitive_uplift_returns_envelope_with_all_five_layers(test_env):
    client = _client(test_env)
    r = client.get("/v1/cognitive/uplift", headers=_AUTH)
    assert r.status_code == 200
    body = r.json()
    assert "as_of" in body
    assert body.get("window") == "all"
    layers = body.get("layers") or {}
    expected = {
        "chitta_synthesis",
        "manas_preload",
        "viveka_block",
        "karma_outcome",
        "autotune_mutation",
    }
    assert expected <= set(layers.keys()), f"missing layers: {expected - set(layers.keys())}"


def test_cognitive_uplift_each_layer_carries_metadata(test_env):
    client = _client(test_env)
    body = client.get("/v1/cognitive/uplift", headers=_AUTH).json()
    for key, info in body["layers"].items():
        assert "sanskrit" in info, f"layer {key} missing sanskrit"
        assert "role" in info, f"layer {key} missing role"
        assert "total" in info
        assert "by_label" in info
        assert isinstance(info["by_label"], dict)


def test_cognitive_uplift_zero_state_is_safe(test_env):
    """A fresh process should still respond cleanly with all-zero counts —
    adopter dashboards shouldn't have to defend against missing keys."""
    client = _client(test_env)
    body = client.get("/v1/cognitive/uplift", headers=_AUTH).json()
    for key, info in body["layers"].items():
        # Total may be > 0 if other tests in the same process bumped the
        # counter; the contract is just that it's a non-negative integer.
        assert isinstance(info["total"], int)
        assert info["total"] >= 0


# ── Counter integration ────────────────────────────────────────────────────


def test_cognitive_uplift_reflects_recorded_counters(test_env):
    """When the process records cognitive events, the route surfaces
    them in the layer envelopes."""
    record_chitta_synthesis(5, category="compound")
    record_manas_preload("hit")
    record_manas_preload("miss")
    record_viveka_block("overbroad")
    record_karma_outcome("positive")
    record_autotune_mutation("landed")

    client = _client(test_env)
    body = client.get("/v1/cognitive/uplift", headers=_AUTH).json()
    layers = body["layers"]

    # chitta: 5 in "compound" category (plus any from other tests)
    assert layers["chitta_synthesis"]["total"] >= 5
    assert "compound" in layers["chitta_synthesis"]["by_label"]
    assert layers["chitta_synthesis"]["by_label"]["compound"] >= 5

    # manas: at least 1 hit, 1 miss
    manas = layers["manas_preload"]["by_label"]
    assert manas.get("hit", 0) >= 1
    assert manas.get("miss", 0) >= 1

    # viveka: at least 1 overbroad block
    assert layers["viveka_block"]["by_label"].get("overbroad", 0) >= 1

    # karma: at least 1 positive outcome
    assert layers["karma_outcome"]["by_label"].get("positive", 0) >= 1

    # autotune: at least 1 landed
    assert layers["autotune_mutation"]["by_label"].get("landed", 0) >= 1


def test_cognitive_uplift_sanskrit_and_role_labels_match_quality_doc(test_env):
    """The English role names rendered on /v1/cognitive/uplift must
    match what QUALITY.md uses, so adopters reading either surface get
    a consistent vocabulary."""
    client = _client(test_env)
    body = client.get("/v1/cognitive/uplift", headers=_AUTH).json()
    layers = body["layers"]

    expected_metadata = {
        "chitta_synthesis":  ("Chitta",   "memory crystallization"),
        "manas_preload":     ("Manas",    "predictive context"),
        "viveka_block":      ("Viveka",   "quality gate"),
        "karma_outcome":     ("Karma",    "consequence ledger"),
        "autotune_mutation": ("Autotune", "prompt evolution"),
    }
    for key, (sanskrit, role) in expected_metadata.items():
        assert layers[key]["sanskrit"] == sanskrit
        assert layers[key]["role"] == role


# ── ?since= windowed path ──────────────────────────────────────────────────


def test_uplift_since_reads_from_durable_store(test_env, tmp_path, monkeypatch):
    """With ?since= set, the route reads from the SQLite uplift store,
    which survives process restarts. Lifetime Prometheus counters are
    *not* used on the windowed path."""
    from datetime import datetime, timezone

    from brain.serve import cognitive_uplift_store as mod

    store = mod.CognitiveUpliftStore(tmp_path / "events.db")
    # Seed two events: one before the window, one inside.
    store.record(
        layer="chitta_synthesis",
        label="compound",
        count=10,
        at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    store.record(
        layer="chitta_synthesis",
        label="compound",
        count=4,
        at=datetime(2026, 5, 1, tzinfo=timezone.utc),
    )
    mod.reset_uplift_store_for_tests(store)
    try:
        client = _client(test_env)
        body = client.get(
            "/v1/cognitive/uplift?since=2026-04-01", headers=_AUTH
        ).json()
        assert body["window"] == "2026-04-01"
        assert body["source"] == "uplift_store"
        # Only the May 1 event (4) should fall into the window.
        assert body["layers"]["chitta_synthesis"]["total"] == 4
        assert body["layers"]["chitta_synthesis"]["by_label"]["compound"] == 4
    finally:
        mod.reset_uplift_store_for_tests(None)


def test_uplift_since_accepts_duration_string(test_env, tmp_path):
    """Duration syntax (7d / 24h / 60m) maps to ``now - <duration>``,
    so events recorded right now should fall inside ``?since=24h``."""
    from brain.serve import cognitive_uplift_store as mod

    store = mod.CognitiveUpliftStore(tmp_path / "events.db")
    # Default ``at`` = now, so the event lands inside any positive window.
    store.record(layer="manas_preload", label="hit", count=3)
    mod.reset_uplift_store_for_tests(store)
    try:
        client = _client(test_env)
        body = client.get("/v1/cognitive/uplift?since=24h", headers=_AUTH).json()
        assert body["source"] == "uplift_store"
        assert body["layers"]["manas_preload"]["total"] >= 3
    finally:
        mod.reset_uplift_store_for_tests(None)


def test_uplift_since_rejects_garbage_with_400(test_env):
    """Bad ``since`` syntax returns 400, not 500 or silent fallback."""
    client = _client(test_env)
    r = client.get("/v1/cognitive/uplift?since=yesterday", headers=_AUTH)
    assert r.status_code == 400
    assert "invalid since" in r.json().get("detail", "").lower()


def test_uplift_default_path_reports_prometheus_source(test_env):
    """Without ?since=, the route falls back to live Prometheus counters
    and the response says so — so adopters know what they're reading."""
    client = _client(test_env)
    body = client.get("/v1/cognitive/uplift", headers=_AUTH).json()
    assert body["source"] == "prometheus"
    assert body["window"] == "all"

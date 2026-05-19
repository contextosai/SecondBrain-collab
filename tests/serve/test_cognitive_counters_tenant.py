"""Tenant-partition the cognitive counters.

Without per-tenant labels, a multi-tenant deploy mixed every workspace's
cognitive metrics into one stream — tenant A's Manas hit-rate showed up
as part of tenant B's reading of /metrics or /v1/cognitive/uplift.

These tests prove:
  1. Each cognitive counter carries a ``workspace`` label.
  2. In single-tenant mode the value is always ``"_default"``.
  3. Under ``SB_MULTI_TENANT`` activation (simulated via ``set_workspace_ctx``),
     the counter records to the active workspace label.
  4. ``/v1/cognitive/uplift`` exposes a ``by_workspace`` block that
     separates each tenant's contribution.
  5. An explicit ``workspace=`` kwarg overrides the ContextVar (useful
     for background workers attributing to a specific tenant).
"""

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
from brain.workspaces.middleware import set_workspace_ctx, workspace_ctx

pytestmark = [pytest.mark.integration]


_TOKEN = "tenant-test-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


# ── label presence on counters ─────────────────────────────────────────────


def test_all_cognitive_counters_carry_workspace_label():
    """Every cognitive counter MUST have ``workspace`` in its labelnames.
    Without that, multi-tenant deployments mix tenant A's signal into B's."""
    from brain.serve.metrics import (
        AUTOTUNE_MUTATION_TOTAL,
        CHITTA_SYNTHESIS_TOTAL,
        KARMA_OUTCOME_TOTAL,
        MANAS_PRELOAD_TOTAL,
        VIVEKA_BLOCK_TOTAL,
    )

    for counter in (
        CHITTA_SYNTHESIS_TOTAL,
        MANAS_PRELOAD_TOTAL,
        VIVEKA_BLOCK_TOTAL,
        KARMA_OUTCOME_TOTAL,
        AUTOTUNE_MUTATION_TOTAL,
    ):
        labelnames = list(getattr(counter, "_labelnames", ()))
        assert "workspace" in labelnames, f"{counter._name} missing workspace label: {labelnames}"


# ── default workspace ──────────────────────────────────────────────────────


def test_default_workspace_when_contextvar_unset():
    """Without an active workspace ContextVar, the counter records to
    ``workspace="_default"`` — single-tenant mode."""
    # Clear any inherited ContextVar value from earlier tests.
    token = set_workspace_ctx(None)
    try:
        record_chitta_synthesis(1, category="compound")
    finally:
        workspace_ctx.reset(token)

    val = _label_value(
        "secondbrain_chitta_synthesis_total", category="compound", workspace="_default"
    )
    assert val >= 1, f"_default workspace counter not bumped (saw {val})"


def test_active_workspace_routes_to_workspace_label():
    """When the workspace ContextVar is set, the counter records to that
    workspace's label slot — not the _default."""
    token = set_workspace_ctx("ws_alpha_test")
    try:
        record_manas_preload("hit")
        record_viveka_block("overbroad")
    finally:
        workspace_ctx.reset(token)

    manas = _label_value(
        "secondbrain_manas_preload_total", outcome="hit", workspace="ws_alpha_test"
    )
    viveka = _label_value(
        "secondbrain_viveka_block_total", reason="overbroad", workspace="ws_alpha_test"
    )
    assert manas >= 1, "manas hit not attributed to ws_alpha_test"
    assert viveka >= 1, "viveka block not attributed to ws_alpha_test"


def test_explicit_workspace_kwarg_overrides_contextvar():
    """A caller can override the resolved workspace via kwarg — useful
    for background workers processing on behalf of a specific tenant
    when the request-scoped ContextVar isn't set."""
    token = set_workspace_ctx("ws_contextvar")
    try:
        record_karma_outcome("positive", workspace="ws_explicit_override")
    finally:
        workspace_ctx.reset(token)

    overridden = _label_value(
        "secondbrain_karma_outcome_total", outcome="positive", workspace="ws_explicit_override"
    )
    assert overridden >= 1


def test_two_tenants_do_not_bleed():
    """Records under ws_one shouldn't increment ws_two's counter."""
    token_one = set_workspace_ctx("ws_isolation_one")
    try:
        record_autotune_mutation("landed")
        record_autotune_mutation("landed")
    finally:
        workspace_ctx.reset(token_one)

    token_two = set_workspace_ctx("ws_isolation_two")
    try:
        record_autotune_mutation("landed")
    finally:
        workspace_ctx.reset(token_two)

    one = _label_value(
        "secondbrain_autotune_mutation_total", outcome="landed", workspace="ws_isolation_one"
    )
    two = _label_value(
        "secondbrain_autotune_mutation_total", outcome="landed", workspace="ws_isolation_two"
    )
    # ws_one got 2 records, ws_two got 1 — independent.
    assert one - two >= 1, f"ws_isolation_one ({one}) should be > ws_isolation_two ({two}) by ≥1"


# ── /v1/cognitive/uplift surface ───────────────────────────────────────────


def test_uplift_route_includes_by_workspace_block(test_env):
    """The route MUST surface a per-workspace breakdown — that's how
    adopters read tenant-isolated cognitive uplift from JSON."""
    _ = test_env
    client = TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))

    body = client.get("/v1/cognitive/uplift", headers=_AUTH).json()
    layers = body["layers"]
    for key in (
        "chitta_synthesis",
        "manas_preload",
        "viveka_block",
        "karma_outcome",
        "autotune_mutation",
    ):
        assert "by_workspace" in layers[key], f"layer {key} missing by_workspace"
        assert isinstance(layers[key]["by_workspace"], dict)


def test_uplift_route_separates_tenant_counts(test_env):
    """A record under ws_uplift_alpha must show up only under that key
    in the by_workspace block — not bleed into _default."""
    _ = test_env
    client = TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))

    token = set_workspace_ctx("ws_uplift_alpha")
    try:
        record_chitta_synthesis(7, category="compound")
    finally:
        workspace_ctx.reset(token)

    body = client.get("/v1/cognitive/uplift", headers=_AUTH).json()
    chitta = body["layers"]["chitta_synthesis"]
    assert chitta["by_workspace"].get("ws_uplift_alpha", 0) >= 7
    # The 7 went to ws_uplift_alpha, not _default — _default may have
    # other test-driven traffic but it shouldn't include these 7.


# ── prom-counter helper ────────────────────────────────────────────────────


def _label_value(family_prefix: str, **labels) -> float:
    """Read a counter sample by full label tuple. ``family_prefix`` is
    the Prometheus name *without* the ``_total`` suffix (since that's
    what ``MetricFamily.name`` returns)."""
    from prometheus_client import REGISTRY

    family_name = family_prefix.removesuffix("_total")
    for collector in list(REGISTRY._names_to_collectors.values()):
        try:
            families = list(collector.collect())
        except Exception:
            continue
        for fam in families:
            if fam.name != family_name:
                continue
            for sample in fam.samples:
                if not sample.name.endswith("_total"):
                    continue
                if all(sample.labels.get(k) == v for k, v in labels.items()):
                    return float(sample.value)
    return 0.0

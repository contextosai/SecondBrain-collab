"""MCP-tool tests for the AutoData propose-validate surface.

Exercises ``secondbrain_autodata_propose_validate`` via the same direct-import
pattern used for other secondbrain_* MCP tools (see test_memory_api_contract.py).
"""

from __future__ import annotations

import json


from brain.mcp import cc_server


def _invoke(**kwargs) -> dict:
    """Call the MCP tool function and parse its JSON response."""

    raw = cc_server.secondbrain_autodata_propose_validate(**kwargs)
    assert not raw.startswith("[secondbrain_autodata_propose_validate error]"), raw
    payload = json.loads(raw)
    assert "proposal" in payload and "validation" in payload
    return payload


def test_mcp_tool_registered():
    """Tool function exists at module level and is decorated as an MCP tool."""

    fn = getattr(cc_server, "secondbrain_autodata_propose_validate", None)
    assert callable(fn)
    # FastMCP decorator preserves the underlying callable; docstring is the
    # tool description shown in tools/list.
    assert fn.__doc__ and "AutoData" in fn.__doc__


def test_mcp_tool_returns_proposal_shape():
    payload = _invoke(pack="core", iterations=10, seed=0)
    proposal = payload["proposal"]
    assert isinstance(proposal["iterations"], int) and proposal["iterations"] == 10
    assert isinstance(proposal["accepted"], int)
    assert isinstance(proposal["rejected"], int)
    assert proposal["accepted"] + proposal["rejected"] == proposal["iterations"]
    assert 0.0 <= proposal["best_score"] <= 1.0
    assert "acceptance" in proposal["tuning"]
    assert "prompt_patches" in proposal["tuning"]


def test_mcp_tool_returns_validation_shape():
    payload = _invoke(pack="core", iterations=10, seed=1)
    val = payload["validation"]
    for key in (
        "accepted",
        "baseline_metric",
        "candidate_metric",
        "raw_gain",
        "effective_gain",
        "complexity_penalty",
        "guard_failures",
        "ensemble_reasons",
        "judges",
    ):
        assert key in val, f"missing validation key: {key}"
    assert isinstance(val["accepted"], bool)
    assert 0.0 <= val["baseline_metric"] <= 1.0
    assert 0.0 <= val["candidate_metric"] <= 1.0
    judge_names = {j["judge"] for j in val["judges"]}
    # The four judges always run; metric is required.
    assert {"metric", "contract", "regression", "pairwise"}.issubset(judge_names)
    metric = next(j for j in val["judges"] if j["judge"] == "metric")
    assert metric["required"] is True


def test_mcp_tool_handles_unknown_pack():
    raw = cc_server.secondbrain_autodata_propose_validate(pack="does-not-exist")
    assert raw.startswith("[secondbrain_autodata_propose_validate error]")


def test_mcp_tool_seed_deterministic():
    a = _invoke(pack="core", iterations=15, seed=42)
    b = _invoke(pack="core", iterations=15, seed=42)
    assert a["proposal"]["best_score"] == b["proposal"]["best_score"]
    assert a["proposal"]["tuning"] == b["proposal"]["tuning"]

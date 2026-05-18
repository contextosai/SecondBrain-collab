from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.runtime.delegation_topology import DelegationEdge, DelegationTopologyStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_runtime_guard_topology_lists_and_approves_edges(test_env):
    _ = test_env
    store = DelegationTopologyStore(get_settings().paths.db_path)
    edge = DelegationEdge(
        scope="subagent",
        source_kind="agent",
        source_id="planner",
        target_kind="subagent",
        target_id="research",
        relation="spawn_subagent",
    )
    store.observe(edge)

    list_result = runner.invoke(
        app,
        ["runtime-guard", "topology", "--scope", "subagent", "--json"],
    )
    assert list_result.exit_code == 0
    list_payload = _load_json(list_result.stdout)
    assert list_payload["lock"]["locked"] is False
    assert list_payload["edges"][0]["edge_id"] == edge.edge_id
    assert list_payload["edges"][0]["status"] == "observed"

    approve_result = runner.invoke(
        app,
        [
            "runtime-guard",
            "approve-edge",
            edge.edge_id,
            "--approved-by",
            "pytest",
            "--json",
        ],
    )
    assert approve_result.exit_code == 0
    approve_payload = _load_json(approve_result.stdout)
    assert approve_payload["approved"]["status"] == "approved"


def test_runtime_guard_topology_lock_and_unlock(test_env):
    _ = test_env
    lock_result = runner.invoke(
        app,
        ["runtime-guard", "lock", "subagent", "--locked-by", "pytest", "--json"],
    )
    assert lock_result.exit_code == 0
    assert _load_json(lock_result.stdout)["lock"]["locked"] is True

    unlock_result = runner.invoke(
        app,
        ["runtime-guard", "unlock", "subagent", "--json"],
    )
    assert unlock_result.exit_code == 0
    assert _load_json(unlock_result.stdout)["lock"]["locked"] is False

from __future__ import annotations

import json

from brain.cli import app

from tests.mcp.helpers import runner


def test_mcp_adapters_lists_normalized_inventory(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["mcp", "adapters", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    ids = {row["adapter_id"] for row in payload["adapters"]}
    assert "test-stub" in ids
    assert "github" in ids
    assert "artifact_tools" in ids
    assert "codex_cli" in ids

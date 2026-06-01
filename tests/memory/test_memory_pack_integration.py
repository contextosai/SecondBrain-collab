"""Integration test: memory should surface in pack preferences."""

from __future__ import annotations

import json

import pytest

from brain.cli import app
from tests.memory.helpers import runner


def _load_json_from_stdout(stdout: str) -> dict:
    text = stdout.strip()
    start = text.find("{")
    if start < 0:
        raise ValueError(f"JSON payload not found in output: {stdout!r}")
    return json.loads(text[start:])


def test_pack_includes_active_memory_preferences(test_env):
    # `pack` drives the local embedding/retrieval stack (sentence-transformers,
    # the [local] extra); skip when it is not installed on a slim base.
    pytest.importorskip("sentence_transformers")
    vault = test_env["vault"]
    (vault / "note.md").write_text("Travel planning note.", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers vegetarian meals",
            "--category",
            "preference",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _load_json_from_stdout(add.stdout)
    memory_id = str(added["memory_id"])

    approve = runner.invoke(app, ["memory", "approve", memory_id, "--json"])
    assert approve.exit_code == 0

    packed = runner.invoke(app, ["pack", "trip planning", "--json"])
    assert packed.exit_code == 0
    payload = _load_json_from_stdout(packed.stdout)

    prefs = [str(item) for item in payload.get("preferences", [])]
    assert any("vegetarian" in item.lower() for item in prefs)

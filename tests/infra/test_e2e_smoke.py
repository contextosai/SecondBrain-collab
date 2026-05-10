"""Offline end-to-end smoke test for the scripted SecondBrain demo."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.skip(reason="e2e smoke timeouts in most CI environments"),
    pytest.mark.integration,
]


def test_e2e_smoke_script_runs(tmp_path):
    root = Path(__file__).resolve().parents[2]
    script = root / "scripts" / "e2e_smoke.sh"
    assert script.exists(), f"missing script: {script}"

    smoke_root = tmp_path / "smoke"
    env = os.environ.copy()
    env["SB_E2E_TMPDIR"] = str(smoke_root)
    env["SB_E2E_KEEP_TMP"] = "1"
    timeout_s = int(os.environ.get("SB_E2E_SMOKE_TIMEOUT_S", "600"))

    try:
        proc = subprocess.run(
            [str(script)],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        raise AssertionError(
            "e2e smoke script timed out\n"
            f"timeout={timeout_s}s\n"
            f"stdout:\n{stdout}\n"
            f"stderr:\n{stderr}"
        ) from exc

    if proc.returncode != 0:
        raise AssertionError(
            "e2e smoke script failed\n"
            f"exit={proc.returncode}\n"
            f"stdout:\n{proc.stdout}\n"
            f"stderr:\n{proc.stderr}"
        )

    assert "e2e smoke passed" in proc.stdout
    assert (smoke_root / "state" / "events.db").exists()
    assert (smoke_root / "vault" / "03_decisions" / "decision_catalog_record.json").exists()

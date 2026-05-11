"""Integration test: run examples/sdk_quickstart.py against fixture DB."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration]

QUICKSTART = Path(__file__).parent.parent.parent / "examples" / "sdk_quickstart.py"


def test_quickstart_script_exists():
    assert QUICKSTART.is_file(), f"examples/sdk_quickstart.py not found at {QUICKSTART}"


def test_quickstart_runs_against_fixture_db(test_env, tmp_path):
    """sdk_quickstart.py must run without error against a fresh fixture DB."""
    import os
    import site

    env = os.environ.copy()
    env["SB_VAULT_DIR"] = str(test_env["vault"])
    env["SB_STATE_DIR"] = str(test_env["state"])

    # Ensure the venv's site-packages and repo root are on PYTHONPATH in the
    # subprocess so that `import brain` works even if the env was copied before
    # the venv activated.
    repo_root = str(Path(__file__).resolve().parents[2])
    existing_pp = env.get("PYTHONPATH", "")
    site_pkgs = site.getsitepackages()
    extra_paths = [repo_root] + site_pkgs
    env["PYTHONPATH"] = os.pathsep.join(
        [p for p in extra_paths if p] + ([existing_pp] if existing_pp else [])
    )

    # Point to an initialised DB
    from pathlib import Path as P

    from brain.state import run_migrations

    db = P(test_env["state"]) / "events.db"
    run_migrations(db)

    result = subprocess.run(
        [sys.executable, str(QUICKSTART)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"sdk_quickstart.py exited with {result.returncode}\n"
        f"STDOUT: {result.stdout[:500]}\n"
        f"STDERR: {result.stderr[:500]}"
    )
    # Output should contain JSON with "meta" and "payload"
    assert '"meta"' in result.stdout or "SecondBrain SDK" in result.stdout

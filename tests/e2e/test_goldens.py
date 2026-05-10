"""Golden eval harness tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.config import get_settings
from brain.evals import EvalHarnessRunner
from brain.state import run_migrations
from brain.db.topology import StateDatabase, db_path_for


def test_golden_eval_runner_persists_results(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    runner = EvalHarnessRunner(
        db_path=settings.paths.db_path,
        goldens_dir=Path(__file__).resolve().parents[2] / "brain" / "evals" / "goldens",
    )
    result = runner.run()

    assert result.total >= 2
    assert result.failed == 0

    work_db = db_path_for(StateDatabase.WORK, settings.paths.db_path)
    with sqlite3.connect(str(work_db)) as conn:
        eval_run_count = conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0]
        eval_case_count = conn.execute("SELECT COUNT(*) FROM eval_cases").fetchone()[0]
    assert eval_run_count >= 1
    assert eval_case_count >= result.total

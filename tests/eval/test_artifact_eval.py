from __future__ import annotations

from brain.config import get_settings
from brain.eval import ArtifactEvalRunner, EvalStore


def test_artifact_eval_runner_persists_results(test_env, tmp_path) -> None:
    _ = test_env
    good = tmp_path / "result.json"
    good.write_text('{"ok": true}', encoding="utf-8")
    empty = tmp_path / "empty.md"
    empty.write_text("", encoding="utf-8")

    settings = get_settings()
    runner = ArtifactEvalRunner(db_path=settings.paths.db_path)
    result = runner.run(paths=[good, empty])

    assert result.total == 2
    assert result.failed == 1
    assert result.status == "failed"

    latest = EvalStore(settings.paths.db_path).latest_run(suite_prefix="artifact")
    assert latest is not None
    assert latest["eval_run_id"] == result.eval_run_id
    assert len(latest["cases"]) == 2

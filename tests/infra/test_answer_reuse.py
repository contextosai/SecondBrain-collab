"""`sb ask` repeats an earlier answer only while it would still be right."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.providers import register_provider
from brain.providers.base import ProviderResult

runner = CliRunner()


class _Model:
    """Says which provider it is, how often it was asked, or that it is down."""

    def __init__(self, name: str) -> None:
        self.name = self.model = name
        self.calls = 0
        self.down = False

    def generate(self, *args, **kwargs) -> ProviderResult:
        self.calls += 1
        if self.down:
            raise ConnectionError("model is not running")
        return ProviderResult(text=f"Answer {self.calls} from {self.name}.")


@pytest.fixture
def models(test_env, monkeypatch):
    monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
    models = {name: _Model(name) for name in ("openai", "anthropic")}
    for name, model in models.items():
        register_provider(name, lambda _model, model=model: model)
    note = test_env["vault"] / "launch.md"
    note.write_text("# Launch plan\n\nThe launch date is 2 February.\n", encoding="utf-8")
    assert runner.invoke(app, ["ingest", str(note)]).exit_code == 0
    return models


def _ask(question: str = "Who runs the launch?", *, provider: str = "openai") -> str:
    result = runner.invoke(app, ["ask", question, "--provider", provider])
    assert result.exit_code == 0, result.output
    return result.output


def test_nothing_changed_so_the_model_is_not_asked_again(models):
    first = _ask()
    calls = models["openai"].calls
    second = _ask()

    assert models["openai"].calls == calls
    answer = next(line for line in first.splitlines() if "from openai" in line)
    assert answer in second


def test_editing_a_note_asks_again(models, test_env):
    _ask()
    calls = models["openai"].calls
    note = test_env["vault"] / "launch.md"
    note.write_text("# Launch plan\n\nThe launch date is 9 March 2027.\n", encoding="utf-8")

    _ask()
    assert models["openai"].calls > calls, "answered from the note as it was before the edit"

    calls = models["openai"].calls
    assert runner.invoke(app, ["ingest", str(note)]).exit_code == 0
    _ask()
    assert models["openai"].calls > calls, "answered from what was known before the ingest"


def test_a_failure_does_not_outlive_its_cause(models):
    models["openai"].down = True
    assert "model is not running" in _ask()

    models["openai"].down = False
    assert "from openai" in _ask()


def test_each_provider_answers_for_itself(models):
    assert "from openai" in _ask()
    assert "from anthropic" in _ask(provider="anthropic")


def test_clearing_the_cache_clears_the_one_ask_uses(models):
    _ask()
    calls = models["openai"].calls

    cleared = runner.invoke(app, ["cache", "clear"], input="y\n")
    assert "Removed 1 entry" in cleared.output

    _ask()
    assert models["openai"].calls > calls

"""What ``sb ask`` prints when it answers from the vault without a model."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from brain.cli.ask import _PASSAGE_DISPLAY_CHARS, _heuristic_answer, _passage_lines

REPO_ROOT = Path(__file__).resolve().parents[2]
OWNERS = [f"- Person {n} to finish the task that was agreed for area number {n}" for n in range(8)]


def test_every_owner_in_a_typical_list_is_shown():
    """Passages used to stop at 240 or 300 characters, partway through a list."""
    section = "## Action Items\n\n" + "\n".join(OWNERS)
    assert 300 < len(section) < _PASSAGE_DISPLAY_CHARS

    answer = _heuristic_answer("who owns what?", [{"text": section}])
    assert all(owner in answer for owner in OWNERS)
    assert "**Action Items**" in answer


def test_a_long_passage_is_cut_between_lines_and_says_so():
    lines = _passage_lines("\n".join(OWNERS * 5))
    assert lines[-1] == "…"
    assert set(lines[:-1]) <= set(OWNERS), "no line may be cut in half"
    assert sum(map(len, lines)) <= _PASSAGE_DISPLAY_CHARS + 1


def test_a_cut_code_block_cannot_swallow_the_rest_of_the_answer():
    text = "Run:\n```bash\n" + "\n".join(f"make step-{n}" for n in range(200)) + "\n```\n"
    assert not any("```" in line for line in _passage_lines(text))


@pytest.mark.parametrize(
    ("question", "asks_for_dates"),
    [
        ("When is the deadline?", True),
        ("What dates did we agree?", True),
        ("What is the latest update on Orion?", False),
        ("Which candidate did we pick?", False),
    ],
)
def test_only_questions_about_dates_are_answered_with_dates(question, asks_for_dates):
    """Any question containing "update" used to be answered "Dates found: ..."."""
    facts = [{"text": "Orion is blocked by billing. Kickoff was 2026-04-18."}]
    assert _heuristic_answer(question, facts).startswith("Dates found") is asks_for_dates


def test_missing_reranker_extra_is_one_line_not_a_traceback(monkeypatch, caplog):
    """A default install does not have it, so every question hits this."""
    from brain.retrieve import reranker

    def missing(*_args):
        raise ImportError("Install with: pip install 'secondbrain-os[reranker]'")

    monkeypatch.setattr(reranker, "_get_cross_encoder", missing)
    with caplog.at_level(logging.WARNING):
        reranker.CrossEncoderReranker()._ensure_encoder()

    (record,) = caplog.records
    assert record.exc_info is None
    assert "secondbrain-os[reranker]" in record.getMessage()


def test_install_hints_name_this_project():
    """The package is published as ``secondbrain-os``."""
    wrong = re.compile(r"""pip install ['"]?secondbrain(?!-os)\b""")
    files = [REPO_ROOT / "README.md"]
    for folder, pattern in (("brain", "*.py"), ("docs", "*.md"), ("scripts", "*")):
        files += [path for path in (REPO_ROOT / folder).rglob(pattern) if path.is_file()]
    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{number}"
        for path in files
        for number, line in enumerate(path.read_text("utf-8", errors="ignore").splitlines(), 1)
        if wrong.search(line)
    ]
    assert offenders == []

"""Passage-selection regression tests for offline keyword retrieval.

Covers https://github.com/contextosai/SecondBrain-collab/issues/10: offline
search locates the correct meeting note but returns a passage that stops before
the section answering the question.

These assert on the *text* of the returned passage, not on result counts. A
retriever that returns five confident hits, none containing the answer, is the
exact failure reported — so "something came back" is not an oracle.

Two shipped code paths are covered, and both must be exercised explicitly:

* ``keyword_search`` shells out to ``rg`` through ``subprocess``, which resolves
  via ``PATH``. On a machine where ripgrep is not a real binary on ``PATH``
  (common: many shells expose it only as a function), it raises
  ``FileNotFoundError`` on every call and silently delegates to the fallback.
* ``_fallback_search`` is therefore the primary search for many installs, not a
  rare degraded mode.

Each test pins the ripgrep condition rather than inheriting the host's, so the
suite tests both shipped behaviours regardless of what the machine has.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.retrieve.hybrid import HybridRetriever

QUESTION = (
    "From the Platform Sync meeting on 2026-05-02, what are the action items and who owns each one?"
)

# The answer lives in the final section of the note.
OWNERS = (
    "Dev to write the rollback runbook",
    "Esha to fix the queue worker lag in staging",
    "Farid to publish the cutover window to support",
)

NOTE = """\
# Platform Sync — 2026-05-02

Attendees: Dev, Esha, Farid

## Summary

The team reviewed the migration plan and agreed the rollout can begin.

## Notes

- Dev: the migration plan needs a rollback story before we commit
- Esha: staging parity is close but the queue worker lags
- Farid: we should document the cutover window for support

## Risks

- the rollback story is undocumented
- support has not been briefed on the cutover window

## Action Items

- Dev to write the rollback runbook
- Esha to fix the queue worker lag in staging
- Farid to publish the cutover window to support
"""

# An index file that name-drops the query without answering it. In the reported
# bug the demo vault's README outranked the meeting note for exactly this reason.
README = """\
# Index

- `04_meetings/2026-05-02-platform-sync.md` - platform sync meeting notes
  covering the migration action items and who owns each one
"""


class _NullVectorStore:
    """Vector backends are optional and absent in the offline configuration."""

    def search(self, *args, **kwargs):
        return []

    def query(self, *args, **kwargs):
        return []


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    meetings = tmp_path / "04_meetings"
    meetings.mkdir(parents=True)
    (meetings / "2026-05-02-platform-sync.md").write_text(NOTE, encoding="utf-8")
    (tmp_path / "README.md").write_text(README, encoding="utf-8")
    return tmp_path


@pytest.fixture
def retriever(vault: Path) -> HybridRetriever:
    return HybridRetriever(
        vector_store=_NullVectorStore(),
        vault_path=vault,
        enable_reranker_by_default=False,
    )


@pytest.fixture
def without_ripgrep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force the ``rg``-absent condition that real installs frequently hit."""
    import subprocess

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "rg":
            raise FileNotFoundError("rg")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)


def _passage_for(results, filename: str) -> str:
    """The passage the retriever chose to show for *filename*."""
    for result in results:
        if Path(result.source_path).name == filename:
            return result.content
    return ""


def _assert_answers_question(passage: str, *, path_label: str) -> None:
    missing = [owner for owner in OWNERS if owner not in passage]
    assert not missing, (
        f"{path_label}: the passage shown for the meeting note omits the "
        f"assignments that answer the question.\n"
        f"Missing: {missing}\n"
        f"Passage shown was:\n{passage!r}"
    )


def test_fallback_search_passage_covers_action_items(retriever, without_ripgrep):
    """The fallback path must show the section that answers the question.

    It currently takes a fixed window around the *first* query word present in
    the file, so the passage is decided by document order rather than by the
    question, and a trailing "Action Items" section is unreachable.
    """
    results = retriever._fallback_search(QUESTION, 5)
    passage = _passage_for(results, "2026-05-02-platform-sync.md")
    assert passage, "the meeting note was not returned at all"
    _assert_answers_question(passage, path_label="_fallback_search")


def test_keyword_search_passage_covers_action_items(retriever):
    """The ripgrep path must show the section that answers the question.

    ``rg --max-count=3`` caps matches at the first three matching *lines* in
    file order. With common query words that budget is spent in the title and
    attendee lines, so a later section cannot be reached.
    """
    import shutil

    if shutil.which("rg") is None:
        pytest.skip("ripgrep is not on PATH; keyword_search delegates to the fallback")

    results = retriever.keyword_search(QUESTION, 5)
    passage = _passage_for(results, "2026-05-02-platform-sync.md")
    assert passage, "the meeting note was not returned at all"
    _assert_answers_question(passage, path_label="keyword_search")


def test_answering_note_outranks_an_index_that_merely_mentions_it(retriever, without_ripgrep):
    """A file that name-drops the query must not outrank the one answering it.

    ``_fallback_search`` scores ``matches / len(words)``, counting *distinct*
    query words present anywhere in the file. Term frequency, position and
    document length are ignored, so a short index entry that repeats the query's
    wording beats the document containing the answer.
    """
    results = retriever._fallback_search(QUESTION, 5)
    assert results, "no results at all"
    top = Path(results[0].source_path).name
    assert top == "2026-05-02-platform-sync.md", (
        "an index file outranked the note that answers the question; "
        f"top hit was {top!r} with score {results[0].score}"
    )


def test_query_wording_present_in_answer_is_found(retriever, without_ripgrep):
    """The sharpest case: the query quotes the answer's own words.

    "rollback runbook" appears verbatim in the Action Items section.
    """
    results = retriever._fallback_search("Who owns the rollback runbook action item?", 5)
    joined = "\n".join(result.content for result in results)
    assert "Dev to write the rollback runbook" in joined, (
        "the query contains the answer's own wording and the answer was still "
        f"not surfaced in any passage.\nPassages were:\n{joined!r}"
    )


def test_keyword_results_are_actually_ranked(retriever):
    """``_parse_rg_json`` hardcodes ``score=0.5`` for every keyword hit.

    Identical scores mean the ripgrep path performs no ranking at all; order is
    whatever ``rg`` happened to emit.
    """
    import shutil

    if shutil.which("rg") is None:
        pytest.skip("ripgrep is not on PATH; keyword_search delegates to the fallback")

    results = retriever.keyword_search(QUESTION, 5)
    if len(results) < 2:
        pytest.skip("need at least two hits to compare ranking")
    scores = {round(result.score, 6) for result in results}
    assert len(scores) > 1, (
        f"every keyword hit scored identically ({scores}); the path returns a "
        "flat default instead of a relevance score"
    )


def test_keyword_search_does_not_silently_swallow_a_ripgrep_error(retriever, monkeypatch):
    """A failing ``rg`` must not look like "nothing matched".

    ``keyword_search`` catches only ``TimeoutExpired`` and ``FileNotFoundError``.
    Any other non-zero exit falls past ``if result.returncode == 0`` and returns
    ``[]``, so a broken or sandbox-blocked ripgrep is reported to the user as an
    empty vault. ``AGENTS.md`` requires failing visibly.
    """
    import subprocess

    class _Failed:
        returncode = 2
        stdout = ""
        stderr = "rg: error: simulated failure"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Failed())

    results = retriever.keyword_search(QUESTION, 5)
    assert results, (
        "ripgrep exited 2 (error, not 'no match') and keyword_search returned an "
        "empty list with no fallback and no warning"
    )

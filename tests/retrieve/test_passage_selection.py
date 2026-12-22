"""Passage-selection regression tests for offline keyword retrieval.

Covers https://github.com/contextosai/SecondBrain-collab/issues/10: offline
search locates the correct meeting note but returns a passage that stops before
the section answering the question.

These assert on the *text* of the returned passage, not on result counts. A
retriever that returns five confident hits, none containing the answer, is the
exact failure reported — so "something came back" is not an oracle.

Files are found in two ways: by ripgrep when it is on ``PATH``, and otherwise by
reading every note. Many installs only ever take the second route. The two used
to have separate passage selection, broken in different ways, so the tests cover
both and require them to agree.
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
    """The passage must be the section that answers the question.

    It used to be a fixed window around the *first* query word in the file, so
    document order decided, and a trailing "Action Items" section was unreachable.
    """
    results = retriever._fallback_search(QUESTION, 5)
    passage = _passage_for(results, "2026-05-02-platform-sync.md")
    assert passage, "the meeting note was not returned at all"
    _assert_answers_question(passage, path_label="_fallback_search")


def test_keyword_search_passage_covers_action_items(retriever):
    """The same, with a real ripgrep.

    The passage used to be the first three matching *lines* of the file. Common
    query words spent that budget on the title and attendees.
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

    Counting distinct query words anywhere in a file rewards an index entry that
    repeats the question's wording. Words in a title or heading count for more.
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
    """Every ripgrep hit used to score exactly 0.5, in the order rg printed them."""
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

    ripgrep exits 2 when anything goes wrong, even one unreadable note among
    thousands. That used to be reported as an empty vault.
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


@pytest.fixture
def fake_ripgrep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer ``rg --files-with-matches --null`` the way ripgrep does."""
    import re
    import subprocess

    def run(cmd, **_kwargs):
        pattern, root = re.compile(cmd[cmd.index("-e") + 1], re.IGNORECASE), Path(cmd[-1])
        hits = [
            str(path).encode()
            for path in root.rglob(cmd[cmd.index("-g") + 1])
            if pattern.search(path.read_text(encoding="utf-8", errors="ignore"))
        ]
        output = b"".join(hit + b"\0" for hit in hits)
        return subprocess.CompletedProcess(cmd, 0 if hits else 1, output, b"")

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize(
    "question",
    [QUESTION, "Who owns the rollback runbook?", "platform-sync", "nothing matches xyzzy"],
)
def test_results_do_not_depend_on_ripgrep_being_installed(retriever, fake_ripgrep, question):
    with_ripgrep = retriever.keyword_search(question, 5)
    assert with_ripgrep == retriever._fallback_search(question, 5)


def test_gitignored_notes_are_still_found(retriever, vault):
    """People keep private notes out of git. They still expect to find them."""
    import shutil
    import subprocess

    if shutil.which("rg") is None:
        pytest.skip("needs a real ripgrep: only it reads .gitignore")
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    (vault / ".gitignore").write_text("private/\n", encoding="utf-8")
    (vault / "private").mkdir()
    (vault / "private" / "salary.md").write_text("# Salary review\n\nDue in June.\n")

    results = retriever.keyword_search("salary review", 5)
    assert [Path(r.source_path).name for r in results[:1]] == ["salary.md"]


def _write(vault: Path, name: str, text: str) -> None:
    (vault / name).parent.mkdir(parents=True, exist_ok=True)
    (vault / name).write_text(text, encoding="utf-8")


def _top(retriever: HybridRetriever, question: str):
    results = retriever._fallback_search(question, 5)
    assert results, "nothing found"
    return results[0]


def test_deleted_notes_are_not_searched(retriever, vault):
    _write(vault, ".trash/budget.md", "# Budget\n\nCut the contractor budget.\n")
    assert retriever._fallback_search("contractor budget", 5) == []


def test_note_titled_only_by_its_file_name(retriever, vault):
    """Obsidian titles notes by file name, so many have no heading at the top."""
    _write(vault, "2026-05-09-pricing-review.md", "## Action Items\n\n- Dev to update the sheet\n")
    top = _top(retriever, "What are the action items from the pricing review on 2026-05-09?")
    assert "Dev to update the sheet" in top.content


def test_dates_are_matched_whole(retriever, vault):
    for day in ("2026-05-08", "2026-05-09"):
        _write(vault, f"{day}-standup.md", f"# Standup {day}\n\n## Blockers\n\n- item for {day}\n")
    assert "item for 2026-05-08" in _top(retriever, "blockers in the standup on 2026-05-08").content


@pytest.mark.parametrize(
    ("question", "sentence"),
    [
        ("What is blocking the launch?", "Current blocker: the launch checklist"),
        ("What are our launch priorities?", "Launch priority: stability"),
        ("Q3 goals?", "Goals for Q3: ship"),
        ("製品会議", "昨日の製品会議のメモ"),
    ],
)
def test_related_word_forms_are_found(retriever, vault, question, sentence):
    _write(vault, "note.md", f"# Note\n\n{sentence}\n")
    assert sentence in _top(retriever, question).content


def test_note_with_broken_frontmatter_is_still_searchable(retriever, vault):
    _write(vault, "template.md", "---\ntitle: {{title}}: x: y\n---\n\nThe zeppelin policy.\n")
    assert "zeppelin policy" in _top(retriever, "zeppelin").content


def test_scores_are_comparable_and_ordered(retriever):
    scores = [r.score for r in retriever._fallback_search(QUESTION, 5)]
    assert scores == sorted(scores, reverse=True)
    assert all(0.0 < score <= 1.0 for score in scores)


def test_repeated_text_is_shown_once_and_cites_the_original(retriever, vault, without_ripgrep):
    """``sb ingest`` files a copy of each note it processes, named after the original."""
    note = vault / "04_meetings" / "2026-05-02-platform-sync.md"
    note.with_name(f"2026-12-22_{note.stem}_0aced8da.md").write_text(NOTE, encoding="utf-8")

    results = retriever.search(QUESTION, top_k=5)
    answers = [r for r in results if OWNERS[0] in r.content]
    assert [Path(r.source_path).name for r in answers] == [note.name]


MEETINGS = {
    "Product Sync": ("2026-04-19", "rewrite the quickstart", "the README covers too much"),
    "Billing Review": ("2026-04-21", "replace the retry queue", "retries are noisy"),
    "Security Review": ("2026-04-24", "enable hardware keys", "two vendors have no DPA"),
    "Support Triage": ("2026-04-28", "answer the export tickets", "response time slipped"),
    "Launch Planning": ("2026-04-30", "book the webinar", "the date is a holiday"),
    "Partner Call": ("2026-05-05", "send the checklist", "their API limits are unknown"),
}


@pytest.mark.parametrize("meeting", MEETINGS)
def test_the_right_one_of_many_similar_notes(tmp_path, meeting):
    """Real vaults are full of notes with the same people and the same headings."""
    for name, (date, task, risk) in MEETINGS.items():
        _write(
            tmp_path,
            f"{date}-{name.lower().replace(' ', '-')}.md",
            f"# {name} — {date}\n\nAttendees: Alice, Ben, Cara\n\n## Notes\n\n- Alice: status\n\n"
            f"## Risks\n\n- {risk}\n\n## Action Items\n\n- Alice to {task}\n",
        )
    retriever = HybridRetriever(_NullVectorStore(), tmp_path, enable_reranker_by_default=False)
    date, task, risk = MEETINGS[meeting]

    owners = _top(retriever, f"From the {meeting} on {date}, what are the action items?")
    assert f"Alice to {task}" in owners.content
    assert risk in _top(retriever, f"What risks came up in the {meeting}?").content

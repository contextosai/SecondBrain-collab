"""After a note is edited, only what it says now is in use."""

from __future__ import annotations

import subprocess

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.cli.ingest import _run_repo_capture_ingest
from brain.config import get_settings
from brain.ingest.artifact_store import ArtifactStore
from brain.ingest.git_ingest import GitIngestOptions
from brain.memory import MemoryStore
from brain.memory.store import FORGET_SOURCE_CHANGED

runner = CliRunner()

OLD = "The launch date is 2 February."
NEW = "The launch date is 9 March."
SAME = "The venue is the Harbour Hall."


@pytest.fixture
def vault(test_env):
    for path in test_env["vault"].glob("*.md"):
        path.unlink()
    return test_env["vault"]


def _write(vault, *sentences: str, name: str = "launch.md"):
    note = vault / name
    note.write_text("# Launch plan\n\n" + "\n\n".join(sentences) + "\n", encoding="utf-8")
    return note


def _ingest(path) -> str:
    result = runner.invoke(app, ["ingest", str(path)])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def _facts() -> set[str]:
    store = MemoryStore(get_settings().paths.db_path)
    return {
        memory.content.rstrip(".")
        for memory in store.ltm_list(limit=200)
        if not memory.is_forgotten
    }


def _statements() -> set[str]:
    artifacts = ArtifactStore(get_settings().paths.db_path).list_artifacts(limit=200)
    return {artifact.body.rstrip(".") for artifact in artifacts}


def _filed(vault, text: str) -> list[str]:
    """Visible notes other than the source that contain *text*."""
    return [
        path.name
        for path in vault.rglob("*.md")
        if ".trash" not in path.parts and path.parent != vault and text in path.read_text("utf-8")
    ]


def test_the_old_version_is_withdrawn(vault):
    _ingest(_write(vault, OLD, SAME))
    assert OLD.rstrip(".") in _facts()

    output = _ingest(_write(vault, NEW, SAME))

    assert NEW.rstrip(".") in _facts()
    assert OLD.rstrip(".") not in _facts() | _statements()
    assert _filed(vault, OLD) == []
    assert _filed(vault, NEW)
    assert "Moved 1 outdated copies of edited notes to .trash" in output


def test_what_the_note_still_says_stays_known(vault):
    _ingest(_write(vault, OLD, SAME))
    _ingest(_write(vault, NEW, SAME))

    assert SAME.rstrip(".") in _facts()


def test_what_another_note_says_stays_known(vault):
    _ingest(_write(vault, OLD))
    _ingest(_write(vault, OLD, SAME, name="minutes.md"))
    _ingest(_write(vault, NEW))

    assert OLD.rstrip(".") in _facts()


def test_nothing_is_lost(vault):
    """The copy goes to the trash and the memory is marked, not deleted."""
    _ingest(_write(vault, OLD))
    _ingest(_write(vault, NEW))

    assert any(OLD in path.read_text("utf-8") for path in (vault / ".trash").glob("*.md"))
    store = MemoryStore(get_settings().paths.db_path)
    reasons = {m.forget_reason for m in store.ltm_list(limit=200)}
    assert FORGET_SOURCE_CHANGED in reasons


def test_a_copy_the_user_edited_is_left_alone(vault):
    _ingest(_write(vault, OLD))
    [name] = _filed(vault, OLD)
    copy = next(vault.rglob(name))
    copy.write_text(copy.read_text("utf-8") + "\nMy own remark.\n", encoding="utf-8")

    output = _ingest(_write(vault, NEW))

    assert copy.is_file()
    assert "Kept 1 outdated copies" in output


def test_a_pinned_memory_is_left_alone(vault):
    _ingest(_write(vault, OLD))
    store = MemoryStore(get_settings().paths.db_path)
    memory = next(m for m in store.ltm_list(limit=200) if m.content.startswith("The launch"))
    store.ltm_edit(memory.memory_id, pinned=True)

    _ingest(_write(vault, NEW))

    assert not store.ltm_get(memory.memory_id).is_forgotten


def test_changing_a_note_back_works(vault):
    """The first text was seen before, but it is not a duplicate of anything in use."""
    _ingest(_write(vault, OLD))
    _ingest(_write(vault, NEW))
    _ingest(_write(vault, OLD))

    assert OLD.rstrip(".") in _facts()
    assert NEW.rstrip(".") not in _facts() | _statements()
    assert len(_filed(vault, OLD)) == 1
    assert _filed(vault, NEW) == []


def test_a_memory_the_user_forgot_does_not_come_back(vault):
    _ingest(_write(vault, OLD))
    store = MemoryStore(get_settings().paths.db_path)
    memory = next(m for m in store.ltm_list(limit=200) if m.content.startswith("The launch"))
    store.ltm_forget(memory.memory_id, reason="not true")

    _ingest(_write(vault, OLD, SAME))

    assert store.ltm_get(memory.memory_id).is_forgotten


def test_a_changed_file_in_a_repository(vault, tmp_path):
    repo = tmp_path / "handbook"
    repo.mkdir()

    def commit(sentence: str) -> None:
        _write(repo, sentence, SAME)
        for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "docs"]):
            identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(["git", *identity, *command], cwd=repo, check=True)
        _run_repo_capture_ingest(str(repo), force=False, git_options=GitIngestOptions(depth=0))

    commit(OLD)
    commit(NEW)

    assert {NEW.rstrip("."), SAME.rstrip(".")} <= _facts()
    assert OLD.rstrip(".") not in _facts() | _statements()
    assert _filed(vault, OLD) == []


def test_an_unchanged_note_is_untouched(vault):
    note = _write(vault, OLD)
    _ingest(note)
    before = {path: path.read_text("utf-8") for path in vault.rglob("*.md")}

    result = runner.invoke(app, ["ingest", str(note), "--force"])

    assert result.exit_code == 0
    assert {path: path.read_text("utf-8") for path in vault.rglob("*.md")} == before
    assert OLD.rstrip(".") in _facts()

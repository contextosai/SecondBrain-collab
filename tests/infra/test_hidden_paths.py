"""What counts as "hidden" must depend on the files, not on where the root lives.

The same copy-pasted check (``any(part.startswith(".") for part in path.parts)``)
used to run over absolute paths in about ten readers. Under a dotted ancestor it
matched every file, so each reader returned nothing and reported success. That is
not an exotic layout: ``make setup`` puts the demo vault in
``.secondbrain/demo_vault`` and the default state directory is ``~/.secondbrain``.

``sb ingest`` had the opposite fault. It never applied ``ingest.skip_hidden``, so
notes a person had deleted into ``.trash/`` came back as active memories.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.ingest.reindex_integrity import ReindexIntegrityService
from brain.ingest.service import IngestOptions, IngestService
from brain.utils.hidden_paths import is_hidden_path

REPO_ROOT = Path(__file__).resolve().parents[2]


class _Stores:
    """In-memory stand-in for the vector, file-hash and event stores."""

    def __init__(self) -> None:
        self.chunks: dict[str, int] = {}
        self.hashes: dict[str, SimpleNamespace] = {}

    # vector store
    def add_chunks(self, chunks) -> int:
        for chunk in chunks:
            path = str(chunk.source_path)
            self.chunks[path] = self.chunks.get(path, 0) + 1
        return len(chunks)

    def delete_by_path(self, path: str) -> int:
        return self.chunks.pop(str(path), 0)

    def count_by_path(self, path: str) -> int:
        return self.chunks.get(str(path), 0)

    # file-hash store
    def compute_hash(self, path) -> str:
        return "h"

    def needs_update(self, path) -> tuple[bool, str]:
        return str(path) not in self.hashes, "h"

    def record_ingest(self, path, content_hash, chunk_count) -> None:
        self.hashes[str(path)] = SimpleNamespace(chunk_count=chunk_count)

    def get_record(self, path):
        return self.hashes.get(str(path))

    def get_all_tracked_paths(self) -> list[str]:
        return list(self.hashes)

    def remove_path(self, path) -> bool:
        return self.hashes.pop(str(path), None) is not None

    # event log
    def log_ingest(self, **_kwargs) -> None:
        pass


@pytest.fixture
def stores() -> _Stores:
    return _Stores()


@pytest.fixture
def service(stores: _Stores) -> IngestService:
    return IngestService(stores, stores, stores)


def _options(**overrides) -> IngestOptions:
    return IngestOptions(supported_extensions=(".md",), force_index=True, **overrides)


def _configure_vault(monkeypatch: pytest.MonkeyPatch, vault: Path) -> None:
    settings = SimpleNamespace(paths=SimpleNamespace(vault=vault))
    monkeypatch.setattr("brain.config.get_settings", lambda: settings)


def _seed_project(root: Path) -> Path:
    """One visible and one hidden copy of everything the readers look for."""
    for folder in (root / "src", root / ".trash"):
        folder.mkdir(parents=True)
        (folder / "mod.py").write_text("import os\n\n\ndef target():\n    return os\n")
        (folder / "note.md").write_text("---\nstatus: draft\n---\n# Plan\n\ntarget 2026-01-02\n")
    return root


@pytest.mark.parametrize(
    ("path", "root", "hidden"),
    [
        ("/home/u/vault/note.md", "/home/u/vault", False),
        ("/home/u/vault/.trash/note.md", "/home/u/vault", True),
        ("/home/u/vault/.draft.md", "/home/u/vault", True),
        # The root's own location is irrelevant...
        ("/repo/.secondbrain/demo_vault/note.md", "/repo/.secondbrain/demo_vault", False),
        ("/repo/.secondbrain/demo_vault/.obsidian/x.md", "/repo/.secondbrain/demo_vault", True),
        # ...but it only vouches for what is inside it.
        ("/home/u/.ssh/config", "/home/u/vault", True),
        ("/home/u/.ssh/config", None, True),
        ("/home/u/docs/note.md", None, False),
        # Relative navigation is not a dot-file.
        ("../notes/note.md", None, False),
    ],
)
def test_only_components_below_the_root_make_a_path_hidden(path, root, hidden):
    assert is_hidden_path(Path(path), Path(root) if root else None) is hidden


def _definitions(root: Path) -> int:
    from brain.agent.toolsets.code import _find_definition

    return len(_find_definition({"symbol": "target", "path": str(root)})["definitions"])


def _references(root: Path) -> int:
    from brain.agent.toolsets.code import _find_references

    found = _find_references({"symbol": "target", "path": str(root)})
    return int(found["definition"] is not None) + found["count"]


def _grep_files(root: Path) -> int:
    from brain.agent.toolsets.code import _grep_codebase

    return _grep_codebase({"pattern": "def target", "path": str(root)})["files_with_matches"]


def _outcome_notes(root: Path) -> int:
    from brain.outcomes.miner import _iter_notes

    return len(list(_iter_notes(root)))


def _prompt_overrides(root: Path) -> int:
    from brain.prompts.store import _iter_override_spec_paths

    return len(_iter_override_spec_paths(root))


def _obsidian_notes(root: Path) -> int:
    from brain.connectors.obsidian import ObsidianConnector

    return len(ObsidianConnector(vault_path=root).list_notes())


@pytest.mark.parametrize(
    "reader",
    [_definitions, _references, _grep_files, _outcome_notes, _prompt_overrides, _obsidian_notes],
)
def test_readers_ignore_where_the_root_lives(reader, tmp_path):
    visible = reader(_seed_project(tmp_path / "projects" / "app"))
    # ``.trash`` sits above the second root here, and is also a name readers skip.
    dotted = reader(_seed_project(tmp_path / ".trash" / "app"))

    assert visible > 0, "the reader found nothing even under an ordinary root"
    assert dotted == visible


def test_readers_still_skip_hidden_children(tmp_path):
    root = _seed_project(tmp_path / "app")
    assert _definitions(root) == 1
    assert _grep_files(root) == 1
    assert _outcome_notes(root) == 1


def test_configured_vault_is_indexed_even_under_a_dotted_directory(service, monkeypatch, tmp_path):
    """The layout ``make setup`` creates. Callers do not have to opt in."""
    vault = _seed_project(tmp_path / ".secondbrain" / "demo_vault")
    _configure_vault(monkeypatch, vault)

    summary = service.ingest_path(vault, _options())
    assert (summary.indexed_count, summary.skipped_hidden) == (1, 1)

    single = service.ingest_path(vault / "src" / "note.md", _options(force=True))
    assert single.indexed_count == 1


@pytest.mark.parametrize("target", [".aws/credentials", ".aws/notes.md", ".aws"])
def test_agent_supplied_path_outside_the_vault_stays_closed(service, monkeypatch, tmp_path, target):
    """Only the vault, or a directory a person chose, is exempt from the check.

    Callers that pass on a path from an agent or the network leave
    ``trusted_root`` unset, and a dotted ancestor keeps excluding the file.
    """
    _configure_vault(monkeypatch, tmp_path / "vault")
    (tmp_path / ".aws").mkdir()
    (tmp_path / ".aws" / "credentials").write_text("aws_secret_access_key = example\n")
    (tmp_path / ".aws" / "notes.md").write_text("# Keys\n\nrotation notes\n")

    summary = service.ingest_path(tmp_path / target, _options())
    assert summary.indexed_count == 0
    assert summary.skipped_hidden == 1


def test_symlink_in_the_vault_does_not_open_a_dotted_directory(service, monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    _configure_vault(monkeypatch, vault)
    (tmp_path / ".private").mkdir()
    (tmp_path / ".private" / "keys.md").write_text("# Keys\n\nsecret\n")
    (vault / "link.md").symlink_to(tmp_path / ".private" / "keys.md")

    assert service.ingest_path(vault, _options()).indexed_count == 0


def test_directory_a_person_typed_is_honoured(service, monkeypatch, tmp_path):
    _configure_vault(monkeypatch, tmp_path / "vault")
    notes = _seed_project(tmp_path / ".notes")

    assert service.ingest_path(notes, _options()).indexed_count == 0
    assert service.ingest_path(notes, _options(trusted_root=notes)).indexed_count == 1


def test_mcp_resource_snapshot_under_the_state_directory_is_indexed(service, tmp_path):
    """Snapshots are written to ``<state_dir>/mcp_resources``.

    The default state directory is ``~/.secondbrain/state``, so every snapshot
    used to be stored and then skipped.
    """
    from brain.config import Settings
    from brain.mcp.context import MCPContextIngestor

    settings = Settings()
    settings.paths.state_dir = tmp_path / ".secondbrain" / "state"
    ingestor = MCPContextIngestor(settings=settings, ingest_service=service)

    result = ingestor.ingest_resource(
        server="docs", uri="memo://roadmap", payload={"text": "The roadmap ships in June."}
    )
    assert result.ingest_summary["indexed_count"] == 1


def test_reindex_verify_is_clean_after_reindex_when_the_vault_has_hidden_files(service, tmp_path):
    """Verify listed skipped files as drift that repair could never clear.

    ``sb reindex verify`` then failed for good, while ``repair`` kept claiming
    it had repaired the file.
    """
    vault = _seed_project(tmp_path / "vault")
    options = _options(trusted_root=vault, incremental=False, force=True)
    service.ingest_path(vault, options)

    report = ReindexIntegrityService(service).verify(vault, options)
    assert report.drifted == []


class TestSbIngest:
    """``sb ingest`` runs the capture pipeline, which has its own file walk."""

    @pytest.fixture
    def ingest(self, monkeypatch, tmp_path):
        from brain.cli import ingest as cli

        captured: list[Path] = []

        def fake_capture(path, **_kwargs):
            captured.append(Path(path))
            raise RuntimeError("stop after file selection")

        monkeypatch.setattr("brain.ingest.adapters.file_import.capture_from_file", fake_capture)
        stores = _Stores()
        for name in ("get_event_log", "get_vector_store", "get_file_hash_store"):
            monkeypatch.setattr(cli, name, lambda: stores)
        monkeypatch.setattr("brain.cli._factory.get_capture_store", lambda: stores)

        def run(path: Path):
            summary = cli._run_capture_ingest(
                path,
                recursive=True,
                force=True,
                project=None,
                tags=[],
                meeting=False,
                defer=True,
            )
            return captured, summary

        return run

    def test_deleted_notes_in_trash_are_left_alone(self, ingest, tmp_path):
        vault = _seed_project(tmp_path / ".secondbrain" / "vault")
        captured, summary = ingest(vault)

        assert [p.relative_to(vault.resolve()).as_posix() for p in captured] == ["src/note.md"]
        assert summary.skipped_hidden == 1, "the skipped file must be reported, not dropped"

    def test_hidden_file_named_explicitly_is_still_read(self, ingest, tmp_path):
        note = tmp_path / ".scratch.md"
        note.write_text("# Scratch\n")
        captured, _ = ingest(note)
        assert [p.name for p in captured] == [".scratch.md"]


def test_nobody_reintroduces_the_absolute_path_check():
    """The check was copied into about ten modules before anyone noticed."""
    copied = re.compile(
        r"""startswith\(["']\.["']\)\s+for\s+\w+\s+in\s+(?P<subject>[\w.()]+)\.parts"""
    )
    offenders = [
        f"{source.relative_to(REPO_ROOT)}:{number}"
        for source in sorted((REPO_ROOT / "brain").rglob("*.py"))
        for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1)
        if (match := copied.search(line))
        and match["subject"] != "rel"
        and "relative_to(" not in match["subject"]
    ]
    assert offenders == [], "use brain.utils.hidden_paths.is_hidden_path(path, root) instead"

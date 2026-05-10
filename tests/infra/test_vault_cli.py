from __future__ import annotations
import pytest

import sqlite3
from types import SimpleNamespace

from typer.testing import CliRunner

from brain.cli import app
from brain.cli import vault_cmd
from brain.config import get_settings
from brain.graph import PeopleGraphService
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _StaticVaultProvider:
    def __init__(self, response_text: str):
        self._response_text = response_text

    def generate(self, messages, tools):  # noqa: ANN001
        _ = (messages, tools)
        return SimpleNamespace(text=self._response_text)


def test_extract_names_llm_filters_non_person_results() -> None:
    provider = _StaticVaultProvider(
        '["Alice Example", "Agent Focus", "oncall", "Alice Example", "Bob Stone"]'
    )

    names = vault_cmd._extract_names_llm("# Notes\n\nAlice Example met Bob Stone.\n", provider)

    assert names == ["Alice Example", "Bob Stone"]


def test_vault_sync_people_filters_llm_garbage_names(monkeypatch, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    notes_dir = settings.paths.vault / "notes"
    notes_dir.mkdir(exist_ok=True)
    (notes_dir / "2026-04-14_people-sync_abcd1234.md").write_text(
        "\n".join(
            [
                "---",
                "note_type: note",
                "created_at: 2026-04-14T10:00:00Z",
                "---",
                "# Team Sync",
                "",
                "Alice Example reviewed the rollout with Agent Focus and oncall.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "brain.cli._helpers._get_provider",
        lambda _settings: _StaticVaultProvider(
            '["Alice Example", "Agent Focus", "oncall", "Decision Required"]'
        ),
    )
    monkeypatch.setattr(
        "brain.profile.model.load_profile",
        lambda _vault_root: SimpleNamespace(
            name="Test User",
            email="user@example.com",
            timezone="Asia/Kolkata",
            team="Data Platform",
            accounts={"github": "test-user", "slack": "U12345"},
            preferences={"language": "English"},
        ),
    )

    result = runner.invoke(app, ["vault", "sync-people"])

    assert result.exit_code == 0

    knowledge_db = settings.paths.db_path.parent / "knowledge.db"
    with sqlite3.connect(str(knowledge_db)) as conn:
        person_rows = conn.execute(
            """
            SELECT display_name
            FROM persons
            ORDER BY display_name ASC
            """
        ).fetchall()
        candidate_rows = conn.execute(
            """
            SELECT candidate_kind, owner_text
            FROM person_merge_candidates
            ORDER BY candidate_kind ASC, owner_text ASC
            """
        ).fetchall()
        self_row = conn.execute(
            """
            SELECT person_id
            FROM persons
            WHERE display_name = 'Test User'
            LIMIT 1
            """
        ).fetchone()

    assert [str(row[0]) for row in person_rows] == ["Test User"]
    assert ("person_mention", "Alice Example") in {
        (str(row[0]), str(row[1])) for row in candidate_rows
    }
    assert self_row is not None

    service = PeopleGraphService(settings.paths.db_path)
    person = service.people_get(str(self_row[0]))
    assert person is not None
    assert person["team"] == "Data Platform"
    assert person["timezone"] == "Asia/Kolkata"
    assert person["accounts"]["github"] == "test-user"
    assert person["accounts"]["slack"] == "u12345"
    assert person["preferences"]["language"] == "English"

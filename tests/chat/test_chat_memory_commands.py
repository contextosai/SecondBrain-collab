"""Focused chat memory and brain command integration tests."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from brain.cli import app
from brain.memory import Episode, EpisodicEvent, WorkingMemoryItem

from .helpers import initialized_settings, memory_store, runner

pytestmark = pytest.mark.integration


def test_chat_memory_slash_commands_basic_flow(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "auto_edit",
            "--session",
            "memory_slash_1",
        ],
        input=(
            '/memory add "prefers: vegetarian meals" --category preference --status active\n'
            "/memory list --category preference --status active\n"
            "/memory search vegetarian --status active\n"
            "/memory context vegetarian trip --session-id memory_slash_1 --debug --json\n"
            "/memory stats\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Added memory:" in result.stdout
    assert "Long-Term Memories" in result.stdout
    assert "Memory Search" in result.stdout
    assert '"formatted_text"' in result.stdout
    assert '"selected_count"' in result.stdout
    assert "ltm_total" in result.stdout

    store = memory_store()
    rows = store.ltm_search_fts("vegetarian", top_k=10, category="preference", status="active")
    assert rows


def test_chat_brain_slash_demo_flow(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "auto_edit",
            "--session",
            "brain_slash_demo_1",
        ],
        input=(
            "/brain demo --json\n"
            '/brain enqueue "updated_at migration mismatch" --query "why updated_at missing" --json\n'  # noqa: E501
            "/brain queue --json\n"
            "/brain run --dry-run --json\n"
            "/brain chief --dry-run --json\n"
            "/brain dream --dry-run --json\n"
            '/brain insights --query "migration updated_at" --json\n'
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert '"step": 1' in result.stdout
    assert '"queue_id": "rq_' in result.stdout
    assert '"topic": "updated_at migration mismatch"' in result.stdout
    assert '"dry_run": true' in result.stdout
    assert '"method": "heuristic"' in result.stdout


def test_chat_memory_slash_operational_commands(test_env):
    _ = test_env
    initialized_settings()
    store = memory_store()
    store.wm_upsert(
        WorkingMemoryItem(
            session_id="memory_slash_ops",
            memory_type="intent",
            key="goal",
            content="Draft a concise trip plan.",
            confidence=0.8,
        )
    )
    episode = store.ep_create(
        Episode(
            episode_id="ep_memory_slash_ops",
            episode_type="session",
            session_id="memory_slash_ops",
            title="Memory slash ops test",
        )
    )
    store.ee_append(
        EpisodicEvent(
            event_id="ee_memory_slash_ops",
            episode_id=episode.episode_id,
            ts=datetime.now(timezone.utc).isoformat(),
            seq_no=1,
            event_type="decision",
            actor="assistant",
            summary="Selected an itinerary structure.",
        )
    )

    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "auto_edit",
            "--session",
            "memory_slash_ops",
        ],
        input=(
            "/memory working --session-id memory_slash_ops\n"
            "/memory episodes --session-id memory_slash_ops\n"
            "/memory events --episode-id ep_memory_slash_ops\n"
            "/memory consolidate --session-id memory_slash_ops\n"
            "/memory maintenance --dry-run\n"
            "/memory synthesize --dry-run\n"
            "/memory dedup --dry-run\n"
            "/memory decay --dry-run\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Working Memory (memory_slash_ops)" in result.stdout
    assert "Episodes" in result.stdout
    assert "Episodic Events (ep_memory_slash_ops)" in result.stdout
    assert "Consolidated session: memory_slash_ops" in result.stdout
    assert "Maintenance complete: dry_run=true" in result.stdout
    assert "Dry-run diff" in result.stdout
    assert "Synthesis complete:" in result.stdout
    assert "Dedup preview:" in result.stdout
    assert "Decay complete:" in result.stdout


def test_chat_memory_slash_export_import_round_trip(test_env):
    temp_dir = test_env["temp_dir"]
    export_path = temp_dir / "memory-slash-export.json"

    first = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "auto_edit",
            "--session",
            "memory_slash_export",
        ],
        input=(
            '/memory add "prefers: itinerary checklists" --category preference --status active\n'
            f"/memory export --file {export_path} --format json --include-working --include-episodes\n"  # noqa: E501
            "/exit\n"
        ),
    )
    assert first.exit_code == 0
    assert "Exported memory snapshot:" in first.stdout
    assert export_path.exists()

    exported = json.loads(export_path.read_text(encoding="utf-8"))
    assert isinstance(exported, dict)
    memory_ids = [str(row.get("memory_id", "")) for row in exported.get("long_term_memories", [])]
    assert memory_ids

    store = memory_store()
    for memory_id in memory_ids:
        if memory_id:
            try:
                store.ltm_delete(memory_id)
            except ValueError:
                pass

    second = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "auto_edit",
            "--session",
            "memory_slash_export",
        ],
        input=(
            f"/memory import {export_path} --yes\n/memory search itinerary --status active\n/exit\n"
        ),
    )
    assert second.exit_code == 0
    assert "Import complete:" in second.stdout
    assert "Memory Search" in second.stdout


def test_chat_memory_mutating_slash_commands_blocked_in_plan_mode(test_env):
    temp_dir = test_env["temp_dir"]
    import_path = temp_dir / "memory-import-plan-mode.json"
    import_path.write_text('{"long_term_memories":[],"memory_links":[]}', encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "memory_slash_plan_block",
        ],
        input=(
            '/memory add "prefers: concise updates" --category preference\n'
            "/memory delete ltm_missing\n"
            "/memory dedup\n"
            "/memory consolidate\n"
            f"/memory import {import_path} --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /memory add." in result.stdout
    assert "Plan mode blocks mutating commands like /memory delete." in result.stdout
    assert "Plan mode blocks mutating commands like /memory dedup." in result.stdout
    assert "Plan mode blocks mutating commands like /memory consolidate." in result.stdout
    assert "Plan mode blocks mutating commands like /memory import." in result.stdout

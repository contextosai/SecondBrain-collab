"""CLI smoke tests for memory commands."""

from __future__ import annotations

import json
import sqlite3

from brain.cli import app
from brain.memory import Episode, EpisodicEvent, WorkingMemoryItem

from tests.memory.helpers import database_path, initialized_settings, memory_store, runner


def _payload(stdout: str) -> dict:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def test_memory_cli_add_list_search_show_delete(test_env):
    _ = test_env

    add = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers vegetarian options while traveling.",
            "--category",
            "preference",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)
    memory_id = str(added["memory_id"])

    listed = runner.invoke(app, ["memory", "list", "--json"])
    assert listed.exit_code == 0
    listed_payload = _payload(listed.stdout)
    ids = {str(row.get("memory_id", "")) for row in listed_payload.get("memories", [])}
    assert memory_id in ids

    searched = runner.invoke(app, ["memory", "search", "vegetarian", "--json"])
    assert searched.exit_code == 0
    search_payload = _payload(searched.stdout)
    search_ids = {str(row.get("memory_id", "")) for row in search_payload.get("results", [])}
    assert memory_id in search_ids

    shown = runner.invoke(app, ["memory", "show", memory_id, "--json"])
    assert shown.exit_code == 0
    show_payload = _payload(shown.stdout)
    assert show_payload["memory"]["memory_id"] == memory_id

    pinned = runner.invoke(app, ["memory", "pin", memory_id, "--json"])
    assert pinned.exit_code == 0
    pin_payload = _payload(pinned.stdout)
    assert pin_payload["pinned"] is True

    unpinned = runner.invoke(app, ["memory", "unpin", memory_id, "--json"])
    assert unpinned.exit_code == 0
    unpin_payload = _payload(unpinned.stdout)
    assert unpin_payload["pinned"] is False

    deleted = runner.invoke(app, ["memory", "delete", memory_id, "--confirm", "--json"])
    assert deleted.exit_code == 0
    delete_payload = _payload(deleted.stdout)
    assert delete_payload["deleted"] == memory_id


def test_memory_cli_maintenance_dry_run_json(test_env):
    _ = test_env

    seed = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers concise executive summaries.",
            "--category",
            "preference",
            "--json",
        ],
    )
    assert seed.exit_code == 0

    maintenance = runner.invoke(
        app,
        [
            "memory",
            "maintenance",
            "--dry-run",
            "--json",
        ],
    )
    assert maintenance.exit_code == 0
    payload = _payload(maintenance.stdout)
    assert payload.get("dry_run") is True
    assert "synthesis" in payload
    assert "decay" in payload


def test_memory_cli_working_and_episodes_json(test_env):
    _ = test_env

    # Build a session episode via consolidate.
    consolidated = runner.invoke(
        app,
        [
            "memory",
            "consolidate",
            "--session-id",
            "mem_cli_session",
            "--json",
        ],
    )
    assert consolidated.exit_code == 0
    consolidated_payload = _payload(consolidated.stdout)
    assert consolidated_payload["episode"]["session_id"] == "mem_cli_session"

    working = runner.invoke(
        app,
        [
            "memory",
            "working",
            "--session-id",
            "mem_cli_session",
            "--json",
        ],
    )
    assert working.exit_code == 0
    working_payload = _payload(working.stdout)
    assert "count" in working_payload
    assert "items" in working_payload

    episodes = runner.invoke(app, ["memory", "episodes", "--json"])
    assert episodes.exit_code == 0
    episodes_payload = _payload(episodes.stdout)
    assert episodes_payload.get("count", 0) >= 1
    first_episode_id = str(episodes_payload["episodes"][0]["episode_id"])

    events = runner.invoke(
        app,
        [
            "memory",
            "events",
            "--episode-id",
            first_episode_id,
            "--json",
        ],
    )
    assert events.exit_code == 0
    events_payload = _payload(events.stdout)
    assert "count" in events_payload
    assert "events" in events_payload


def test_memory_cli_context_json(test_env):
    _ = test_env
    add = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers vegetarian options for trip planning.",
            "--category",
            "preference",
            "--status",
            "active",
            "--json",
        ],
    )
    assert add.exit_code == 0
    memory_id = str(_payload(add.stdout)["memory_id"])

    context = runner.invoke(
        app,
        [
            "memory",
            "context",
            "vegetarian trip",
            "--session-id",
            "mem_cli_context",
            "--json",
        ],
    )
    assert context.exit_code == 0
    payload = _payload(context.stdout)
    assert payload["session_id"] == "mem_cli_context"
    context_payload = payload.get("context", {})
    assert "formatted_text" in context_payload
    assert "debug" in context_payload
    item_ids = {
        str(item.get("memory_id", ""))
        for item in context_payload.get("items", [])
        if "memory_id" in item
    }
    assert memory_id in item_ids
    scored_rows = context_payload.get("debug", {}).get("scored", [])
    assert any(row.get("why_used") for row in scored_rows)


def test_memory_cli_evals_json(test_env):
    _ = test_env
    seed = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers governance-backed memory writes.",
            "--category",
            "preference",
            "--provenance",
            "trace:cli-evals",
            "--json",
        ],
    )
    assert seed.exit_code == 0

    result = runner.invoke(app, ["memory", "evals", "--json"])
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    assert "score" in payload
    assert "provenance_coverage" in payload
    assert "confidence_coverage" in payload


def test_memory_cli_review_queue_json(test_env):
    _ = test_env

    added = runner.invoke(
        app,
        [
            "memory",
            "review-add",
            "Prefer review-backed semantic memory writes.",
            "--memory-type",
            "semantic",
            "--json",
        ],
    )
    assert added.exit_code == 0
    added_payload = _payload(added.stdout)
    proposal_id = str(added_payload["proposal_id"])

    listed = runner.invoke(app, ["memory", "review-list", "--json"])
    assert listed.exit_code == 0
    listed_payload = _payload(listed.stdout)
    assert any(
        str(row.get("proposal_id", "")) == proposal_id for row in listed_payload["proposals"]
    )

    approved = runner.invoke(
        app,
        [
            "memory",
            "review-approve",
            proposal_id,
            "--approver",
            "tester",
            "--apply",
            "--json",
        ],
    )
    assert approved.exit_code == 0
    approved_payload = _payload(approved.stdout)
    assert approved_payload["status"] == "applied"
    applied_memory_ids = approved_payload["applied_memory_ids"]
    assert applied_memory_ids

    shown = runner.invoke(app, ["memory", "show", str(applied_memory_ids[0]), "--json"])
    assert shown.exit_code == 0
    shown_payload = _payload(shown.stdout)
    assert shown_payload["memory"]["content"] == "Prefer review-backed semantic memory writes."


def test_memory_cli_review_list_filters_by_trace_id(test_env):
    _ = test_env

    added = runner.invoke(
        app,
        [
            "memory",
            "review-add",
            "Only keep proposals linked to the right trace.",
            "--memory-type",
            "institutional",
            "--json",
        ],
    )
    assert added.exit_code == 0
    proposal_id = str(_payload(added.stdout)["proposal_id"])

    with sqlite3.connect(database_path()) as conn:
        conn.execute(
            "UPDATE memory_review_queue SET source_trace_id = ? WHERE proposal_id = ?",
            ("trace_mem_filter_1", proposal_id),
        )

    listed = runner.invoke(
        app,
        ["memory", "review-list", "--trace-id", "trace_mem_filter_1", "--json"],
    )
    assert listed.exit_code == 0
    listed_payload = _payload(listed.stdout)
    assert listed_payload["count"] == 1
    assert listed_payload["proposals"][0]["proposal_id"] == proposal_id


def test_memory_cli_merge_json(test_env):
    _ = test_env

    add_a = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers concise monthly reporting format.",
            "--category",
            "preference",
            "--status",
            "active",
            "--json",
        ],
    )
    assert add_a.exit_code == 0
    id_a = str(_payload(add_a.stdout)["memory_id"])

    add_b = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers concise monthly report format.",
            "--category",
            "preference",
            "--status",
            "active",
            "--json",
        ],
    )
    assert add_b.exit_code == 0
    id_b = str(_payload(add_b.stdout)["memory_id"])

    merged = runner.invoke(app, ["memory", "merge", id_a, id_b, "--json"])
    assert merged.exit_code == 0
    merged_payload = _payload(merged.stdout)
    canonical_id = str(merged_payload["canonical"]["memory_id"])
    merged_from_id = str(merged_payload["merged_from"])
    assert canonical_id in {id_a, id_b}
    assert merged_from_id in {id_a, id_b}
    assert canonical_id != merged_from_id

    superseded = runner.invoke(app, ["memory", "show", merged_from_id, "--json"])
    assert superseded.exit_code == 0
    superseded_payload = _payload(superseded.stdout)
    assert superseded_payload["memory"]["status"] == "deprecated"

    canonical = runner.invoke(app, ["memory", "show", canonical_id, "--json"])
    assert canonical.exit_code == 0
    canonical_payload = _payload(canonical.stdout)
    links = canonical_payload.get("links", [])
    assert any(
        str(link.get("link_type")) == "supersedes" and str(link.get("to_id")) == merged_from_id
        for link in links
    )


def test_memory_cli_dedup_json(test_env):
    _ = test_env
    settings = initialized_settings()
    previous_threshold = settings.memory.dedup.sim_threshold
    settings.memory.dedup.sim_threshold = 0.6

    try:
        add_a = runner.invoke(
            app,
            [
                "memory",
                "add",
                "User prefers concise weekly status updates.",
                "--category",
                "preference",
                "--status",
                "active",
                "--json",
            ],
        )
        assert add_a.exit_code == 0
        id_a = str(_payload(add_a.stdout)["memory_id"])

        add_b = runner.invoke(
            app,
            [
                "memory",
                "add",
                "User prefers concise weekly status update.",
                "--category",
                "preference",
                "--status",
                "pending",
                "--json",
            ],
        )
        assert add_b.exit_code == 0
        id_b = str(_payload(add_b.stdout)["memory_id"])

        dedup = runner.invoke(app, ["memory", "dedup", "--json"])
        assert dedup.exit_code == 0
        payload = _payload(dedup.stdout)
        assert int(payload.get("merged_count", 0)) >= 1

        first = runner.invoke(app, ["memory", "show", id_a, "--json"])
        second = runner.invoke(app, ["memory", "show", id_b, "--json"])
        assert first.exit_code == 0
        assert second.exit_code == 0
        statuses = {
            str(_payload(first.stdout)["memory"]["status"]),
            str(_payload(second.stdout)["memory"]["status"]),
        }
        assert statuses == {"active", "deprecated"}
    finally:
        settings.memory.dedup.sim_threshold = previous_threshold


def test_memory_cli_export_import_round_trip_json(test_env):
    temp_dir = test_env["temp_dir"]

    add_a = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers vegetarian hotel breakfasts.",
            "--category",
            "preference",
            "--status",
            "active",
            "--json",
        ],
    )
    assert add_a.exit_code == 0
    id_a = str(_payload(add_a.stdout)["memory_id"])

    add_b = runner.invoke(
        app,
        [
            "memory",
            "add",
            "Repo root is /opt/SecondBrain.",
            "--category",
            "fact",
            "--status",
            "pending",
            "--json",
        ],
    )
    assert add_b.exit_code == 0
    id_b = str(_payload(add_b.stdout)["memory_id"])

    export_path = temp_dir / "memory-export.json"
    exported = runner.invoke(
        app,
        [
            "memory",
            "export",
            "--file",
            str(export_path),
            "--json",
        ],
    )
    assert exported.exit_code == 0
    export_payload = _payload(exported.stdout)
    assert export_payload["ok"] is True
    assert export_payload["format"] == "json"
    assert int(export_payload["counts"]["long_term_memories"]) >= 2
    assert export_path.exists()

    deleted_a = runner.invoke(app, ["memory", "delete", id_a, "--confirm", "--json"])
    deleted_b = runner.invoke(app, ["memory", "delete", id_b, "--confirm", "--json"])
    assert deleted_a.exit_code == 0
    assert deleted_b.exit_code == 0

    imported = runner.invoke(
        app,
        [
            "memory",
            "import",
            str(export_path),
            "--json",
        ],
    )
    assert imported.exit_code == 0
    import_payload = _payload(imported.stdout)
    assert import_payload["ok"] is True
    assert int(import_payload["long_term_memories"]["created"]) >= 2

    listed = runner.invoke(app, ["memory", "list", "--json"])
    assert listed.exit_code == 0
    listed_payload = _payload(listed.stdout)
    ids = {str(row.get("memory_id", "")) for row in listed_payload.get("memories", [])}
    assert id_a in ids
    assert id_b in ids


def test_memory_cli_import_merge_updates_existing(test_env):
    temp_dir = test_env["temp_dir"]

    add = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers short status updates.",
            "--category",
            "preference",
            "--status",
            "active",
            "--importance",
            "0.2",
            "--json",
        ],
    )
    assert add.exit_code == 0
    created = _payload(add.stdout)
    memory_id = str(created["memory_id"])

    export_path = temp_dir / "memory-export-merge.json"
    exported = runner.invoke(
        app,
        [
            "memory",
            "export",
            "--file",
            str(export_path),
            "--json",
        ],
    )
    assert exported.exit_code == 0

    edited = runner.invoke(
        app,
        [
            "memory",
            "edit",
            memory_id,
            "--status",
            "pending",
            "--importance",
            "0.9",
            "--json",
        ],
    )
    assert edited.exit_code == 0

    imported = runner.invoke(
        app,
        [
            "memory",
            "import",
            str(export_path),
            "--json",
        ],
    )
    assert imported.exit_code == 0
    import_payload = _payload(imported.stdout)
    assert int(import_payload["long_term_memories"]["updated"]) >= 1

    shown = runner.invoke(app, ["memory", "show", memory_id, "--json"])
    assert shown.exit_code == 0
    restored = _payload(shown.stdout)["memory"]
    assert restored["status"] == "active"
    assert abs(float(restored["importance"]) - 0.2) < 1e-9


def test_memory_cli_export_import_with_working_and_episodes(test_env):
    temp_dir = test_env["temp_dir"]
    store = memory_store()

    wm_row = store.wm_upsert(
        WorkingMemoryItem(
            session_id="cli_export_session",
            memory_type="intent",
            key="goal",
            content="Plan a short trip with vegetarian options.",
            confidence=0.9,
        )
    )
    episode = store.ep_create(
        Episode(
            episode_id="ep_cli_export_roundtrip",
            episode_type="session",
            session_id="cli_export_session",
            title="CLI export round-trip",
        )
    )
    event = store.ee_append(
        EpisodicEvent(
            event_id="ee_cli_export_roundtrip",
            episode_id=episode.episode_id,
            ts=wm_row.updated_at or "",
            seq_no=1,
            event_type="decision",
            actor="assistant",
            summary="Selected destination shortlist.",
        )
    )
    added = runner.invoke(
        app,
        [
            "memory",
            "add",
            "User prefers quick itinerary summaries.",
            "--category",
            "preference",
            "--status",
            "active",
            "--json",
        ],
    )
    assert added.exit_code == 0
    memory_id = str(_payload(added.stdout)["memory_id"])

    export_path = temp_dir / "memory-full-export.json"
    exported = runner.invoke(
        app,
        [
            "memory",
            "export",
            "--file",
            str(export_path),
            "--include-working",
            "--include-episodes",
            "--json",
        ],
    )
    assert exported.exit_code == 0
    export_payload = _payload(exported.stdout)
    assert int(export_payload["counts"]["working_memory"]) >= 1
    assert int(export_payload["counts"]["episodes"]) >= 1
    assert int(export_payload["counts"]["episodic_events"]) >= 1

    store.ltm_delete(memory_id)
    with sqlite3.connect(database_path()) as conn:
        conn.execute("DELETE FROM working_memory")
        conn.execute("DELETE FROM episodic_events")
        conn.execute("DELETE FROM episodes")
        conn.commit()

    imported = runner.invoke(app, ["memory", "import", str(export_path), "--json"])
    assert imported.exit_code == 0
    import_payload = _payload(imported.stdout)
    assert int(import_payload["working_memory"]["upserted"]) >= 1
    assert int(import_payload["episodes"]["upserted"]) >= 1
    assert int(import_payload["episodic_events"]["created"]) >= 1

    restored_store = memory_store()
    assert restored_store.ltm_get(memory_id) is not None
    assert restored_store.wm_list("cli_export_session")
    assert restored_store.ep_get("ep_cli_export_roundtrip") is not None
    assert restored_store.ee_get(event.event_id) is not None

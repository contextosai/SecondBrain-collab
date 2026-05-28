from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from brain.agent.tools import AgentToolRegistry
from brain.apple.models import LocalAttendee, LocalCalendarEvent, LocalMailMessage, LocalPerson
from brain.cli import app
from brain.config import get_settings
from brain.decisions import DecisionCatalog, RuntimeDecisionStore
from brain.decisions.meeting_workflow import MeetingWorkflowRequest, run_meeting_workflow
from brain.graph import PeopleGraphService
from brain.graph.models import GraphEdge, GraphNode
from brain.kernel.tools.local_platform import LocalPlatformToolService, TaskCreateRequest
from brain.projects.store import ProjectStore
from brain.providers.base import ProviderResult
from brain.state import EventLog, run_migrations
from brain.tasks import AgentTask, AgentTaskStore

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def _settings():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return settings


def _people_service(**kwargs):
    settings = _settings()
    return settings, PeopleGraphService(settings.paths.db_path, **kwargs)


class _StaticProvider:
    def __init__(self, text: str):
        self._text = text

    @property
    def name(self) -> str:
        return "test-static-provider"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        return ProviderResult(text=self._text)


class _ContextAwareOwnerProvider:
    def __init__(self, *, target_person_id: str, expected_fragments: list[str]):
        self._target_person_id = target_person_id
        self._expected_fragments = expected_fragments

    @property
    def name(self) -> str:
        return "test-context-owner-provider"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        rendered = "\n".join(str(item.get("content") or "") for item in messages)
        assert all(fragment in rendered for fragment in self._expected_fragments)
        return ProviderResult(
            text=json.dumps(
                {
                    "decision": "match",
                    "person_id": self._target_person_id,
                    "confidence": 0.9,
                    "rationale": "Task context strongly identifies the intended person.",
                    "signals": ["task title context", "description context"],
                }
            )
        )


def test_people_graph_exact_email_merge_and_same_name_separation(test_env):
    _ = test_env
    _settings_unused, service = _people_service()

    alice_a = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:a",
    )
    alice_b = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:b",
    )
    alice_c = service.people_upsert(
        display_name="Alice Example",
        email="alice+other@example.com",
        source_kind="test",
        source_ref="seed:c",
    )

    assert alice_a["person_id"] == alice_b["person_id"]
    assert alice_a["person_id"] != alice_c["person_id"]


def test_people_graph_alias_resolution_and_unresolved_owner_handling(test_env):
    _ = test_env
    settings, service = _people_service()

    bob = service.people_upsert(
        display_name="Robert Example",
        email="bob@example.com",
        aliases=["Bob", "Bobby"],
        source_kind="test",
        source_ref="seed:bob",
    )
    service.people_upsert(
        display_name="Chris Lee",
        email="chris.one@example.com",
        source_kind="test",
        source_ref="seed:chris1",
    )
    service.people_upsert(
        display_name="Chris Lee",
        email="chris.two@example.com",
        source_kind="test",
        source_ref="seed:chris2",
    )

    resolved = service.resolve_owner("Bobby")
    ambiguous = service.resolve_owner("Chris Lee")
    missing = service.resolve_owner("Unmapped Owner")

    assert resolved.person_id == bob["person_id"]
    assert resolved.unresolved is False
    assert ambiguous.person_id is None
    assert ambiguous.ambiguous is True
    assert missing.person_id is None
    assert missing.unresolved is True

    knowledge_db = settings.paths.db_path.parent / "knowledge.db"
    with sqlite3.connect(str(knowledge_db)) as conn:
        conn.row_factory = sqlite3.Row
        candidate_rows = conn.execute(
            """
            SELECT candidate_kind, owner_text, status
            FROM person_merge_candidates
            ORDER BY candidate_kind ASC, owner_text ASC
            """
        ).fetchall()

    assert any(
        row["candidate_kind"] == "ambiguous_name" and row["owner_text"] == "Chris Lee"
        for row in candidate_rows
    )
    assert any(
        row["candidate_kind"] == "unresolved_owner" and row["owner_text"] == "Unmapped Owner"
        for row in candidate_rows
    )


def test_people_graph_hides_generic_owner_labels_from_search_and_matching(test_env):
    _ = test_env
    _settings_unused, service = _people_service()

    service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:identity-candidate",
    )
    service.people_upsert(
        display_name="Agent Focus",
        source_kind="legacy_graph_backfill",
        source_ref="seed:legacy-generic",
    )

    generic = service.resolve_owner(
        "Decision Required",
        source_kind="task",
        source_ref="seed:generic-owner",
        create_stub=True,
    )
    stale = service.resolve_owner(
        "Agent Focus",
        source_kind="task",
        source_ref="seed:legacy-owner",
    )

    assert generic.person_id is None
    assert generic.unresolved is True
    assert stale.person_id is None

    results = service.people_search("", limit=20)
    names = {row["display_name"] for row in results}
    assert "Alice Example" in names
    assert "Agent Focus" not in names


def test_people_prune_removes_stale_legacy_people_and_graph_nodes(test_env):
    _ = test_env
    _settings_unused, service = _people_service()

    stale = service.people_upsert(
        display_name="Agent Focus",
        source_kind="legacy_graph_backfill",
        source_ref="seed:legacy-prune",
        source_confidence=0.8,
    )
    keep = service.people_upsert(
        display_name="Test User",
        source_kind="self_profile",
        source_ref="seed:self-profile",
        source_confidence=1.0,
    )
    service.graph_store.upsert_node(
        GraphNode(
            node_id="doc_test_prune",
            node_type="Document",
            name="legacy-doc",
            source_path="seed:legacy-doc",
            metadata={},
        )
    )
    service.graph_store.upsert_edge(
        GraphEdge(
            edge_id="edge_test_prune",
            from_node_id="doc_test_prune",
            to_node_id=stale["person_id"],
            edge_type="mentions",
            evidence_path="seed:legacy-doc",
            metadata={},
        )
    )

    preview = service.people_prune(limit=50)
    assert preview["candidate_count"] == 1
    assert preview["rows"][0]["person_id"] == stale["person_id"]
    assert "mentions-only graph edges" in preview["rows"][0]["reasons"]

    applied = service.people_prune(apply=True, limit=50)
    assert applied["deleted_people"] == 1
    assert applied["deleted_graph_nodes"] == 1

    assert service.people_get(stale["person_id"]) is None
    assert service.people_get(keep["person_id"]) is not None


def test_approved_candidate_guides_future_owner_resolution(test_env):
    _ = test_env
    _settings_unused, service = _people_service()

    chris_one = service.people_upsert(
        display_name="Chris Lee",
        email="chris.one@example.com",
        source_kind="test",
        source_ref="seed:chris-approved-1",
    )
    service.people_upsert(
        display_name="Chris Lee",
        email="chris.two@example.com",
        source_kind="test",
        source_ref="seed:chris-approved-2",
    )

    ambiguous = service.resolve_owner(
        "Chris Lee", source_kind="test", source_ref="seed:review-approved"
    )
    assert ambiguous.ambiguous is True

    open_candidates = service.people_candidates(status="open")["candidates"]
    target = next(row for row in open_candidates if row["owner_text"] == "Chris Lee")
    reviewed = service.people_candidate_decide(
        target["candidate_id"],
        decision="approved",
        matched_person_id=chris_one["person_id"],
        decision_notes="manual review selected the first Chris",
        decided_by="tester",
    )
    assert reviewed["status"] == "approved"

    resolved = service.resolve_owner(
        "Chris Lee", source_kind="test", source_ref="seed:review-approved"
    )
    assert resolved.person_id == chris_one["person_id"]
    assert resolved.matched_on == "reviewed_candidate"
    assert resolved.ambiguous is False


def test_llm_owner_resolution_can_resolve_fuzzy_unmatched_owner(test_env):
    _ = test_env
    settings = _settings()
    seed_service = PeopleGraphService(settings.paths.db_path)
    alice = seed_service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        aliases=["Alicia Example"],
        source_kind="test",
        source_ref="seed:llm-owner-resolution",
    )
    service = PeopleGraphService(
        settings.paths.db_path,
        llm_provider=_StaticProvider(
            json.dumps(
                {
                    "decision": "match",
                    "person_id": alice["person_id"],
                    "confidence": 0.94,
                    "canonical_name_hint": "Alice Example",
                    "alias_hints": ["Alicia"],
                    "organization_hint": "Product",
                    "role_hint": "Product lead",
                    "rationale": "Alias and candidate context indicate the same person.",
                    "signals": ["alias similarity", "single strong candidate"],
                }
            )
        ),
    )

    resolved = service.resolve_owner(
        "Alicia from product",
        source_kind="test",
        source_ref="seed:llm-owner-resolution",
    )

    assert resolved.person_id == alice["person_id"]
    assert resolved.matched_on == "llm_resolution"
    assert resolved.unresolved is False
    observations = service.people_observations(
        alice["person_id"],
        observation_type="llm_identity_hint",
    )["observations"]
    assert observations
    hint = observations[0]
    assert hint["metadata_json"]["canonical_name_hint"] == "Alice Example"
    assert "Alicia" in (hint["metadata_json"].get("alias_hints") or [])
    assert hint["metadata_json"]["organization_hint"] == "Product"
    assert hint["metadata_json"]["role_hint"] == "Product lead"


def test_llm_owner_resolution_can_disambiguate_same_name_candidates(test_env):
    _ = test_env
    settings = _settings()
    seed_service = PeopleGraphService(settings.paths.db_path)
    chris_one = seed_service.people_upsert(
        display_name="Chris Lee",
        email="chris.one@example.com",
        source_kind="test",
        source_ref="seed:llm-chris-1",
    )
    seed_service.people_upsert(
        display_name="Chris Lee",
        email="chris.two@example.com",
        source_kind="test",
        source_ref="seed:llm-chris-2",
    )
    service = PeopleGraphService(
        settings.paths.db_path,
        llm_provider=_StaticProvider(
            json.dumps(
                {
                    "decision": "match",
                    "person_id": chris_one["person_id"],
                    "confidence": 0.87,
                    "rationale": "The context best fits the first candidate.",
                    "signals": ["candidate context", "stronger prior linkage"],
                }
            )
        ),
    )

    resolved = service.resolve_owner(
        "Chris Lee",
        source_kind="meeting_action",
        source_ref="seed:llm-disambiguation",
    )

    assert resolved.person_id == chris_one["person_id"]
    assert resolved.matched_on == "llm_disambiguation"
    assert resolved.ambiguous is False


def test_llm_owner_resolution_uses_task_context_for_same_name_disambiguation(test_env):
    _ = test_env
    settings = _settings()
    seed_service = PeopleGraphService(settings.paths.db_path)
    chris_music = seed_service.people_upsert(
        display_name="Chris Lee",
        email="chris.music@example.com",
        aliases=["Chris Music"],
        source_kind="test",
        source_ref="seed:llm-context-1",
    )
    seed_service.people_upsert(
        display_name="Chris Lee",
        email="chris.finance@example.com",
        aliases=["Chris Finance"],
        source_kind="test",
        source_ref="seed:llm-context-2",
    )
    service = PeopleGraphService(
        settings.paths.db_path,
        llm_provider=_ContextAwareOwnerProvider(
            target_person_id=chris_music["person_id"],
            expected_fragments=["playlist rollout", "streaming launch", "source_context"],
        ),
    )
    store = AgentTaskStore(settings.paths.db_path)
    task = store.create(
        AgentTask(
            title="Finalize playlist rollout",
            description="Coordinate the streaming launch plan for the music release.",
            owner="Chris Lee",
        )
    )

    synced = service.sync_from_agent_task(task)

    assert synced["owner_person_id"] == chris_music["person_id"]
    assert synced["resolution"]["matched_on"] == "llm_disambiguation"


def test_low_confidence_llm_owner_guess_is_recorded_but_not_auto_applied(test_env):
    _ = test_env
    settings = _settings()
    seed_service = PeopleGraphService(settings.paths.db_path)
    alice = seed_service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:llm-low-confidence",
    )
    service = PeopleGraphService(
        settings.paths.db_path,
        llm_provider=_StaticProvider(
            json.dumps(
                {
                    "decision": "match",
                    "person_id": alice["person_id"],
                    "confidence": 0.61,
                    "canonical_name_hint": "Alice Example",
                    "alias_hints": ["Alyce"],
                    "organization_hint": "Design",
                    "role_hint": "Designer",
                    "rationale": "Possible nickname match but not certain.",
                    "signals": ["weak similarity"],
                }
            )
        ),
    )

    unresolved = service.resolve_owner(
        "Alyce Example",
        source_kind="test",
        source_ref="seed:llm-low-confidence",
    )
    assert unresolved.unresolved is True
    candidate = next(
        row
        for row in service.people_candidates(status="open")["candidates"]
        if row["owner_text"] == "Alyce Example"
    )
    assert candidate["metadata_json"]["llm_suggestion"]["person_id"] == alice["person_id"]
    assert float(candidate["metadata_json"]["llm_suggestion"]["confidence"]) == 0.61
    assert (
        candidate["metadata_json"]["llm_suggestion"]["identity_hints"]["organization_hint"]
        == "Design"
    )
    assert candidate["metadata_json"]["llm_suggestion"]["identity_hints"]["role_hint"] == "Designer"
    assert "Alyce" in candidate["metadata_json"]["llm_suggestion"]["identity_hints"]["alias_hints"]
    assert "aliases=Alyce" in candidate["llm_hint_summary"]


def test_approved_candidate_applies_alias_hints_to_canonical_person(test_env):
    _ = test_env
    settings = _settings()
    seed_service = PeopleGraphService(settings.paths.db_path)
    alice = seed_service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:approved-alias-hint",
    )
    service = PeopleGraphService(
        settings.paths.db_path,
        llm_provider=_StaticProvider(
            json.dumps(
                {
                    "decision": "match",
                    "person_id": alice["person_id"],
                    "confidence": 0.62,
                    "canonical_name_hint": "Alice Example",
                    "alias_hints": ["Alyce Example"],
                    "organization_hint": "Design",
                    "role_hint": "Designer",
                    "rationale": "Likely nickname variant.",
                    "signals": ["nickname similarity"],
                }
            )
        ),
    )

    unresolved = service.resolve_owner(
        "Alyce Example",
        source_kind="test",
        source_ref="seed:approved-alias-hint",
    )
    assert unresolved.unresolved is True
    candidate = next(
        row
        for row in service.people_candidates(status="open")["candidates"]
        if row["owner_text"] == "Alyce Example"
    )

    approved = service.people_candidate_decide(
        candidate["candidate_id"],
        decision="approved",
        matched_person_id=alice["person_id"],
        decision_notes="confirmed nickname variant",
        decided_by="tester",
    )

    assert approved["status"] == "approved"
    assert approved["applied_identity_hints"]["applied_aliases"] == ["Alyce Example"]
    assert approved["applied_identity_hints"]["applied_organization"]["name"] == "Design"
    assert approved["applied_identity_hints"]["applied_role_hint"] == "Designer"
    person = service.people_get(alice["person_id"])
    assert person is not None
    assert "Alyce Example" in (person.get("aliases") or [])
    resolved = service.resolve_owner(
        "Alyce Example",
        source_kind="test",
        source_ref="seed:approved-alias-hint-retry",
    )
    assert resolved.person_id == alice["person_id"]

    observations = service.people_observations(
        alice["person_id"],
        observation_type="review_applied_identity_hint",
    )["observations"]
    assert observations
    assert observations[0]["metadata_json"]["applied_aliases"] == ["Alyce Example"]
    role_observations = service.people_observations(
        alice["person_id"],
        observation_type="review_applied_role_hint",
    )["observations"]
    assert role_observations
    assert role_observations[0]["observed_value"] == "Designer"
    relationships = service.people_relationships(
        alice["person_id"],
        relationship_type="member_of",
        source_kind="candidate_review",
    )["relationships"]
    assert relationships
    assert relationships[0]["to_entity_type"] == "Organization"
    assert relationships[0]["metadata_json"]["organization_name"] == "Design"


def test_rejected_candidate_is_not_reopened_without_new_evidence(test_env):
    _ = test_env
    _settings_unused, service = _people_service()

    first = service.resolve_owner(
        "Unknown Owner",
        source_kind="test",
        source_ref="seed:rejected-stable",
    )
    assert first.unresolved is True
    candidate = next(
        row
        for row in service.people_candidates(status="open")["candidates"]
        if row["owner_text"] == "Unknown Owner"
    )
    reviewed = service.people_candidate_decide(
        candidate["candidate_id"],
        decision="rejected",
        decision_notes="keep unresolved until stronger evidence exists",
        decided_by="tester",
    )
    assert reviewed["status"] == "rejected"

    second = service.resolve_owner(
        "Unknown Owner",
        source_kind="test",
        source_ref="seed:rejected-stable",
    )
    assert second.unresolved is True

    open_candidates = service.people_candidates(status="open")["candidates"]
    rejected_candidates = service.people_candidates(status="rejected")["candidates"]
    assert not any(row["owner_text"] == "Unknown Owner" for row in open_candidates)
    assert any(row["owner_text"] == "Unknown Owner" for row in rejected_candidates)


def test_rejected_candidate_reopens_when_material_identity_evidence_changes(test_env):
    _ = test_env
    _settings_unused, service = _people_service()

    first = service.resolve_owner(
        "Jordan Example",
        source_kind="meeting_action",
        source_ref="seed:evidence-1",
    )
    assert first.unresolved is True
    candidate = next(
        row
        for row in service.people_candidates(status="open")["candidates"]
        if row["owner_text"] == "Jordan Example"
    )
    rejected = service.people_candidate_decide(
        candidate["candidate_id"],
        decision="rejected",
        decision_notes="need stronger identity evidence",
        decided_by="tester",
    )
    assert rejected["status"] == "rejected"

    second = service.resolve_owner(
        "Jordan Example <jordan@example.com>",
        source_kind="apple_mail_sender",
        source_ref="seed:evidence-2",
    )
    assert second.unresolved is True

    open_candidates = service.people_candidates(status="open")["candidates"]
    reopened = next(row for row in open_candidates if row["owner_text"] == "Jordan Example")
    assert reopened["candidate_id"] == candidate["candidate_id"]
    assert reopened["metadata_json"]["reopened_from_rejection"] is True
    assert len(reopened["metadata_json"]["evidence_signatures"]) >= 2
    assert reopened["metadata_json"]["stronger_evidence_reason"]
    assert float(reopened["metadata_json"]["queue_priority"]) > 0.0


def test_people_candidates_are_priority_sorted_and_explain_why(test_env):
    _ = test_env
    _settings_unused, service = _people_service()
    service.people_upsert(
        display_name="Chris Lee",
        email="chris.one@example.com",
        source_kind="test",
        source_ref="seed:priority-1",
    )
    service.people_upsert(
        display_name="Chris Lee",
        email="chris.two@example.com",
        source_kind="test",
        source_ref="seed:priority-2",
    )

    service.resolve_owner(
        "Chris Lee",
        source_kind="meeting_action",
        source_ref="seed:priority-ambiguous",
    )
    service.resolve_owner(
        "Taylor Example <taylor@example.com>",
        source_kind="apple_mail_sender",
        source_ref="seed:priority-email",
    )

    rows = service.people_candidates(status="open")["candidates"]
    assert len(rows) >= 2
    priorities = [
        float((row.get("metadata_json") or {}).get("queue_priority") or 0.0) for row in rows
    ]
    assert priorities == sorted(priorities, reverse=True)
    assert all((row.get("metadata_json") or {}).get("queue_priority_reason") for row in rows)
    top = rows[0]
    assert "queue_priority" in (top.get("metadata_json") or {})


def test_people_graph_dual_writes_typed_person_foundation(test_env):
    _ = test_env
    settings, service = _people_service()

    created = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        phones=["+1 (555) 000-1111"],
        aliases=["A. Example"],
        source_kind="test",
        source_ref="seed:typed-foundation",
        source_confidence=0.91,
    )

    knowledge_db = settings.paths.db_path.parent / "knowledge.db"
    with sqlite3.connect(str(knowledge_db)) as conn:
        conn.row_factory = sqlite3.Row
        person_row = conn.execute(
            """
            SELECT person_id, display_name, normalized_name, source_confidence
            FROM persons
            WHERE person_id = ?
            """,
            (created["person_id"],),
        ).fetchone()
        identifier_rows = conn.execute(
            """
            SELECT identifier_type, normalized_value
            FROM person_identifiers
            WHERE person_id = ?
            ORDER BY identifier_type ASC, normalized_value ASC
            """,
            (created["person_id"],),
        ).fetchall()
        observation_rows = conn.execute(
            """
            SELECT observation_type, source_kind, source_ref
            FROM person_observations
            WHERE person_id = ?
            """,
            (created["person_id"],),
        ).fetchall()

    assert person_row is not None
    assert person_row["display_name"] == "Alice Example"
    assert person_row["normalized_name"] == "alice example"
    assert float(person_row["source_confidence"]) == 0.91
    assert ("email", "alice@example.com") in {
        (str(row["identifier_type"]), str(row["normalized_value"])) for row in identifier_rows
    }
    assert ("phone", "+15550001111") in {
        (str(row["identifier_type"]), str(row["normalized_value"])) for row in identifier_rows
    }
    assert any(
        row["observation_type"] == "person_upsert"
        and row["source_kind"] == "test"
        and row["source_ref"] == "seed:typed-foundation"
        for row in observation_rows
    )


def test_people_upsert_captures_profile_identity_fields(test_env):
    _ = test_env
    _settings_unused, service = _people_service()

    created = service.people_upsert(
        display_name="Test User",
        team="Acme Corp — Data Platform",
        timezone="Asia/Kolkata",
        accounts={"github": "operator", "slack": "U12345"},
        preferences={"diet": "vegetarian", "language": "English"},
        source_kind="self_profile",
        source_ref="seed:self-profile-fields",
        source_confidence=1.0,
    )

    assert created["team"] == "Acme Corp — Data Platform"
    assert created["timezone"] == "Asia/Kolkata"
    assert created["accounts"]["github"] == "operator"
    assert created["accounts"]["slack"] == "u12345"
    assert created["preferences"]["diet"] == "vegetarian"
    assert created["preferences"]["language"] == "English"


def test_task_create_links_owner_to_canonical_person(test_env):
    _ = test_env
    settings, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:alice",
    )

    platform = LocalPlatformToolService(
        settings=settings,
        event_log=Mock(),
        task_store=AgentTaskStore(settings.paths.db_path),
        runtime_decision_store=Mock(),
        memory_store=None,
        memory_retriever=None,
        context_pack_service=Mock(),
    )
    result = platform.task_create(
        TaskCreateRequest(title="Prepare follow-up", owner="Alice Example")
    )

    task = result["task"]
    assert task["owner"] == "Alice Example"
    assert task["owner_person_id"] == alice["person_id"]
    assert service.unresolved_owners() == []

    person = service.people_get(alice["person_id"])
    assert person is not None
    assert any(
        neighbor["neighbor_type"] == "Task" and neighbor["neighbor_name"] == "Prepare follow-up"
        for neighbor in person["neighbors"]
    )

    relationships = service.people_relationships(alice["person_id"])
    assert any(
        row["relationship_type"] == "assigned_to"
        and row["to_entity_type"] == "Task"
        and row["metadata_json"].get("task_id") == task["task_id"]
        for row in relationships["relationships"]
    )


def test_meeting_workflow_links_action_owner_to_person(test_env):
    _ = test_env
    settings, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        aliases=["Alice_Example"],
        source_kind="test",
        source_ref="seed:meeting-owner",
    )

    transcript = settings.paths.vault / "meeting_transcript.txt"
    transcript.write_text(
        "\n".join(
            [
                "Decisions",
                "- Decision: Prioritize the people graph first because ownership is fragmented.",
                "",
                "Actions",
                "- Action: finalize the rollout owner: Alice Example due: 2026-03-20",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = run_meeting_workflow(
        request=MeetingWorkflowRequest(
            transcript_file=transcript,
            meeting_title="People Graph Sync",
            meeting_date="2026-03-16",
            engine="local",
            ping_owners=False,
        ),
        vault_path=settings.paths.vault,
        db_path=settings.paths.db_path,
        event_log=EventLog(settings.paths.db_path),
        decision_catalog=DecisionCatalog(settings.paths.db_path),
        runtime_store=RuntimeDecisionStore(settings.paths.db_path),
        a2a_bus=None,
    )

    assert result.created_tasks
    assert result.created_tasks[0]["owner_person_id"] == alice["person_id"]
    scheduled_rows = ProjectStore(settings.paths.db_path).list_tasks()
    assert scheduled_rows[0]["owner_person_id"] == alice["person_id"]

    observations = service.people_observations(alice["person_id"])
    assert any(
        row["observation_type"] == "meeting_action_owner"
        and row["source_kind"] == "meeting_action"
        and row["metadata_json"].get("meeting_title") == "People Graph Sync"
        for row in observations["observations"]
    )


def test_apple_surfaces_strengthen_existing_people_without_duplicates(test_env):
    _ = test_env
    _settings_unused, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:apple",
    )

    mail = LocalMailMessage(
        message_id="msg_1",
        stable_ref="mail://msg_1",
        subject="Project update",
        sender=LocalPerson(display_name="Alice Example", email="alice@example.com"),
        to=[LocalPerson(display_name="Bob Example", email="bob@example.com")],
        cc=[],
        source_mode="native",
    )
    event = LocalCalendarEvent(
        event_id="evt_1",
        stable_ref="cal://evt_1",
        title="Weekly Sync",
        start_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
        attendees=[
            LocalAttendee(
                person=LocalPerson(display_name="Alice Example", email="alice@example.com")
            ),
            LocalAttendee(person=LocalPerson(display_name="Bob Example", email="bob@example.com")),
        ],
        organizer=LocalPerson(display_name="Alice Example", email="alice@example.com"),
        source_mode="native",
    )

    service.sync_apple_messages([mail])
    service.sync_apple_events([event])

    alice_matches = service.people_search("alice@example.com")
    assert len(alice_matches) == 1
    assert alice_matches[0]["person_id"] == alice["person_id"]

    alice_detail = service.people_get(alice["person_id"])
    assert alice_detail is not None
    relations = {neighbor["relation"] for neighbor in alice_detail["neighbors"]}
    assert "communicated_with" in relations or "attended" in relations

    relationship_rows = service.people_relationships(alice["person_id"])["relationships"]
    relationship_types = {
        (row["relationship_type"], row["to_entity_type"]) for row in relationship_rows
    }
    assert ("communicated_with", "MailMessage") in relationship_types
    assert ("attended", "CalendarEvent") in relationship_types

    observation_rows = service.people_observations(alice["person_id"])["observations"]
    observation_types = {(row["observation_type"], row["source_kind"]) for row in observation_rows}
    assert ("mail_participant", "apple_mail_sender") in observation_types
    assert ("calendar_participant", "apple_calendar_organizer") in observation_types


def test_people_relationships_accumulate_support_without_duplicate_semantic_rows(test_env):
    _ = test_env
    _settings_unused, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:alice-relationships",
    )
    bob = service.people_upsert(
        display_name="Bob Example",
        email="bob@example.com",
        source_kind="test",
        source_ref="seed:bob-relationships",
    )

    mail_one = LocalMailMessage(
        message_id="msg_rel_1",
        stable_ref="mail://msg_rel_1",
        subject="Planning",
        sender=LocalPerson(display_name="Alice Example", email="alice@example.com"),
        to=[LocalPerson(display_name="Bob Example", email="bob@example.com")],
        cc=[],
        source_mode="native",
    )
    mail_two = LocalMailMessage(
        message_id="msg_rel_2",
        stable_ref="mail://msg_rel_2",
        subject="Planning follow-up",
        sender=LocalPerson(display_name="Alice Example", email="alice@example.com"),
        to=[LocalPerson(display_name="Bob Example", email="bob@example.com")],
        cc=[],
        source_mode="native",
    )

    service.sync_apple_messages([mail_one, mail_two])
    relationship_rows = service.people_relationships(
        alice["person_id"], relationship_type="communicated_with"
    )["relationships"]

    person_rows = [
        row
        for row in relationship_rows
        if row["to_entity_type"] == "Person" and row["to_entity_id"] == bob["person_id"]
    ]
    assert len(person_rows) == 1
    assert int(person_rows[0]["metadata_json"].get("support_count") or 0) >= 2


def test_people_relationships_preserve_multiple_source_kinds_and_roles(test_env):
    _ = test_env
    _settings_unused, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:relationship-aggregation",
    )

    event = LocalCalendarEvent(
        event_id="evt_rel_multi_1",
        stable_ref="cal://evt_rel_multi_1",
        title="Dual-role Sync",
        start_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
        attendees=[
            LocalAttendee(
                person=LocalPerson(display_name="Alice Example", email="alice@example.com"),
                role="required",
            )
        ],
        organizer=LocalPerson(display_name="Alice Example", email="alice@example.com"),
        source_mode="native",
    )

    service.sync_apple_events([event])

    relationship_rows = service.people_relationships(
        alice["person_id"],
        relationship_type="attended",
        to_entity_type="CalendarEvent",
    )["relationships"]
    assert len(relationship_rows) == 1
    row = relationship_rows[0]
    assert int(row["metadata_json"].get("support_count") or 0) >= 2
    assert set(row["metadata_json"].get("source_kinds") or []) >= {
        "apple_calendar_organizer",
        "apple_calendar_attendee",
    }
    assert set(row["metadata_json"].get("roles") or []) >= {"organizer", "required"}

    organizer_rows = service.people_relationships(
        alice["person_id"],
        relationship_type="attended",
        source_kind="apple_calendar_organizer",
    )["relationships"]
    attendee_rows = service.people_relationships(
        alice["person_id"],
        relationship_type="attended",
        source_kind="apple_calendar_attendee",
    )["relationships"]
    assert organizer_rows and organizer_rows[0]["relationship_id"] == row["relationship_id"]
    assert attendee_rows and attendee_rows[0]["relationship_id"] == row["relationship_id"]


def test_people_typed_query_surfaces_support_source_and_kind_filters(test_env):
    _ = test_env
    _settings_unused, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:filter-alice",
    )
    service.people_upsert(
        display_name="Chris Lee",
        email="chris.one@example.com",
        source_kind="test",
        source_ref="seed:filter-chris-1",
    )
    service.people_upsert(
        display_name="Chris Lee",
        email="chris.two@example.com",
        source_kind="test",
        source_ref="seed:filter-chris-2",
    )

    mail = LocalMailMessage(
        message_id="msg_filter_1",
        stable_ref="mail://msg_filter_1",
        subject="Planning",
        sender=LocalPerson(display_name="Alice Example", email="alice@example.com"),
        to=[LocalPerson(display_name="Bob Example", email="bob@example.com")],
        cc=[],
        source_mode="native",
    )
    event = LocalCalendarEvent(
        event_id="evt_filter_1",
        stable_ref="cal://evt_filter_1",
        title="Weekly Sync",
        start_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
        attendees=[
            LocalAttendee(person=LocalPerson(display_name="Bob Example", email="bob@example.com")),
        ],
        organizer=LocalPerson(display_name="Alice Example", email="alice@example.com"),
        source_mode="native",
    )

    service.sync_apple_messages([mail])
    service.sync_apple_events([event])
    service.resolve_owner(
        "Taylor Example <taylor@example.com>",
        source_kind="apple_mail_sender",
        source_ref="seed:filter-unresolved",
    )
    service.resolve_owner(
        "Chris Lee",
        source_kind="meeting_action",
        source_ref="seed:filter-ambiguous",
    )

    mail_relationships = service.people_relationships(
        alice["person_id"],
        relationship_type="communicated_with",
        source_kind="apple_mail_sender",
    )["relationships"]
    assert mail_relationships
    assert all(row["source_kind"] == "apple_mail_sender" for row in mail_relationships)
    assert all(row["relationship_type"] == "communicated_with" for row in mail_relationships)

    event_relationships = service.people_relationships(
        alice["person_id"],
        to_entity_type="CalendarEvent",
        source_kind="apple_calendar_organizer",
    )["relationships"]
    assert event_relationships
    assert all(row["to_entity_type"] == "CalendarEvent" for row in event_relationships)
    assert all(row["source_kind"] == "apple_calendar_organizer" for row in event_relationships)

    mail_observations = service.people_observations(
        alice["person_id"],
        source_kind="apple_mail_sender",
    )["observations"]
    assert mail_observations
    assert all(row["source_kind"] == "apple_mail_sender" for row in mail_observations)

    unresolved_candidates = service.people_candidates(
        status="open",
        candidate_kind="unresolved_owner",
        source_kind="apple_mail_sender",
    )["candidates"]
    assert unresolved_candidates
    assert all(row["candidate_kind"] == "unresolved_owner" for row in unresolved_candidates)
    assert all(row["source_kind"] == "apple_mail_sender" for row in unresolved_candidates)

    ambiguous_candidates = service.people_candidates(
        status="open",
        candidate_kind="ambiguous_name",
        source_kind="meeting_action",
    )["candidates"]
    assert ambiguous_candidates
    assert all(row["candidate_kind"] == "ambiguous_name" for row in ambiguous_candidates)
    assert all(row["source_kind"] == "meeting_action" for row in ambiguous_candidates)


def test_people_observations_capture_task_and_music_syncs(test_env):
    _ = test_env
    settings, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:alice-observations",
    )

    platform = LocalPlatformToolService(
        settings=settings,
        event_log=Mock(),
        task_store=AgentTaskStore(settings.paths.db_path),
        runtime_decision_store=Mock(),
        memory_store=None,
        memory_retriever=None,
        context_pack_service=Mock(),
    )
    created = platform.task_create(TaskCreateRequest(title="Review notes", owner="Alice Example"))
    service.sync_from_music_profile(
        person_id=alice["person_id"],
        provider_name="spotify",
        profile={"top_genres": ["ambient"], "recent_vibe": "focused"},
    )

    observations = service.people_observations(alice["person_id"])["observations"]
    assert any(
        row["observation_type"] == "task_assignment"
        and row["source_ref"] == created["task"]["task_id"]
        and row["metadata_json"].get("resolved_person_id") == alice["person_id"]
        for row in observations
    )
    assert any(
        row["observation_type"] == "music_profile_sync"
        and row["source_ref"] == "spotify"
        and row["metadata_json"].get("recent_vibe") == "focused"
        for row in observations
    )


def test_people_toolset_returns_structured_results_and_write_gate(test_env):
    _ = test_env
    settings = _settings()
    registry = AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["people"],
    )

    gated = registry.run(
        "people_upsert",
        {"display_name": "Alice Example", "email": "alice@example.com"},
    )
    assert "Write confirmation required" in str(gated.get("error", ""))

    created = registry.run(
        "people_upsert",
        {"display_name": "Alice Example", "email": "alice@example.com"},
        confirm_write=True,
    )
    assert created["display_name"] == "Alice Example"

    searched = registry.run("people_search", {"query": "alice@example.com"})
    resolved = registry.run("people_resolve_owner", {"owner": "Alice Example"})
    person = registry.run("people_get", {"person_id": created["person_id"]})
    relationships = registry.run("people_relationships", {"person_id": created["person_id"]})
    observations = registry.run("people_observations", {"person_id": created["person_id"]})
    candidates = registry.run("people_candidates", {"status": "open"})
    unresolved = registry.run(
        "people_resolve_owner",
        {"owner": "No Match Candidate", "source_ref": "seed:tool-candidate"},
    )
    candidate_id = registry.run("people_candidates", {"status": "open"})["candidates"][0][
        "candidate_id"
    ]
    gated_decision = registry.run(
        "people_decide_candidate",
        {
            "candidate_id": candidate_id,
            "decision": "rejected",
            "decision_notes": "not enough evidence",
        },
    )
    decided = registry.run(
        "people_decide_candidate",
        {
            "candidate_id": candidate_id,
            "decision": "rejected",
            "decision_notes": "not enough evidence",
        },
        confirm_write=True,
    )

    assert searched["results"][0]["person_id"] == created["person_id"]
    assert resolved["person_id"] == created["person_id"]
    assert person["person_id"] == created["person_id"]
    assert relationships["person_id"] == created["person_id"]
    assert observations["person_id"] == created["person_id"]
    assert "candidates" in candidates
    assert unresolved["unresolved"] is True
    assert "Write confirmation required" in str(gated_decision.get("error", ""))
    assert decided["status"] == "rejected"


def test_people_toolset_supports_typed_query_filters(test_env):
    _ = test_env
    settings = _settings()
    registry = AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["people"],
    )
    service = PeopleGraphService(settings.paths.db_path)
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:tool-filters",
    )
    service.sync_from_music_profile(
        person_id=alice["person_id"],
        provider_name="spotify",
        profile={"top_genres": ["ambient"], "recent_vibe": "focused"},
    )
    service.resolve_owner(
        "Taylor Example <taylor@example.com>",
        source_kind="apple_mail_sender",
        source_ref="seed:tool-filters",
    )

    observations = registry.run(
        "people_observations",
        {"person_id": alice["person_id"], "source_kind": "music_profile"},
    )
    candidates = registry.run(
        "people_candidates",
        {
            "status": "open",
            "candidate_kind": "unresolved_owner",
            "source_kind": "apple_mail_sender",
        },
    )

    assert observations["observations"]
    assert all(row["source_kind"] == "music_profile" for row in observations["observations"])
    assert candidates["candidates"]
    assert all(row["source_kind"] == "apple_mail_sender" for row in candidates["candidates"])


def test_identity_cli_people_typed_surfaces_json(test_env):
    _ = test_env
    _settings_unused, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:identity-cli",
    )

    service.resolve_owner("Unmapped Owner", source_kind="test", source_ref="seed:identity-cli")
    service.sync_from_music_profile(
        person_id=alice["person_id"],
        provider_name="spotify",
        profile={"top_genres": ["ambient"], "recent_vibe": "focused"},
    )

    relationships = runner.invoke(
        app,
        ["identity", "person-relationships", alice["person_id"], "--json"],
    )
    assert relationships.exit_code == 0
    relationship_payload = json.loads(relationships.stdout)
    assert relationship_payload["person_id"] == alice["person_id"]
    assert any(
        row["relationship_type"] == "listens_to" for row in relationship_payload["relationships"]
    )

    observations = runner.invoke(
        app,
        ["identity", "person-observations", alice["person_id"], "--json"],
    )
    assert observations.exit_code == 0
    observation_payload = json.loads(observations.stdout)
    assert observation_payload["person_id"] == alice["person_id"]
    assert any(
        row["observation_type"] == "music_profile_sync"
        for row in observation_payload["observations"]
    )

    candidates = runner.invoke(
        app,
        ["identity", "people-candidates", "--json"],
    )
    assert candidates.exit_code == 0
    candidate_payload = json.loads(candidates.stdout)
    assert candidate_payload["count"] >= 1
    target = next(
        row for row in candidate_payload["candidates"] if row["owner_text"] == "Unmapped Owner"
    )

    decided = runner.invoke(
        app,
        [
            "identity",
            "people-candidate-decide",
            target["candidate_id"],
            "--decision",
            "rejected",
            "--notes",
            "manual review says keep unresolved",
            "--json",
        ],
    )
    assert decided.exit_code == 0
    decided_payload = json.loads(decided.stdout)
    assert decided_payload["status"] == "rejected"
    assert (
        decided_payload["metadata_json"]["review"]["decision_notes"]
        == "manual review says keep unresolved"
    )

    rejected = runner.invoke(
        app,
        ["identity", "people-candidates", "--status", "rejected", "--json"],
    )
    assert rejected.exit_code == 0
    rejected_payload = json.loads(rejected.stdout)
    assert any(
        row["candidate_id"] == target["candidate_id"] for row in rejected_payload["candidates"]
    )


def test_identity_cli_people_typed_surface_filters_json(test_env):
    _ = test_env
    _settings_unused, service = _people_service()
    alice = service.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:identity-cli-filters",
    )
    service.sync_from_music_profile(
        person_id=alice["person_id"],
        provider_name="spotify",
        profile={"top_genres": ["ambient"], "recent_vibe": "focused"},
    )
    service.resolve_owner(
        "Taylor Example <taylor@example.com>",
        source_kind="apple_mail_sender",
        source_ref="seed:identity-cli-filters",
    )

    observations = runner.invoke(
        app,
        [
            "identity",
            "person-observations",
            alice["person_id"],
            "--source-kind",
            "music_profile",
            "--json",
        ],
    )
    assert observations.exit_code == 0
    observation_payload = json.loads(observations.stdout)
    assert observation_payload["observations"]
    assert all(row["source_kind"] == "music_profile" for row in observation_payload["observations"])

    candidates = runner.invoke(
        app,
        [
            "identity",
            "people-candidates",
            "--kind",
            "unresolved_owner",
            "--source-kind",
            "apple_mail_sender",
            "--json",
        ],
    )
    assert candidates.exit_code == 0
    candidate_payload = json.loads(candidates.stdout)
    assert candidate_payload["candidates"]
    assert candidate_payload["candidate_kind"] == "unresolved_owner"
    assert candidate_payload["source_kind"] == "apple_mail_sender"
    assert all(row["source_kind"] == "apple_mail_sender" for row in candidate_payload["candidates"])

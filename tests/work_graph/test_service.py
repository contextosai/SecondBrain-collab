from __future__ import annotations

from pathlib import Path
import json
from unittest.mock import patch

from brain.config import get_settings
from brain.graph.store import ContextGraphStore
from brain.kernel import RunContext
from brain.projects.store import ProjectStore
from brain.actions import GovernedActionStore
from brain.drafts import DraftManager
from brain.providers.base import ProviderResult
from brain.state import run_migrations
from brain.work_graph import WorkGraphService


def test_work_graph_snapshot_ranks_approvals_and_stale_commitments(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    store = ProjectStore(settings.paths.db_path)
    project = store.create_project("Alpha", priority="high")
    commitment = store.create_commitment(
        "Prepare launch checklist",
        project_id=project.project_id,
        due_date="2026-04-01",
        owner="alice",
        owner_person_id="person_alice",
    )
    task = store.create_task(
        "Finish launch notes",
        project_id=project.project_id,
        due_date="2026-04-20",
        owner="alice",
    )
    _ = task

    action_store = GovernedActionStore(settings.paths.db_path)
    action_store.create_action(
        action_type="commitment_reminder",
        title="Send reminder for commitment 'Prepare launch checklist'",
        target="alice",
        status="pending_approval",
        requires_approval=True,
        approval_status="pending",
        source_ref=commitment.commitment_id,
        metadata={"commitment_id": commitment.commitment_id, "owner_person_id": "person_alice"},
    )

    vault_file = settings.paths.vault / "notes.md"
    vault_file.write_text("OPENLOOP: clarify launch messaging\n", encoding="utf-8")

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    payload = service.snapshot(limit=5)

    assert payload["summary"]["active_project_count"] == 1
    assert payload["summary"]["open_commitment_count"] == 1
    assert payload["summary"]["pending_approval_count"] == 1
    assert payload["summary"]["open_loop_count"] >= 1
    assert payload["summary"]["waiting_on_count"] >= 1
    top_item_types = {item["entity_type"] for item in payload["top_items"]}
    assert "approval" in top_item_types
    assert "commitment" in top_item_types
    assert "waiting_on" in top_item_types
    assert payload["people_focus"][0]["person_id"] == "person_alice"
    assert any(loop["path"] == "notes.md" for loop in payload["open_loops"])


def test_work_graph_snapshot_can_rerank_with_llm(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    settings.scoring.llm_rerank_enabled = True
    run_migrations(settings.paths.db_path)

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )

    class _FakeProvider:
        def generate(self, messages, tools, tool_choice="none", stream=False, timeout_s=60):
            _ = (messages, tools, tool_choice, stream, timeout_s)
            return ProviderResult(
                text=json.dumps(
                    {
                        "ranking": [
                            {
                                "item_id": "commitment:com_due",
                                "priority_score": 95,
                                "why": "overdue commitment with direct follow-through impact",
                            },
                            {
                                "item_id": "approval:act_1",
                                "priority_score": 85,
                                "why": "approval is important but second after the overdue promise",
                            },
                        ]
                    }
                )
            )

    with (
        patch(
            "brain.work_graph.service._build_work_graph_llm_provider", return_value=_FakeProvider()
        ),
        patch(
            "brain.work_graph.service.build_chat_antahkarana_context",
            return_value=(
                {"confidence": 0.8},
                "[Antahkarana]\n- decision: prioritize overdue follow-through",
            ),
        ),
    ):
        payload = service.snapshot(
            operator_context={
                "project_summaries": [],
                "commitments": [
                    {
                        "commitment_id": "com_due",
                        "title": "Ship overdue launch checklist",
                        "status": "open",
                        "priority": "high",
                        "due_date": "2026-04-01",
                        "project_id": "",
                        "owner": "alice",
                        "owner_person_id": "person_alice",
                        "origin_type": "",
                        "origin_ref": "",
                        "metadata": {},
                    }
                ],
                "scheduled_tasks": [],
                "stale_commitments": [
                    {
                        "commitment_id": "com_due",
                        "title": "Ship overdue launch checklist",
                        "due_date": "2026-04-01",
                        "project_id": "",
                        "owner": "alice",
                        "owner_person_id": "person_alice",
                        "days_overdue": 18,
                    }
                ],
                "pending_governed_actions": [
                    {
                        "action_id": "act_1",
                        "action_type": "commitment_reminder",
                        "title": "Send reminder for commitment 'Ship overdue launch checklist'",
                        "target": "alice",
                        "status": "pending_approval",
                        "approval_status": "pending",
                        "metadata": {"commitment_id": "com_due"},
                    }
                ],
                "pending_draft_sends": [],
                "pending_commitment_reminders": [],
                "recent_denied_actions": [],
                "open_loops": [],
                "upcoming_events": [],
                "dormant_projects": [],
                "decision_watchlist": [],
                "inbox_threads": [],
            },
            limit=5,
        )

    assert payload["summary"]["ranking_mode"] == "llm"
    assert payload["top_items"][0]["entity_type"] == "commitment"
    assert payload["top_items"][0]["entity_id"] == "com_due"
    assert payload["top_items"][0]["ranked_by"] == "llm"
    assert (
        payload["top_items"][0]["llm_why"] == "overdue commitment with direct follow-through impact"
    )


def test_work_graph_llm_rerank_payload_includes_origin_and_confidence_metadata(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    settings.scoring.llm_rerank_enabled = True
    run_migrations(settings.paths.db_path)

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    captured: dict[str, object] = {}

    def _fake_generate_with_prompt(*args, **kwargs):
        captured["candidate_items_json"] = kwargs["variables"]["candidate_items_json"]

        class _Result:
            text = json.dumps({"ranking": []})

        class _Runtime:
            result = _Result()

        return _Runtime()

    class _FakeProvider:
        pass

    with (
        patch(
            "brain.work_graph.service._build_work_graph_llm_provider", return_value=_FakeProvider()
        ),
        patch(
            "brain.work_graph.service.generate_with_prompt", side_effect=_fake_generate_with_prompt
        ),
    ):
        payload = service.snapshot(
            operator_context={
                "project_summaries": [],
                "commitments": [
                    {
                        "commitment_id": "com_meeting_1",
                        "title": "Finalize launch checklist",
                        "status": "open",
                        "priority": "high",
                        "due_date": "2026-04-19",
                        "project_id": "proj_alpha",
                        "owner": "Alice",
                        "owner_person_id": "person_alice",
                        "origin_type": "meeting",
                        "origin_ref": "/tmp/meeting.md",
                        "metadata": {
                            "meeting_title": "Launch Sync",
                            "meeting_engine": "adk",
                            "extraction_mode": "adk",
                            "extraction_confidence": 0.82,
                        },
                    }
                ],
                "scheduled_tasks": [],
                "stale_commitments": [],
                "pending_governed_actions": [],
                "pending_draft_sends": [],
                "pending_commitment_reminders": [],
                "recent_denied_actions": [],
                "open_loops": [],
                "upcoming_events": [],
                "dormant_projects": [],
                "decision_watchlist": [],
                "inbox_threads": [],
            },
            limit=6,
        )

    assert payload["summary"]["ranking_mode"] == "rule"
    candidates = json.loads(str(captured["candidate_items_json"]))
    assert candidates[0]["origin_type"] == "meeting"
    assert candidates[0]["meeting_engine"] == "adk"
    assert candidates[0]["extraction_mode"] == "adk"
    assert candidates[0]["extraction_confidence"] == 0.82


def test_work_graph_sync_projects_open_loops_and_working_set_into_graph(test_env):
    settings = get_settings()
    repo_root = test_env["temp_dir"]
    settings.shell_exec.cwd_root = repo_root
    run_migrations(settings.paths.db_path)

    store = ProjectStore(settings.paths.db_path)
    project = store.create_project("Beta")
    commitment = store.create_commitment(
        "Ship beta",
        project_id=project.project_id,
        owner="bob",
        owner_person_id="person_bob",
        origin_type="meeting",
        origin_ref=str(settings.paths.vault / "meeting.md"),
        metadata={
            "meeting_title": "Beta Sync",
            "meeting_date": "2026-04-19",
            "meeting_engine": "adk",
            "extraction_mode": "adk",
            "extraction_confidence": 0.82,
            "evidence_text": "Bob will ship beta by Friday.",
            "commitment_keywords": ["will"],
        },
    )
    reminder = GovernedActionStore(settings.paths.db_path).create_action(
        action_type="commitment_reminder",
        title="Send reminder for commitment 'Ship beta'",
        target="bob",
        status="pending_approval",
        requires_approval=True,
        approval_status="pending",
        source_ref=commitment.commitment_id,
        metadata={"commitment_id": commitment.commitment_id, "owner_person_id": "person_bob"},
    )
    _ = reminder
    store.create_task(
        "Draft beta note",
        project_id=project.project_id,
        owner="bob",
        owner_person_id="person_bob",
    )

    vault_file = settings.paths.vault / "focus.md"
    vault_file.write_text("TODO: review beta risks\n", encoding="utf-8")

    run_context = RunContext.create(agent_name="wg-test")
    run_context.session_id = "sess_wg_1"
    run_context.intent = "Ship beta safely"
    run_context.working_set.touch_file("brain/agent/tools.py", reason="read")
    run_context.working_set.touch_symbol("brain.agent.tools.AgentToolRegistry", reason="inspect")

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=repo_root,
    )
    stats = service.sync_graph(run_context=run_context)
    assert stats["nodes_upserted"] >= 5
    assert stats["edges_upserted"] >= 3

    graph = ContextGraphStore(settings.paths.db_path)
    project_nodes = graph.query_nodes("type:Project")
    focus_nodes = graph.query_nodes("type:WorkFocus")
    code_files = graph.query_nodes("type:CodeFile")
    open_loops = graph.query_nodes("type:OpenLoop")
    people = graph.query_nodes("type:Person")
    commitment_nodes = graph.query_nodes("type:Commitment")
    action_nodes = graph.query_nodes("type:Action")

    assert any(row["name"] == "Beta" for row in project_nodes)
    assert focus_nodes
    assert any("brain/agent/tools.py" in row["name"] for row in code_files)
    assert any("review beta risks" in row["name"] for row in open_loops)
    assert any(row["name"] == "bob" for row in people)
    ship_beta = next(row for row in commitment_nodes if row["name"] == "Ship beta")
    ship_beta_metadata = json.loads(ship_beta["metadata_json"])
    reminder_action = next(
        row for row in action_nodes if row["name"] == "Send reminder for commitment 'Ship beta'"
    )
    ship_beta_neighbors = graph.get_node_with_neighbors(ship_beta["node_id"])
    reminder_neighbors = graph.get_node_with_neighbors(reminder_action["node_id"])
    assert ship_beta_metadata["meeting_title"] == "Beta Sync"
    assert ship_beta_metadata["meeting_engine"] == "adk"
    assert ship_beta_metadata["extraction_mode"] == "adk"
    assert ship_beta_metadata["extraction_confidence"] == 0.82
    assert any(item["neighbor_type"] == "Person" for item in ship_beta_neighbors["neighbors"])
    assert any(item["neighbor_type"] == "Person" for item in reminder_neighbors["neighbors"])


def test_work_graph_snapshot_includes_active_inbox_reply_drafts(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="alice@example.com",
        subject="Re: Customer Review",
        body="Thanks for the note. I will confirm the rollout plan shortly.",
        context="inbox_reply:msg_1",
    )
    GovernedActionStore(settings.paths.db_path).create_action(
        action_type="draft_create",
        title="Create inbox reply draft for Customer Review",
        target="alice@example.com",
        status="drafted",
        approval_status="not_required",
        source_type="inbox_reply_draft",
        source_ref="msg_1",
        result_ref=str(draft.path),
        metadata={
            "draft_id": draft.id,
            "thread_id": "thr_1",
            "message_id": "msg_1",
            "target_person_id": "person_alice",
            "target_display_name": "Alice",
        },
    )

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    payload = service.snapshot(limit=8)

    assert payload["summary"]["active_draft_count"] == 1
    assert payload["summary"]["conversation_count"] == 1
    assert any(item["entity_type"] == "draft_followup" for item in payload["top_items"])
    assert payload["active_drafts"][0]["thread_id"] == "thr_1"
    assert payload["active_conversations"][0]["thread_id"] == "thr_1"
    assert payload["people_focus"][0]["display_name"] in {"Alice", "alice@example.com"}


def test_work_graph_snapshot_includes_inbox_threads_waiting_for_reply(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    payload = service.snapshot(
        operator_context={
            "project_summaries": [],
            "commitments": [],
            "scheduled_tasks": [],
            "stale_commitments": [],
            "pending_governed_actions": [],
            "pending_draft_sends": [],
            "pending_commitment_reminders": [],
            "recent_denied_actions": [],
            "open_loops": [],
            "upcoming_events": [],
            "dormant_projects": [],
            "decision_watchlist": [],
            "inbox_threads": [
                {
                    "id": "msg_1",
                    "thread_id": "thr_1",
                    "subject": "Follow up on rollout",
                    "from": "alice@example.com",
                    "reply_to": "alice@example.com",
                    "waiting_state": "needs_reply",
                    "thread_message_count": 3,
                    "participant_addresses": ["alice@example.com", "me@example.com"],
                    "latest_direction": "inbound",
                    "latest_message_id": "msg_1",
                    "latest_message_date": "2026-04-09T08:00:00Z",
                    "derived_commitments": [
                        {
                            "title": "I'll send the detailed plan by Friday",
                            "due_hint": "by Friday",
                            "source_message_id": "msg_2",
                            "source_date": "2026-04-09T07:00:00Z",
                        }
                    ],
                    "target_person_id": "person_alice",
                    "target_display_name": "Alice",
                    "reply_draft_id": "",
                }
            ],
        },
        limit=6,
    )

    assert payload["summary"]["inbox_thread_count"] == 1
    assert payload["summary"]["conversation_count"] == 1
    assert any(item["entity_type"] == "inbox_thread" for item in payload["top_items"])
    assert payload["active_conversations"][0]["thread_id"] == "thr_1"
    assert payload["active_conversations"][0]["thread_message_count"] == 3
    assert payload["active_conversations"][0]["latest_direction"] == "inbound"
    assert payload["summary"]["conversation_commitment_count"] == 1
    assert payload["active_conversations"][0]["derived_commitments"][0]["due_hint"] == "by Friday"
    assert any(item["entity_type"] == "conversation_commitment" for item in payload["top_items"])
    assert payload["people_focus"][0]["person_id"] == "person_alice"


def test_work_graph_snapshot_ranks_conversation_followthrough_commitments(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    payload = service.snapshot(
        operator_context={
            "project_summaries": [],
            "commitments": [
                {
                    "commitment_id": "com_1",
                    "title": "Share the updated timeline",
                    "status": "open",
                    "priority": "medium",
                    "due_date": "2026-04-19",
                    "project_id": "",
                    "owner": "Alice",
                    "owner_person_id": "person_alice",
                    "origin_type": "conversation",
                    "origin_ref": "email_thread_thr_1",
                    "metadata": {"conversation_id": "email_thread_thr_1"},
                }
            ],
            "scheduled_tasks": [],
            "stale_commitments": [],
            "pending_governed_actions": [],
            "pending_draft_sends": [],
            "pending_commitment_reminders": [],
            "recent_denied_actions": [],
            "open_loops": [],
            "upcoming_events": [],
            "dormant_projects": [],
            "decision_watchlist": [],
            "inbox_threads": [],
        },
        limit=8,
    )

    assert payload["summary"]["conversation_followthrough_count"] == 1
    assert any(item["entity_type"] == "conversation_followthrough" for item in payload["top_items"])
    assert any(row["display_name"] == "Alice" for row in payload["people_focus"])


def test_work_graph_snapshot_ranks_meeting_followthrough_commitments(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    payload = service.snapshot(
        operator_context={
            "project_summaries": [],
            "commitments": [
                {
                    "commitment_id": "com_meeting_1",
                    "title": "Finalize launch checklist",
                    "status": "open",
                    "priority": "high",
                    "due_date": "2026-04-19",
                    "project_id": "proj_alpha",
                    "owner": "Alice",
                    "owner_person_id": "person_alice",
                    "origin_type": "meeting",
                    "origin_ref": "/tmp/meeting.md",
                    "metadata": {
                        "meeting_title": "Launch Sync",
                        "meeting_engine": "adk",
                        "extraction_mode": "adk",
                        "extraction_confidence": 0.82,
                    },
                }
            ],
            "scheduled_tasks": [],
            "stale_commitments": [],
            "pending_governed_actions": [],
            "pending_draft_sends": [],
            "pending_commitment_reminders": [],
            "recent_denied_actions": [],
            "open_loops": [],
            "upcoming_events": [],
            "dormant_projects": [],
            "decision_watchlist": [],
            "inbox_threads": [],
        },
        limit=8,
    )

    assert payload["summary"]["meeting_followthrough_count"] == 1
    item = next(
        item for item in payload["top_items"] if item["entity_type"] == "meeting_followthrough"
    )
    assert item["meeting_engine"] == "adk"
    assert item["extraction_mode"] == "adk"
    assert item["extraction_confidence"] == 0.82
    assert any(row["display_name"] == "Alice" for row in payload["people_focus"])


def test_work_graph_snapshot_hides_promoted_conversation_commitments_from_ranked_items(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    payload = service.snapshot(
        operator_context={
            "project_summaries": [],
            "commitments": [],
            "scheduled_tasks": [],
            "stale_commitments": [],
            "pending_governed_actions": [],
            "pending_draft_sends": [],
            "pending_commitment_reminders": [],
            "recent_denied_actions": [],
            "open_loops": [],
            "upcoming_events": [],
            "dormant_projects": [],
            "decision_watchlist": [],
            "inbox_threads": [
                {
                    "id": "msg_1",
                    "conversation_id": "email_thread_thr_1",
                    "thread_id": "thr_1",
                    "subject": "Follow up on rollout",
                    "from": "alice@example.com",
                    "reply_to": "alice@example.com",
                    "waiting_state": "needs_reply",
                    "target_person_id": "person_alice",
                    "target_display_name": "Alice",
                    "reply_draft_id": "",
                    "derived_commitments": [
                        {
                            "title": "I'll send the detailed plan by Friday",
                            "due_hint": "by Friday",
                            "source_message_id": "msg_2",
                            "source_date": "2026-04-09T07:00:00Z",
                            "promoted_commitment_id": "com_existing",
                        }
                    ],
                }
            ],
        },
        limit=6,
    )

    assert payload["summary"]["conversation_commitment_count"] == 0
    assert not any(
        item["entity_type"] == "conversation_commitment" for item in payload["top_items"]
    )


def test_work_graph_snapshot_does_not_rank_queued_reply_threads_as_new_reply_work(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=Path(settings.shell_exec.cwd_root),
    )
    payload = service.snapshot(
        operator_context={
            "project_summaries": [],
            "commitments": [],
            "scheduled_tasks": [],
            "stale_commitments": [],
            "pending_governed_actions": [],
            "pending_draft_sends": [],
            "pending_commitment_reminders": [],
            "recent_denied_actions": [],
            "open_loops": [],
            "upcoming_events": [],
            "dormant_projects": [],
            "decision_watchlist": [],
            "inbox_threads": [
                {
                    "id": "msg_1",
                    "thread_id": "thr_1",
                    "subject": "Follow up on rollout",
                    "from": "alice@example.com",
                    "reply_to": "alice@example.com",
                    "waiting_state": "queued_send",
                    "target_person_id": "person_alice",
                    "target_display_name": "Alice",
                    "reply_draft_id": "draft_1",
                    "reply_send_action_id": "act_1",
                }
            ],
        },
        limit=6,
    )

    assert payload["summary"]["inbox_thread_count"] == 1
    assert payload["summary"]["conversation_count"] == 1
    assert not any(item["entity_type"] == "inbox_thread" for item in payload["top_items"])
    assert payload["active_conversations"][0]["waiting_state"] == "queued_send"
    assert payload["people_focus"][0]["person_id"] == "person_alice"
    assert "reply send is queued" in payload["people_focus"][0]["reason_summary"]


def test_work_graph_sync_projects_conversations_and_drafts_into_graph(test_env):
    settings = get_settings()
    repo_root = test_env["temp_dir"]
    settings.shell_exec.cwd_root = repo_root
    run_migrations(settings.paths.db_path)

    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="alice@example.com",
        subject="Re: Customer Review",
        body="Thanks for the note.",
        context="inbox_reply:msg_1",
    )
    GovernedActionStore(settings.paths.db_path).create_action(
        action_type="draft_create",
        title="Create inbox reply draft for Customer Review",
        target="alice@example.com",
        status="drafted",
        approval_status="not_required",
        source_type="inbox_reply_draft",
        source_ref="msg_1",
        result_ref=str(draft.path),
        metadata={
            "draft_id": draft.id,
            "thread_id": "thr_1",
            "message_id": "msg_1",
            "target_person_id": "person_alice",
            "target_display_name": "Alice",
        },
    )
    GovernedActionStore(settings.paths.db_path).create_action(
        action_type="draft_send",
        title="Send inbox reply draft",
        target="alice@example.com",
        status="pending_approval",
        requires_approval=True,
        approval_status="pending",
        source_type="inbox_reply_draft",
        source_ref="msg_1",
        metadata={
            "draft_id": draft.id,
            "thread_id": "thr_1",
            "message_id": "msg_1",
            "target_person_id": "person_alice",
            "target_display_name": "Alice",
        },
    )

    service = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=repo_root,
    )
    stats = service.sync_graph(
        operator_context={
            "project_summaries": [],
            "commitments": [],
            "scheduled_tasks": [],
            "stale_commitments": [],
            "pending_governed_actions": GovernedActionStore(settings.paths.db_path).list_actions(
                limit=20
            ),
            "pending_draft_sends": [],
            "pending_commitment_reminders": [],
            "recent_denied_actions": [],
            "open_loops": [],
            "upcoming_events": [],
            "dormant_projects": [],
            "decision_watchlist": [],
            "inbox_threads": [
                {
                    "id": "msg_1",
                    "thread_id": "thr_1",
                    "subject": "Customer Review",
                    "from": "alice@example.com",
                    "reply_to": "alice@example.com",
                    "waiting_state": "queued_send",
                    "target_person_id": "person_alice",
                    "target_display_name": "Alice",
                    "reply_draft_id": draft.id,
                    "reply_send_action_id": "",
                    "derived_commitments": [
                        {
                            "title": "I'll send the updated timeline by Friday",
                            "due_hint": "by Friday",
                            "source_message_id": "msg_2",
                            "source_date": "2026-04-09T07:00:00Z",
                        }
                    ],
                }
            ],
        }
    )
    assert stats["nodes_upserted"] >= 3

    graph = ContextGraphStore(settings.paths.db_path)
    conversations = graph.query_nodes("type:Conversation")
    drafts = graph.query_nodes("type:Draft")
    inbox_threads = graph.query_nodes("type:InboxThread")
    commitment_nodes = graph.query_nodes("type:ConversationCommitment")
    assert any(row["name"] == "Customer Review" for row in conversations)
    conversation = next(row for row in conversations if row["name"] == "Customer Review")
    detail = graph.get_node_with_neighbors(conversation["node_id"])
    neighbor_types = {row["neighbor_type"] for row in detail["neighbors"]}
    assert "Draft" in neighbor_types
    assert "InboxThread" in neighbor_types
    assert "ConversationCommitment" in neighbor_types
    assert drafts
    assert inbox_threads
    assert commitment_nodes

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.actions import GovernedActionStore
from brain.cli import app
from brain.cli.drafts_cmd import _draft_delivery_summary_map
from brain.config import get_settings
from brain.connectors.gmail import GmailMessage
from brain.drafts import DraftManager, DraftStatus
from brain.projects.store import ProjectStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_meeting_followup_draft_creates_draft_and_logs_action(test_env):
    create_project = runner.invoke(app, ["projects", "create", "Alpha"])
    assert create_project.exit_code == 0, create_project.stdout

    settings = get_settings()
    project_store = ProjectStore(settings.paths.db_path)
    project = project_store.get_project(project_store.list_projects()[0]["project_id"])
    assert project is not None

    transcript = test_env["vault"] / "alpha_followup.md"
    transcript.write_text(
        """
# Alpha Sync

Decisions:
- Decision: Keep the alpha rollout internal because onboarding is still fragile

Actions:
- Action: @alice to finalize the launch checklist due: 2026-04-12 priority: high
- Follow-up: @bob to draft the internal launch note by 2026-04-13

Questions:
- Open question: Do we need one more dry run?
""".strip(),
        encoding="utf-8",
    )

    close_result = runner.invoke(
        app,
        [
            "meeting",
            "close",
            str(transcript),
            "--meeting-title",
            "Alpha Sync",
            "--meeting-date",
            "2026-04-09",
            "--project",
            "Alpha",
            "--project-id",
            project.project_id,
            "--engine",
            "local",
        ],
    )
    assert close_result.exit_code == 0, close_result.stdout

    result = runner.invoke(
        app,
        [
            "drafts",
            "meeting-followup",
            "--to",
            "team@example.com",
            "--project-id",
            project.project_id,
            "--no-llm",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)

    draft_path = Path(payload["draft_path"])
    assert draft_path.exists()
    text = draft_path.read_text(encoding="utf-8")
    assert "Follow-up: Alpha Sync (2026-04-09)" in text
    assert "Decisions" in text
    assert "Commitments" in text
    assert "finalize the launch checklist" in text
    assert "Open questions" in text

    action_store = GovernedActionStore(settings.paths.db_path)
    action = action_store.get_action(payload["action_id"])
    assert action is not None
    assert action.action_type == "draft_create"
    assert action.status == "drafted"
    assert action.target == "team@example.com"
    assert action.metadata["draft_id"] == payload["draft_id"]


def test_meeting_followup_draft_rejects_missing_closed_meeting(test_env):
    result = runner.invoke(
        app,
        [
            "drafts",
            "meeting-followup",
            "--to",
            "team@example.com",
            "--no-llm",
        ],
    )
    assert result.exit_code == 1
    assert "No matching closed meeting found" in result.stdout


def test_inbox_reply_draft_creates_draft_and_logs_action(test_env):
    settings = get_settings()

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            assert max_results == 10
            assert query == "is:unread"
            return [{"id": "msg_1"}, {"id": "msg_2"}]

        def get_message(self, message_id: str) -> GmailMessage:
            rows = {
                "msg_1": GmailMessage(
                    id="msg_1",
                    thread_id="thr_1",
                    subject="Customer Review",
                    sender="Alice <alice@example.com>",
                    recipient="me@example.com",
                    date="2026-04-09T09:00:00Z",
                    snippet="Can you confirm the updated rollout plan?",
                    body_text="Can you confirm the updated rollout plan and next step?",
                    labels=["INBOX"],
                ),
                "msg_2": GmailMessage(
                    id="msg_2",
                    thread_id="thr_1",
                    subject="Customer Review",
                    sender="me@example.com",
                    recipient="alice@example.com",
                    date="2026-04-08T12:00:00Z",
                    snippet="Shared the previous timeline.",
                    body_text="I shared the previous timeline yesterday.",
                    labels=["SENT"],
                ),
            }
            return rows[message_id]

        def get_thread(self, thread_id: str):
            assert thread_id == "thr_1"
            return [self.get_message("msg_2"), self.get_message("msg_1")]

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        drafts=settings.drafts,
        proactivity=settings.proactivity,
        connectors=SimpleNamespace(gmail=SimpleNamespace(enabled=True)),
    )

    with (
        patch("brain.cli.drafts_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(
            app,
            [
                "drafts",
                "inbox-reply",
                "customer",
                "--no-llm",
                "--json",
            ],
        )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    draft_path = Path(payload["draft_path"])
    assert draft_path.exists()
    text = draft_path.read_text(encoding="utf-8")
    assert "Re: Customer Review" in text
    assert "Thanks for your note about Customer Review." in text
    assert "recent thread history (2 messages)" in text

    action = GovernedActionStore(settings.paths.db_path).get_action(payload["action_id"])
    assert action is not None
    assert action.action_type == "draft_create"
    assert action.target == "alice@example.com"
    assert action.metadata["message_id"] == "msg_1"
    assert action.metadata["thread_id"] == "thr_1"
    assert str(action.metadata.get("target_person_id") or "").startswith("person_")


def test_inbox_reply_draft_rejects_missing_message(test_env):
    settings = get_settings()

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return []

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        drafts=settings.drafts,
        proactivity=settings.proactivity,
        connectors=SimpleNamespace(gmail=SimpleNamespace(enabled=True)),
    )

    with (
        patch("brain.cli.drafts_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["drafts", "inbox-reply", "--no-llm"])

    assert result.exit_code == 1
    assert "No matching Gmail message found" in result.stdout


def test_project_update_draft_creates_draft_and_logs_action(test_env):
    create_project = runner.invoke(
        app,
        [
            "projects",
            "create",
            "Gamma",
            "--description",
            "Ship gamma",
            "--priority",
            "high",
        ],
    )
    assert create_project.exit_code == 0, create_project.stdout

    settings = get_settings()
    project_store = ProjectStore(settings.paths.db_path)
    project = project_store.get_project(project_store.list_projects()[0]["project_id"])
    assert project is not None

    transcript = test_env["vault"] / "gamma_sync.md"
    transcript.write_text(
        """
# Gamma Sync

Decisions:
- Decision: Keep gamma rollout limited to pilot customers this week

Actions:
- Action: @alice to finalize the pilot checklist due: 2026-04-14 priority: high
- Follow-up: @bob to prepare the stakeholder note by 2026-04-15
""".strip(),
        encoding="utf-8",
    )

    close_result = runner.invoke(
        app,
        [
            "meeting",
            "close",
            str(transcript),
            "--meeting-title",
            "Gamma Sync",
            "--meeting-date",
            "2026-04-09",
            "--project",
            project.name,
            "--project-id",
            project.project_id,
            "--engine",
            "local",
        ],
    )
    assert close_result.exit_code == 0, close_result.stdout

    result = runner.invoke(
        app,
        [
            "drafts",
            "project-update",
            project.project_id,
            "--to",
            "stakeholders@example.com",
            "--no-llm",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)

    draft_path = Path(payload["draft_path"])
    assert draft_path.exists()
    text = draft_path.read_text(encoding="utf-8")
    assert "Project Update: Gamma" in text
    assert "Current status" in text
    assert "Latest meeting" in text
    assert "Gamma Sync on 2026-04-09" in text
    assert "Recent decisions" in text
    assert "pilot customers this week" in text
    assert "Next actions" in text
    assert "finalize the pilot checklist" in text

    action = GovernedActionStore(settings.paths.db_path).get_action(payload["action_id"])
    assert action is not None
    assert action.action_type == "draft_create"
    assert action.target == "stakeholders@example.com"
    assert action.metadata["project_id"] == project.project_id
    assert action.metadata["project_name"] == "Gamma"


def test_project_update_draft_rejects_missing_project(test_env):
    result = runner.invoke(
        app,
        [
            "drafts",
            "project-update",
            "proj_missing",
            "--to",
            "stakeholders@example.com",
            "--no-llm",
        ],
    )
    assert result.exit_code == 1
    assert "Project not found" in result.stdout


def test_decision_memo_draft_creates_draft_and_logs_action(test_env):
    source = test_env["vault"] / "decision_note.md"
    source.write_text(
        """
# Rollout Decision

DECISION: Keep the rollout limited to pilot customers this month
rationale: onboarding load is still high and support coverage is thin
alternative: Expand to all customers immediately
[[Customer Ops]]
""".strip(),
        encoding="utf-8",
    )

    extract = runner.invoke(
        app,
        [
            "decisions",
            "extract",
            str(source),
            "--project",
            "alpha",
        ],
    )
    assert extract.exit_code == 0, extract.stdout

    settings = get_settings()
    result = runner.invoke(
        app,
        [
            "drafts",
            "decision-memo",
            "--to",
            "leaders@example.com",
            "--project",
            "alpha",
            "--no-llm",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)

    draft_path = Path(payload["draft_path"])
    assert draft_path.exists()
    text = draft_path.read_text(encoding="utf-8")
    assert "Decision Memo: Keep the rollout limited to pilot customers this month" in text
    assert "Rationale" in text
    assert "onboarding load is still high" in text
    assert "Alternatives considered" in text
    assert "Expand to all customers immediately" in text
    assert "Impacted entities" in text
    assert "Customer Ops" in text

    action = GovernedActionStore(settings.paths.db_path).get_action(payload["action_id"])
    assert action is not None
    assert action.action_type == "draft_create"
    assert action.target == "leaders@example.com"
    assert action.metadata["decision_title"] == payload["decision_title"]
    assert action.metadata["project"] == "alpha"


def test_decision_memo_draft_rejects_missing_decision(test_env):
    result = runner.invoke(
        app,
        [
            "drafts",
            "decision-memo",
            "--to",
            "leaders@example.com",
            "--no-llm",
        ],
    )
    assert result.exit_code == 1
    assert "No matching decision found" in result.stdout


def test_draft_send_governed_queues_pending_action(test_env):
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="recipient@example.com",
        subject="Governed send",
        body="Queued for approval.",
        context="test",
    )

    result = runner.invoke(
        app,
        [
            "drafts",
            "send",
            draft.id,
            "--governed",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["draft_id"] == draft.id
    assert payload["status"] == "pending_approval"
    assert payload["approval_status"] == "pending"

    action = GovernedActionStore(settings.paths.db_path).get_action(payload["action_id"])
    assert action is not None
    assert action.action_type == "draft_send"
    assert action.status == "pending_approval"
    assert action.approval_status == "pending"
    assert str(action.metadata.get("target_person_id") or "").startswith("person_")

    refreshed = manager.get(draft.id)
    assert refreshed is not None
    assert refreshed.status == DraftStatus.ACTIVE

    listed = runner.invoke(app, ["drafts", "list"])
    assert listed.exit_code == 0, listed.stdout
    assert draft.id in listed.stdout
    assert "Delivery" in listed.stdout
    assert "queued_for_" in listed.stdout


def test_draft_show_surfaces_linked_governed_send_actions(test_env):
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="show@example.com",
        subject="Show linked send",
        body="This draft should display its governed send state.",
        context="show_governed_send",
    )

    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    shown = runner.invoke(app, ["drafts", "show", draft.id])
    assert shown.exit_code == 0, shown.stdout
    assert "Governed Sends:" in shown.stdout
    assert action_id in shown.stdout
    assert "status=pending_approval" in shown.stdout
    assert "approval=pending" in shown.stdout


def test_drafts_approvals_lists_pending_draft_sends(test_env):
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="approvals@example.com",
        subject="Needs approval",
        body="Queue this for approval.",
        context="approval_list",
    )
    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    listed = runner.invoke(app, ["drafts", "approvals", "--json"])
    assert listed.exit_code == 0, listed.stdout
    rows = json.loads(listed.stdout)
    assert rows[0]["action_id"] == action_id
    assert rows[0]["draft_id"] == draft.id
    assert rows[0]["draft_subject"] == "Needs approval"
    assert rows[0]["draft_to"] == "approvals@example.com"
    assert rows[0]["draft_path"].endswith(f"{draft.id}.md")
    assert "Queue this for approval." in rows[0]["body_preview"]

    listed_text = runner.invoke(app, ["drafts", "approvals"])
    assert listed_text.exit_code == 0, listed_text.stdout
    assert "Pending Draft Approvals" in listed_text.stdout
    assert "Needs approval" in listed_text.stdout
    assert "Preview" in listed_text.stdout


def test_drafts_approve_send_executes_pending_draft_send(test_env):
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="approvals@example.com",
        subject="Approve this send",
        body="Please approve this draft send.",
        context="approval_send",
    )
    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    class FakeGmail:
        def send_message(self, *, to: str, subject: str, body: str):
            assert to == "approvals@example.com"
            assert subject == "Approve this send"
            assert "Please approve this draft send." in body
            return {"id": "gmail_msg_approve_send"}

    with patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()):
        approved = runner.invoke(app, ["drafts", "approve-send", action_id, "--json"])

    assert approved.exit_code == 0, approved.stdout
    payload = json.loads(approved.stdout)
    assert payload["status"] == "executed"
    assert payload["result_ref"] == "gmail_msg_approve_send"

    refreshed = manager.get(draft.id)
    assert refreshed is not None
    assert refreshed.status == DraftStatus.SENT

    listed = runner.invoke(app, ["drafts", "list", "--status", "all"])
    assert listed.exit_code == 0, listed.stdout
    assert draft.id in listed.stdout
    assert _draft_delivery_summary_map()[draft.id] == "sent_via_governed"


def test_drafts_history_shows_governed_send_decisions(test_env):
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="history@example.com",
        subject="History draft",
        body="Track my governed send history.",
        context="history_send",
    )
    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    denied = runner.invoke(
        app,
        [
            "drafts",
            "deny-send",
            action_id,
            "--approver",
            "alex",
            "--why",
            "needs one more edit",
            "--json",
        ],
    )
    assert denied.exit_code == 0, denied.stdout

    history_json = runner.invoke(app, ["drafts", "history", draft.id, "--json"])
    assert history_json.exit_code == 0, history_json.stdout
    payload = json.loads(history_json.stdout)
    assert payload["draft_id"] == draft.id
    assert payload["delivery"] == "approval_denied"
    assert len(payload["actions"]) == 1
    assert payload["actions"][0]["action_id"] == action_id
    assert payload["actions"][0]["status"] == "denied"
    assert payload["actions"][0]["approval_status"] == "denied"
    assert payload["actions"][0]["approvals"][0]["decision"] == "denied"
    assert payload["actions"][0]["approvals"][0]["approver"] == "alex"
    assert payload["actions"][0]["approvals"][0]["rationale"] == "needs one more edit"

    history_text = runner.invoke(app, ["drafts", "history", draft.id])
    assert history_text.exit_code == 0, history_text.stdout
    assert "Draft Send History" in history_text.stdout
    assert action_id in history_text.stdout
    assert "Approvals for" in history_text.stdout
    assert "denied by alex" in history_text.stdout


def test_drafts_requeue_send_creates_new_pending_action_after_denial(test_env):
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="requeue@example.com",
        subject="Requeue this send",
        body="This draft should be requeued after denial.",
        context="requeue_send",
    )

    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    denied_action_id = json.loads(queued.stdout)["action_id"]

    denied = runner.invoke(
        app,
        ["drafts", "deny-send", denied_action_id, "--approver", "alex", "--json"],
    )
    assert denied.exit_code == 0, denied.stdout

    requeued = runner.invoke(app, ["drafts", "requeue-send", draft.id, "--json"])
    assert requeued.exit_code == 0, requeued.stdout
    payload = json.loads(requeued.stdout)
    assert payload["draft_id"] == draft.id
    assert payload["status"] == "pending_approval"
    assert payload["approval_status"] == "pending"
    assert payload["requeued_from_action_id"] == denied_action_id
    assert payload["action_id"] != denied_action_id

    action = GovernedActionStore(settings.paths.db_path).get_action(payload["action_id"])
    assert action is not None
    assert action.action_type == "draft_send"
    assert action.status == "pending_approval"
    assert action.approval_status == "pending"
    assert action.metadata["requeued_from_action_id"] == denied_action_id

    history_json = runner.invoke(app, ["drafts", "history", draft.id, "--json"])
    assert history_json.exit_code == 0, history_json.stdout
    history = json.loads(history_json.stdout)
    assert history["delivery"] == "queued_for_approval"
    assert [row["action_id"] for row in history["actions"]] == [
        payload["action_id"],
        denied_action_id,
    ]

    listed = runner.invoke(app, ["drafts", "list", "--status", "all"])
    assert listed.exit_code == 0, listed.stdout
    assert draft.id in listed.stdout
    summary = _draft_delivery_summary_map()[draft.id]
    assert summary.startswith("queued_for_approval")
    assert "requeued" in summary
    assert "1 denied" in summary


def test_drafts_requeue_send_rejects_pending_governed_send(test_env):
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="pending@example.com",
        subject="Already queued",
        body="This draft already has a pending governed send.",
        context="pending_requeue",
    )

    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    requeued = runner.invoke(app, ["drafts", "requeue-send", draft.id])
    assert requeued.exit_code == 1
    assert "already has a pending governed send" in requeued.stdout
    assert action_id in requeued.stdout

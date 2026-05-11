"""Personal Work Graph snapshot + graph projection.

This service turns today's live operator state into one ranked, cross-domain
view of what matters now. It does two things:

1. Build a ranked snapshot from projects, commitments, tasks, approvals,
   open loops, upcoming events, and the active run working set.
2. Project that state into the shared graph tables so other surfaces can
   traverse it without rebuilding ad hoc joins.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from brain.actions import GovernedActionStore
from brain.chat.antahkarana import build_chat_antahkarana_context
from brain.config import get_settings
from brain.decisions.store import RuntimeDecisionStore
from brain.drafts import DraftManager, DraftStatus
from brain.eval.prompt_runtime import generate_with_prompt
from brain.graph.models import GraphEdge, GraphNode
from brain.graph.store import ContextGraphStore
from brain.open_loops import scan_open_loops
from brain.projects.store import ProjectStore
from brain.prompts import PromptStore
from brain.providers import make_provider
from brain.state import run_migrations

_PROMPT_STORE = PromptStore(allow_overrides=False)


def _stable_node_id(node_type: str, stable_id: str) -> str:
    digest = hashlib.sha1(f"{node_type}:{stable_id}".encode("utf-8")).hexdigest()[:14]
    return f"{node_type.lower()}_{digest}"


def _stable_edge_id(from_node_id: str, to_node_id: str, edge_type: str, evidence: str) -> str:
    digest = hashlib.sha1(
        f"{from_node_id}:{to_node_id}:{edge_type}:{evidence}".encode("utf-8")
    ).hexdigest()[:16]
    return f"edge_{digest}"


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _person_key(person_id: str | None, display_name: str | None) -> str | None:
    pid = str(person_id or "").strip()
    if pid:
        return f"person:{pid}"
    name = str(display_name or "").strip().lower()
    if name:
        return f"name:{name}"
    return None


def _person_display_name(person_id: str | None, display_name: str | None) -> str:
    name = str(display_name or "").strip()
    if name:
        return name
    return str(person_id or "").strip() or "unknown owner"


def _conversation_stable_key(
    *,
    thread_id: str | None,
    message_id: str | None,
    draft_id: str | None,
) -> str | None:
    for prefix, value in (
        ("thread", thread_id),
        ("message", message_id),
        ("draft", draft_id),
    ):
        cleaned = str(value or "").strip()
        if cleaned:
            return f"{prefix}:{cleaned}"
    return None


def _conversation_waiting_rank(waiting_state: str) -> int:
    return {
        "needs_reply": 4,
        "drafted_reply": 3,
        "queued_send": 2,
        "sent_reply": 1,
        "draft_active": 1,
    }.get(str(waiting_state or ""), 0)


def _conversation_commitment_score(commitment: dict[str, Any]) -> int:
    due_hint = str(commitment.get("due_hint") or "").strip()
    return 72 if due_hint else 62


def _conversation_followthrough_score(days_until: int) -> int:
    if days_until < 0:
        return 78 + min(abs(days_until), 12)
    if days_until == 0:
        return 74
    if days_until == 1:
        return 70
    return 66


def _meeting_followthrough_score(days_until: int, extraction_confidence: float | None) -> int:
    if days_until < 0:
        base = 80 + min(abs(days_until), 12)
    elif days_until == 0:
        base = 76
    elif days_until == 1:
        base = 72
    else:
        base = 68
    if extraction_confidence is not None:
        base += min(max(int(round(extraction_confidence * 10)) - 6, 0), 3)
    return base


def _parse_json_payload(text: str) -> dict[str, Any] | None:
    cleaned = str(text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        value = json.loads(cleaned)
        if isinstance(value, dict):
            return value
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            value = json.loads(cleaned[start : end + 1])
            if isinstance(value, dict):
                return value
        except Exception:
            return None
    return None


def _build_work_graph_llm_provider(settings: Any) -> Any | None:
    scoring = getattr(settings, "scoring", None)
    chat = getattr(settings, "chat", None)
    if scoring is None or not bool(getattr(scoring, "llm_rerank_enabled", False)):
        return None
    provider_name = str(
        getattr(scoring, "llm_rerank_provider", None) or getattr(chat, "default_provider", "") or ""
    ).strip()
    if not provider_name:
        return None
    model_name = getattr(scoring, "llm_rerank_model", None) or getattr(chat, "default_model", None)
    try:
        return make_provider(provider_name, model_name or None)
    except Exception:
        return None


class WorkGraphService:
    """Rank and project the user's current work graph."""

    def __init__(self, *, db_path: Path, vault_path: Path, repo_root: Path):
        self.db_path = Path(db_path)
        self.vault_path = Path(vault_path)
        self.repo_root = Path(repo_root)
        run_migrations(self.db_path)
        self.project_store = ProjectStore(self.db_path)
        self.action_store = GovernedActionStore(self.db_path)
        self.draft_manager = DraftManager(vault_root=self.vault_path)
        self.graph_store = ContextGraphStore(self.db_path)

    def _base_context(self, *, operator_context: dict[str, Any] | None = None) -> dict[str, Any]:
        ctx = dict(operator_context or {})
        today = _today()

        projects = ctx.get("project_summaries")
        if not isinstance(projects, list):
            projects = self.project_store.list_projects(status="active")
        ctx["project_summaries"] = projects

        commitments = ctx.get("commitments")
        if not isinstance(commitments, list):
            commitments = [
                row
                for row in self.project_store.list_commitments()
                if row.get("status") in {"open", "in_progress"}
            ]
        ctx["commitments"] = commitments

        tasks = ctx.get("scheduled_tasks")
        if not isinstance(tasks, list):
            tasks = [
                row
                for row in self.project_store.list_tasks()
                if row.get("status") in {"pending", "in_progress"}
            ]
        ctx["scheduled_tasks"] = tasks

        stale = ctx.get("stale_commitments")
        if not isinstance(stale, list):
            stale = []
            for row in commitments:
                due_date = _parse_date(str(row.get("due_date") or ""))
                if due_date is None or due_date >= today:
                    continue
                stale.append(
                    {
                        "commitment_id": row.get("commitment_id"),
                        "title": row.get("title"),
                        "due_date": row.get("due_date"),
                        "project_id": row.get("project_id"),
                        "owner": row.get("owner"),
                        "owner_person_id": row.get("owner_person_id"),
                        "days_overdue": (today - due_date).days,
                    }
                )
        ctx["stale_commitments"] = stale

        actions = self.action_store.list_actions(limit=200)
        if not isinstance(ctx.get("pending_governed_actions"), list):
            ctx["pending_governed_actions"] = [
                row
                for row in actions
                if str(row.get("status") or "") == "pending_approval"
                or str(row.get("approval_status") or "") == "pending"
            ]
        if not isinstance(ctx.get("pending_draft_sends"), list):
            ctx["pending_draft_sends"] = [
                row
                for row in ctx["pending_governed_actions"]
                if str(row.get("action_type") or "") in {"draft_send", "email_draft_send"}
            ]
        if not isinstance(ctx.get("pending_commitment_reminders"), list):
            ctx["pending_commitment_reminders"] = [
                row
                for row in ctx["pending_governed_actions"]
                if str(row.get("action_type") or "") == "commitment_reminder"
            ]
        if not isinstance(ctx.get("recent_denied_actions"), list):
            ctx["recent_denied_actions"] = [
                row for row in actions if str(row.get("approval_status") or "") == "denied"
            ][:20]

        if not isinstance(ctx.get("active_drafts"), list):
            draft_create_by_id: dict[str, dict[str, Any]] = {}
            latest_send_by_id: dict[str, dict[str, Any]] = {}
            for row in actions:
                metadata = row.get("metadata") or {}
                draft_id = str(metadata.get("draft_id") or row.get("source_ref") or "")
                if not draft_id:
                    continue
                action_type = str(row.get("action_type") or "")
                if action_type == "draft_create" and draft_id not in draft_create_by_id:
                    draft_create_by_id[draft_id] = row
                if (
                    action_type in {"draft_send", "email_draft_send"}
                    and draft_id not in latest_send_by_id
                ):
                    latest_send_by_id[draft_id] = row

            ctx["active_drafts"] = []
            for draft in self.draft_manager.list(DraftStatus.ACTIVE):
                create_action = draft_create_by_id.get(draft.id) or {}
                create_meta = create_action.get("metadata") or {}
                send_action = latest_send_by_id.get(draft.id) or {}
                send_meta = send_action.get("metadata") or {}
                ctx["active_drafts"].append(
                    {
                        "draft_id": draft.id,
                        "to": draft.to,
                        "subject": draft.subject,
                        "path": str(draft.path) if draft.path else "",
                        "context": draft.context,
                        "source_type": create_action.get("source_type") or "",
                        "source_ref": create_action.get("source_ref") or "",
                        "message_id": create_meta.get("message_id") or "",
                        "thread_id": create_meta.get("thread_id") or "",
                        "reply_to": create_meta.get("reply_to") or draft.to,
                        "target_person_id": create_meta.get("target_person_id")
                        or send_meta.get("target_person_id")
                        or "",
                        "target_display_name": create_meta.get("target_display_name")
                        or send_meta.get("target_display_name")
                        or draft.to,
                        "send_action_id": send_action.get("action_id") or "",
                        "send_status": send_action.get("status") or "",
                        "send_approval_status": send_action.get("approval_status") or "",
                    }
                )

        if not isinstance(ctx.get("inbox_threads"), list):
            try:
                from datetime import timedelta

                from brain.apple.service import AppleIntegrationService

                _settings = get_settings()
                _apple = AppleIntegrationService(settings=_settings)
                _mail = _apple.search_mail("", unread_only=True, limit=20)
                _threads = []
                for _msg in _mail.messages:
                    _sender_email = str(_msg.sender.email or "").strip()
                    _sender_name = str(_msg.sender.display_name or "").strip()
                    _received = _msg.received_at
                    _latest_date = _received.isoformat() if _received else ""
                    _threads.append(
                        {
                            "thread_id": _msg.stable_ref,
                            "id": _msg.message_id,
                            "subject": _msg.subject,
                            "from": _sender_email,
                            "reply_to": _sender_email,
                            "target_display_name": _sender_name,
                            "waiting_state": "needs_reply",
                            "target_person_id": "",
                            "latest_message_date": _latest_date,
                            "thread_message_count": 1,
                            "participant_addresses": [_sender_email] if _sender_email else [],
                            "latest_direction": "inbound",
                            "latest_message_id": _msg.message_id,
                            "derived_commitments": [],
                            "reply_send_action_id": "",
                        }
                    )
                ctx["inbox_threads"] = _threads
            except Exception:
                ctx["inbox_threads"] = []

        if not isinstance(ctx.get("open_loops"), list):
            ctx["open_loops"] = scan_open_loops(self.vault_path, limit=50)

        if not isinstance(ctx.get("decision_watchlist"), list):
            try:
                decision_store = RuntimeDecisionStore(self.db_path)
                ctx["decision_watchlist"] = decision_store.watchlist(
                    review_after_days=14, at_risk_after_days=30, limit=20
                )
            except Exception:
                ctx["decision_watchlist"] = []

        if not isinstance(ctx.get("upcoming_events"), list):
            try:
                from datetime import timedelta

                from brain.apple.service import AppleIntegrationService

                _settings = get_settings()
                _apple = AppleIntegrationService(settings=_settings)
                _now = datetime.now(timezone.utc)
                _cal = _apple.list_upcoming_events(
                    start=_now, end=_now + timedelta(days=7), limit=20
                )
                _events = []
                for _ev in _cal.events:
                    _attendee_emails = [
                        str(_att.person.email or "").strip()
                        for _att in _ev.attendees
                        if _att.person.email
                    ]
                    _events.append(
                        {
                            "id": _ev.event_id,
                            "summary": _ev.title,
                            "start": _ev.start_at.isoformat(),
                            "end": _ev.end_at.isoformat() if _ev.end_at else "",
                            "location": _ev.location or "",
                            "calendar_id": _ev.calendar_id or "",
                            "attendees": _attendee_emails,
                        }
                    )
                ctx["upcoming_events"] = _events
            except Exception:
                ctx["upcoming_events"] = []
        if not isinstance(ctx.get("dormant_projects"), list):
            ctx["dormant_projects"] = []

        project_by_id = {
            str(row.get("project_id") or ""): row for row in projects if row.get("project_id")
        }
        if not ctx["dormant_projects"]:
            dormant_rows: list[dict[str, Any]] = []
            for row in projects:
                latest_date = _parse_date(str(row.get("latest_meeting_date") or ""))
                open_count = int(
                    row.get("open_commitment_count") or row.get("open_task_count") or 0
                )
                if open_count <= 0:
                    continue
                if latest_date is None:
                    dormant_rows.append(
                        {
                            "project_id": row.get("project_id"),
                            "name": row.get("name"),
                            "open_commitment_count": open_count,
                            "latest_meeting_date": None,
                            "days_since_latest_meeting": None,
                        }
                    )
                    continue
                lag = (today - latest_date).days
                if lag >= 14:
                    dormant_rows.append(
                        {
                            "project_id": row.get("project_id"),
                            "name": row.get("name"),
                            "open_commitment_count": open_count,
                            "latest_meeting_date": row.get("latest_meeting_date"),
                            "days_since_latest_meeting": lag,
                        }
                    )
            ctx["dormant_projects"] = dormant_rows

        for row in commitments:
            project_id = str(row.get("project_id") or "")
            project = project_by_id.get(project_id)
            if project is None:
                continue
            project.setdefault("open_commitment_count", 0)
            project["open_commitment_count"] = max(
                int(project.get("open_commitment_count") or 0), 0
            )

        return ctx

    @staticmethod
    def _project_focus_rows(projects: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
        today = _today()
        scored: list[dict[str, Any]] = []
        for row in projects:
            score = (
                int(row.get("open_commitment_count") or 0) * 10
                + int(row.get("open_task_count") or 0) * 6
                + int(row.get("decision_count") or 0) * 3
            )
            deadline = _parse_date(str(row.get("deadline") or ""))
            if deadline is not None:
                days_left = (deadline - today).days
                if days_left < 0:
                    score += 20
                elif days_left <= 3:
                    score += 15
                elif days_left <= 7:
                    score += 10
            scored.append(
                {
                    "project_id": row.get("project_id"),
                    "name": row.get("name"),
                    "priority": row.get("priority"),
                    "status": row.get("status"),
                    "deadline": row.get("deadline"),
                    "open_commitment_count": row.get("open_commitment_count", 0),
                    "open_task_count": row.get("open_task_count", 0),
                    "decision_count": row.get("decision_count", 0),
                    "score": score,
                }
            )
        scored.sort(key=lambda row: int(row.get("score") or 0), reverse=True)
        return scored[:limit]

    def _rerank_items_with_llm(
        self,
        *,
        items: list[dict[str, Any]],
        operator_context: dict[str, Any],
        limit: int,
    ) -> tuple[list[dict[str, Any]], str]:
        try:
            settings = get_settings()
        except Exception:
            return items, "rule"
        provider = _build_work_graph_llm_provider(settings)
        if provider is None:
            return items, "rule"

        candidates = items[: max(limit, 8)]
        if len(candidates) < 2:
            return items, "rule"
        candidate_payload = []
        by_key: dict[str, dict[str, Any]] = {}
        for row in candidates:
            item_key = f"{row.get('entity_type')}:{row.get('entity_id')}"
            by_key[item_key] = row
            candidate_payload.append(
                {
                    "item_id": item_key,
                    "entity_type": row.get("entity_type"),
                    "title": row.get("title"),
                    "why": row.get("why"),
                    "score": row.get("score"),
                    "project_id": row.get("project_id"),
                    "due_date": row.get("due_date"),
                    "owner": row.get("owner"),
                    "origin_type": row.get("origin_type"),
                    "meeting_engine": row.get("meeting_engine"),
                    "extraction_mode": row.get("extraction_mode"),
                    "extraction_confidence": row.get("extraction_confidence"),
                }
            )
        antahkarana_context = ""
        try:
            _, rendered = build_chat_antahkarana_context(
                settings,
                user_input=(
                    "Rank today's work graph priorities for the operator. Prefer what most matters now."  # noqa: E501
                ),
                session_id="work_graph_rerank",
                provider=provider,
                decision_store=None,
                event_log=None,
                callsite="work_graph.rerank.antahkarana",
            )
            antahkarana_context = str(rendered or "")
        except Exception:
            antahkarana_context = ""

        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="work_graph.rerank.messages",
                variables={
                    "candidate_items_json": json.dumps(candidate_payload, ensure_ascii=True),
                    "antahkarana_context": antahkarana_context or "none",
                },
                tools=[],
                tool_choice="none",
                timeout_s=20,
                request_text="Rerank current work graph items for today.",
                context_text=json.dumps(candidate_payload, ensure_ascii=True),
                callsite="work_graph.rerank",
            )
        except Exception:
            return items, "rule"

        parsed = _parse_json_payload(str(getattr(runtime.result, "text", "") or ""))
        rows = parsed.get("ranking") if isinstance(parsed, dict) else None
        if not isinstance(rows, list):
            return items, "rule"

        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in rows:
            if not isinstance(entry, dict):
                continue
            item_key = str(entry.get("item_id") or "").strip()
            row = by_key.get(item_key)
            if row is None or item_key in seen:
                continue
            llm_reason = str(entry.get("why") or "").strip()
            llm_score = entry.get("priority_score")
            updated = dict(row)
            updated["ranked_by"] = "llm"
            if llm_reason:
                updated["llm_why"] = llm_reason
            if isinstance(llm_score, (int, float)):
                updated["llm_priority_score"] = float(llm_score)
            ordered.append(updated)
            seen.add(item_key)

        if not ordered:
            return items, "rule"

        ordered.extend(
            row for row in items if f"{row.get('entity_type')}:{row.get('entity_id')}" not in seen
        )
        return ordered, "llm"

    def snapshot(
        self,
        *,
        operator_context: dict[str, Any] | None = None,
        run_context: Any | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        ctx = self._base_context(operator_context=operator_context)
        today = _today()
        items: list[dict[str, Any]] = []
        people_focus: dict[str, dict[str, Any]] = {}
        conversations: dict[str, dict[str, Any]] = {}

        def _accumulate_conversation(
            *,
            thread_id: str | None,
            message_id: str | None,
            draft_id: str | None,
            title: str | None,
            participant_person_id: str | None,
            participant_display_name: str | None,
            waiting_state: str,
            thread_message_count: int | None = None,
            participant_addresses: list[str] | None = None,
            latest_direction: str | None = None,
            latest_message_id: str | None = None,
            latest_message_date: str | None = None,
            derived_commitments: list[dict[str, Any]] | None = None,
            reply_send_action_id: str | None = None,
            source_type: str | None = None,
        ) -> None:
            stable_key = _conversation_stable_key(
                thread_id=thread_id,
                message_id=message_id,
                draft_id=draft_id,
            )
            if stable_key is None:
                return
            conversation_id = f"email_{stable_key.replace(':', '_')}"
            row = conversations.setdefault(
                stable_key,
                {
                    "conversation_id": conversation_id,
                    "stable_key": stable_key,
                    "thread_id": str(thread_id or "").strip(),
                    "message_id": str(message_id or "").strip(),
                    "title": str(title or thread_id or message_id or draft_id or "").strip(),
                    "participant_person_id": str(participant_person_id or "").strip(),
                    "participant_display_name": _person_display_name(
                        participant_person_id,
                        participant_display_name,
                    ),
                    "waiting_state": str(waiting_state or "").strip(),
                    "thread_message_count": int(thread_message_count or 0),
                    "participant_addresses": list(participant_addresses or []),
                    "latest_direction": str(latest_direction or "").strip(),
                    "latest_message_id": str(latest_message_id or "").strip(),
                    "latest_message_date": str(latest_message_date or "").strip(),
                    "derived_commitments": list(derived_commitments or []),
                    "draft_ids": [],
                    "reply_send_action_ids": [],
                    "source_types": [],
                },
            )
            if title and not row.get("title"):
                row["title"] = str(title)
            if thread_id and not row.get("thread_id"):
                row["thread_id"] = str(thread_id)
            if message_id and not row.get("message_id"):
                row["message_id"] = str(message_id)
            if participant_person_id and not row.get("participant_person_id"):
                row["participant_person_id"] = str(participant_person_id)
            if participant_display_name and (
                not row.get("participant_display_name")
                or row.get("participant_display_name") == "unknown owner"
            ):
                row["participant_display_name"] = str(participant_display_name)
            if int(thread_message_count or 0) > int(row.get("thread_message_count") or 0):
                row["thread_message_count"] = int(thread_message_count or 0)
            if participant_addresses:
                row["participant_addresses"] = list(
                    dict.fromkeys([*row.get("participant_addresses", []), *participant_addresses])
                )
            if latest_direction and not row.get("latest_direction"):
                row["latest_direction"] = str(latest_direction)
            if latest_message_id and not row.get("latest_message_id"):
                row["latest_message_id"] = str(latest_message_id)
            if latest_message_date and not row.get("latest_message_date"):
                row["latest_message_date"] = str(latest_message_date)
            if derived_commitments:
                existing = {
                    f"{str(item.get('title') or '').lower()}|{str(item.get('due_hint') or '').lower()}"  # noqa: E501
                    for item in row.get("derived_commitments", [])
                }
                for item in derived_commitments:
                    key = (
                        f"{str(item.get('title') or '').lower()}|"
                        f"{str(item.get('due_hint') or '').lower()}"
                    )
                    if key not in existing:
                        row.setdefault("derived_commitments", []).append(dict(item))
                        existing.add(key)
            if draft_id and draft_id not in row["draft_ids"]:
                row["draft_ids"].append(str(draft_id))
            if reply_send_action_id and reply_send_action_id not in row["reply_send_action_ids"]:
                row["reply_send_action_ids"].append(str(reply_send_action_id))
            if source_type and source_type not in row["source_types"]:
                row["source_types"].append(str(source_type))
            current_waiting = str(row.get("waiting_state") or "")
            if _conversation_waiting_rank(waiting_state) > _conversation_waiting_rank(
                current_waiting
            ):
                row["waiting_state"] = str(waiting_state)

        def _accumulate_person_focus(
            *,
            person_id: str | None,
            display_name: str | None,
            score_delta: int,
            reason: str,
            commitment_id: str | None = None,
            action_id: str | None = None,
            project_id: str | None = None,
        ) -> None:
            key = _person_key(person_id, display_name)
            if key is None:
                return
            row = people_focus.setdefault(
                key,
                {
                    "person_id": str(person_id or "").strip() or None,
                    "display_name": _person_display_name(person_id, display_name),
                    "score": 0,
                    "linked_commitment_ids": [],
                    "linked_action_ids": [],
                    "project_ids": [],
                    "reasons": [],
                },
            )
            row["score"] = int(row.get("score") or 0) + int(score_delta)
            if reason not in row["reasons"]:
                row["reasons"].append(reason)
            if commitment_id and commitment_id not in row["linked_commitment_ids"]:
                row["linked_commitment_ids"].append(commitment_id)
            if action_id and action_id not in row["linked_action_ids"]:
                row["linked_action_ids"].append(action_id)
            if project_id and project_id not in row["project_ids"]:
                row["project_ids"].append(project_id)

        for row in ctx.get("pending_draft_sends", []):
            metadata = row.get("metadata") or {}
            items.append(
                {
                    "entity_type": "approval",
                    "entity_id": row.get("action_id"),
                    "title": row.get("title") or row.get("action_id"),
                    "score": 98,
                    "why": "draft send approval is waiting",
                    "action_type": row.get("action_type"),
                }
            )
            _accumulate_person_focus(
                person_id=metadata.get("target_person_id"),
                display_name=metadata.get("target_display_name") or row.get("target"),
                score_delta=24,
                reason="draft send approval is queued",
                action_id=str(row.get("action_id") or "") or None,
            )
        for row in ctx.get("pending_commitment_reminders", []):
            metadata = row.get("metadata") or {}
            items.append(
                {
                    "entity_type": "approval",
                    "entity_id": row.get("action_id"),
                    "title": row.get("title") or row.get("action_id"),
                    "score": 90,
                    "why": "commitment reminder approval is waiting",
                    "action_type": row.get("action_type"),
                    "commitment_id": row.get("commitment_id"),
                }
            )
            _accumulate_person_focus(
                person_id=metadata.get("owner_person_id"),
                display_name=row.get("target") or metadata.get("owner"),
                score_delta=28,
                reason="commitment reminder approval is queued",
                commitment_id=str(row.get("commitment_id") or metadata.get("commitment_id") or "")
                or None,
                action_id=str(row.get("action_id") or "") or None,
                project_id=str(metadata.get("project_id") or "") or None,
            )
        for row in ctx.get("recent_denied_actions", [])[:5]:
            metadata = row.get("metadata") or {}
            items.append(
                {
                    "entity_type": "denial",
                    "entity_id": row.get("action_id"),
                    "title": row.get("title") or row.get("action_id"),
                    "score": 82,
                    "why": "a recent denial may be blocking follow-through",
                    "action_type": row.get("action_type"),
                    "commitment_id": row.get("commitment_id"),
                }
            )
            _accumulate_person_focus(
                person_id=metadata.get("owner_person_id"),
                display_name=row.get("target") or metadata.get("owner"),
                score_delta=16,
                reason="follow-through was denied recently",
                commitment_id=str(row.get("commitment_id") or metadata.get("commitment_id") or "")
                or None,
                action_id=str(row.get("action_id") or "") or None,
                project_id=str(metadata.get("project_id") or "") or None,
            )
        for row in ctx.get("stale_commitments", []):
            overdue = int(row.get("days_overdue") or 0)
            items.append(
                {
                    "entity_type": "commitment",
                    "entity_id": row.get("commitment_id"),
                    "title": row.get("title") or row.get("commitment_id"),
                    "score": 75 + min(overdue, 20),
                    "why": f"commitment is overdue by {overdue} day(s)",
                    "project_id": row.get("project_id"),
                    "due_date": row.get("due_date"),
                    "owner": row.get("owner"),
                }
            )
            _accumulate_person_focus(
                person_id=row.get("owner_person_id"),
                display_name=row.get("owner"),
                score_delta=35 + min(overdue, 20),
                reason=f"owns overdue commitment '{row.get('title') or row.get('commitment_id')}'",
                commitment_id=str(row.get("commitment_id") or "") or None,
                project_id=str(row.get("project_id") or "") or None,
            )
        for row in ctx.get("commitments", []):
            due_date = _parse_date(str(row.get("due_date") or ""))
            if due_date is None or due_date < today:
                continue
            days_left = (due_date - today).days
            if days_left > 2:
                continue
            items.append(
                {
                    "entity_type": "commitment",
                    "entity_id": row.get("commitment_id"),
                    "title": row.get("title") or row.get("commitment_id"),
                    "score": 60 if days_left == 2 else 68 if days_left == 1 else 72,
                    "why": f"commitment is due in {days_left} day(s)",
                    "project_id": row.get("project_id"),
                    "due_date": row.get("due_date"),
                    "owner": row.get("owner"),
                }
            )
            _accumulate_person_focus(
                person_id=row.get("owner_person_id"),
                display_name=row.get("owner"),
                score_delta=12 if days_left == 2 else 18 if days_left == 1 else 22,
                reason=f"owns commitment due in {days_left} day(s)",
                commitment_id=str(row.get("commitment_id") or "") or None,
                project_id=str(row.get("project_id") or "") or None,
            )
        for row in ctx.get("decision_watchlist", []):
            items.append(
                {
                    "entity_type": "decision",
                    "entity_id": row.get("decision_id"),
                    "title": row.get("title") or row.get("decision_id"),
                    "score": 74 if row.get("assessment") == "at_risk" else 58,
                    "why": (
                        "decision is at risk because linked work is stale"
                        if row.get("assessment") == "at_risk"
                        else "decision should be reviewed"
                    ),
                    "project_id": row.get("project_id"),
                }
            )
        for row in ctx.get("dormant_projects", []):
            lag = row.get("days_since_latest_meeting")
            items.append(
                {
                    "entity_type": "project",
                    "entity_id": row.get("project_id"),
                    "title": row.get("name") or row.get("project_id"),
                    "score": 55 + min(int(row.get("open_commitment_count") or 0) * 3, 15),
                    "why": (
                        f"project has open work but has been dormant for {lag} day(s)"
                        if lag is not None
                        else "project has open work but no recent meeting signal"
                    ),
                }
            )
        for row in ctx.get("open_loops", [])[:10]:
            mtime_days = int(row.get("mtime_days") or 0)
            score = int(row.get("priority_score") or 44)
            why = "unresolved open loop found in the vault"
            if mtime_days > 90:
                why = f"open loop in a file untouched for {mtime_days} days — may be stale"
            elif mtime_days > 30:
                why = f"open loop in file last modified {mtime_days} days ago"
            items.append(
                {
                    "entity_type": "open_loop",
                    "entity_id": f"{row.get('path')}:{row.get('line')}",
                    "title": row.get("text")
                    or f"{row.get('kind')} {row.get('path')}:{row.get('line')}",
                    "score": score,
                    "why": why,
                    "source_path": row.get("path"),
                    "mtime_days": mtime_days,
                }
            )
        for row in ctx.get("upcoming_events", [])[:3]:
            start_date = _parse_date(str(row.get("start") or ""))
            days = (start_date - today).days if start_date is not None else None
            if days is not None and days > 1:
                continue
            items.append(
                {
                    "entity_type": "event",
                    "entity_id": row.get("id") or f"{row.get('summary')}:{row.get('start')}",
                    "title": row.get("summary") or "(untitled event)",
                    "score": 52 if days == 1 else 58,
                    "why": "calendar event is imminent",
                    "start": row.get("start"),
                }
            )
        for row in ctx.get("inbox_threads", [])[:10]:
            waiting_state = str(row.get("waiting_state") or "")
            _accumulate_conversation(
                thread_id=row.get("thread_id"),
                message_id=row.get("id"),
                draft_id=row.get("reply_draft_id"),
                title=row.get("subject"),
                participant_person_id=row.get("target_person_id"),
                participant_display_name=row.get("target_display_name") or row.get("reply_to"),
                waiting_state=waiting_state,
                thread_message_count=int(row.get("thread_message_count") or 0),
                participant_addresses=list(row.get("participant_addresses") or []),
                latest_direction=row.get("latest_direction"),
                latest_message_id=row.get("latest_message_id"),
                latest_message_date=row.get("latest_message_date"),
                derived_commitments=list(row.get("derived_commitments") or []),
                reply_send_action_id=row.get("reply_send_action_id"),
                source_type="inbox_thread",
            )
            if waiting_state in {"drafted_reply", "queued_send", "sent_reply"}:
                _accumulate_person_focus(
                    person_id=row.get("target_person_id"),
                    display_name=row.get("target_display_name") or row.get("reply_to"),
                    score_delta=10
                    if waiting_state == "drafted_reply"
                    else 8
                    if waiting_state == "queued_send"
                    else 4,
                    reason=(
                        "reply draft exists but has not been sent"
                        if waiting_state == "drafted_reply"
                        else "reply send is queued"
                        if waiting_state == "queued_send"
                        else "reply was already sent"
                    ),
                    action_id=str(row.get("reply_send_action_id") or "") or None,
                )
                continue
            # Time-decay: older unanswered threads score higher (up to +15 over 5 days)
            _latest_date_str = str(row.get("latest_message_date") or "")
            _conversation_age_days = 0
            if _latest_date_str:
                try:
                    _msg_ts = datetime.fromisoformat(_latest_date_str.replace("Z", "+00:00"))
                    _conversation_age_days = max(0, (datetime.now(timezone.utc) - _msg_ts).days)
                except Exception:
                    pass
            _age_boost = min(_conversation_age_days * 3, 15)
            _thread_score = 66 + _age_boost
            _thread_why = (
                f"unread inbox thread waiting {_conversation_age_days} day(s) for a reply"
                if _conversation_age_days >= 3
                else "unread inbox thread is waiting for a reply"
            )
            items.append(
                {
                    "entity_type": "inbox_thread",
                    "entity_id": row.get("thread_id") or row.get("id"),
                    "title": row.get("subject") or row.get("thread_id") or row.get("id"),
                    "score": _thread_score,
                    "why": _thread_why,
                    "message_id": row.get("id"),
                    "thread_id": row.get("thread_id"),
                    "target_person_id": row.get("target_person_id"),
                    "conversation_age_days": _conversation_age_days,
                }
            )
            _accumulate_person_focus(
                person_id=row.get("target_person_id"),
                display_name=row.get("target_display_name") or row.get("reply_to"),
                score_delta=14 + _age_boost,
                reason=_thread_why,
            )
        for row in ctx.get("active_drafts", [])[:10]:
            draft_kind = str(row.get("source_type") or "")
            _accumulate_conversation(
                thread_id=row.get("thread_id"),
                message_id=row.get("message_id"),
                draft_id=row.get("draft_id"),
                title=row.get("subject"),
                participant_person_id=row.get("target_person_id"),
                participant_display_name=row.get("target_display_name") or row.get("to"),
                waiting_state="drafted_reply"
                if draft_kind == "inbox_reply_draft"
                else "draft_active",
                reply_send_action_id=row.get("send_action_id"),
                source_type=draft_kind or "draft",
            )
            score = 64 if draft_kind == "inbox_reply_draft" else 52
            why = (
                "reply draft exists but has not been sent"
                if draft_kind == "inbox_reply_draft"
                else "draft is active and may need review or send"
            )
            items.append(
                {
                    "entity_type": "draft_followup",
                    "entity_id": row.get("draft_id"),
                    "title": row.get("subject") or row.get("draft_id"),
                    "score": score,
                    "why": why,
                    "draft_id": row.get("draft_id"),
                    "target_person_id": row.get("target_person_id"),
                    "thread_id": row.get("thread_id"),
                    "source_type": draft_kind,
                }
            )
            _accumulate_person_focus(
                person_id=row.get("target_person_id"),
                display_name=row.get("target_display_name") or row.get("to"),
                score_delta=16 if draft_kind == "inbox_reply_draft" else 10,
                reason=why,
                action_id=str(row.get("send_action_id") or "") or None,
            )

        working_set_payload: dict[str, Any] | None = None
        if run_context is not None and getattr(run_context, "working_set", None) is not None:
            working_set_payload = run_context.working_set.to_dict()
            for entry in working_set_payload.get("files", [])[:5]:
                reasons = set(entry.get("reasons") or [])
                score = 50 if {"edit", "create"} & reasons else 34
                items.append(
                    {
                        "entity_type": "working_set_file",
                        "entity_id": entry.get("key"),
                        "title": entry.get("key"),
                        "score": score,
                        "why": f"active file in this run [{', '.join(entry.get('reasons') or [])}]",
                    }
                )
            for entry in working_set_payload.get("symbols", [])[:5]:
                items.append(
                    {
                        "entity_type": "working_set_symbol",
                        "entity_id": entry.get("key"),
                        "title": entry.get("key"),
                        "score": 30,
                        "why": "active symbol in this run",
                    }
                )

        pending_reminder_commitment_ids = {
            str(
                row.get("commitment_id")
                or (row.get("metadata") or {}).get("commitment_id")
                or row.get("source_ref")
                or ""
            )
            for row in ctx.get("pending_commitment_reminders", [])
            if str(
                row.get("commitment_id")
                or (row.get("metadata") or {}).get("commitment_id")
                or row.get("source_ref")
                or ""
            )
        }
        conversation_followthrough_count = 0
        meeting_followthrough_count = 0
        for row in ctx.get("commitments", []):
            commitment_id = str(row.get("commitment_id") or "")
            if not commitment_id or commitment_id in pending_reminder_commitment_ids:
                continue
            origin_type = str(row.get("origin_type") or "")
            metadata = row.get("metadata") or {}
            if str(metadata.get("reminder_state") or "") in {"pending", "sent", "denied"}:
                continue
            due_date = _parse_date(str(row.get("due_date") or ""))
            if due_date is None:
                continue
            days_until = (due_date - today).days
            if days_until > 2:
                continue
            if origin_type == "conversation":
                conversation_followthrough_count += 1
                items.append(
                    {
                        "entity_type": "conversation_followthrough",
                        "entity_id": commitment_id,
                        "title": row.get("title") or commitment_id,
                        "score": _conversation_followthrough_score(days_until),
                        "why": (
                            f"promised in email and due in {days_until} day(s)"
                            if days_until > 0
                            else "promised in email and due today"
                            if days_until == 0
                            else f"promised in email and overdue by {abs(days_until)} day(s)"
                        ),
                        "commitment_id": commitment_id,
                        "project_id": row.get("project_id"),
                        "owner": row.get("owner"),
                        "owner_person_id": row.get("owner_person_id"),
                        "due_date": row.get("due_date"),
                        "origin_type": origin_type,
                    }
                )
                _accumulate_person_focus(
                    person_id=row.get("owner_person_id"),
                    display_name=row.get("owner"),
                    score_delta=24 if days_until >= 0 else 30 + min(abs(days_until), 10),
                    reason=(
                        f"email promise '{row.get('title') or commitment_id}' needs reminder follow-through"  # noqa: E501
                    ),
                    commitment_id=commitment_id,
                    project_id=str(row.get("project_id") or "") or None,
                )
            elif origin_type == "meeting":
                extraction_confidence = metadata.get("extraction_confidence")
                try:
                    extraction_confidence = (
                        float(extraction_confidence) if extraction_confidence is not None else None
                    )
                except (TypeError, ValueError):
                    extraction_confidence = None
                meeting_followthrough_count += 1
                items.append(
                    {
                        "entity_type": "meeting_followthrough",
                        "entity_id": commitment_id,
                        "title": row.get("title") or commitment_id,
                        "score": _meeting_followthrough_score(days_until, extraction_confidence),
                        "why": (
                            f"meeting commitment due in {days_until} day(s)"
                            if days_until > 0
                            else "meeting commitment due today"
                            if days_until == 0
                            else f"meeting commitment overdue by {abs(days_until)} day(s)"
                        ),
                        "commitment_id": commitment_id,
                        "project_id": row.get("project_id"),
                        "owner": row.get("owner"),
                        "owner_person_id": row.get("owner_person_id"),
                        "due_date": row.get("due_date"),
                        "origin_type": origin_type,
                        "meeting_engine": metadata.get("meeting_engine"),
                        "extraction_mode": metadata.get("extraction_mode"),
                        "extraction_confidence": extraction_confidence,
                    }
                )
                _accumulate_person_focus(
                    person_id=row.get("owner_person_id"),
                    display_name=row.get("owner"),
                    score_delta=22 if days_until >= 0 else 28 + min(abs(days_until), 10),
                    reason=(
                        f"meeting commitment '{row.get('title') or commitment_id}' needs follow-through"  # noqa: E501
                    ),
                    commitment_id=commitment_id,
                    project_id=str(row.get("project_id") or "") or None,
                )

        people_focus_rows = sorted(
            (
                {
                    **row,
                    "open_commitment_count": len(row["linked_commitment_ids"]),
                    "pending_action_count": len(row["linked_action_ids"]),
                    "reason_summary": "; ".join(row["reasons"][:2]),
                }
                for row in people_focus.values()
            ),
            key=lambda row: int(row.get("score") or 0),
            reverse=True,
        )
        for row in people_focus_rows[:3]:  # top 3 "waiting on" items
            linked_commitment_id = (
                str(row["linked_commitment_ids"][0]) if row["linked_commitment_ids"] else None
            )
            items.append(
                {
                    "entity_type": "waiting_on",
                    "entity_id": row.get("person_id") or row.get("display_name"),
                    "title": row.get("display_name"),
                    "score": row.get("score"),
                    "why": row.get("reason_summary") or "waiting on this person",
                    "person_id": row.get("person_id"),
                    "linked_commitment_id": linked_commitment_id,
                    "project_id": row["project_ids"][0] if row["project_ids"] else None,
                }
            )

        # Network nudge: people with open commitments but no active conversation thread.
        # Surfaces latent follow-up needs that might otherwise be invisible.
        active_conversation_participant_ids = {
            str(row.get("participant_person_id") or "").strip()
            for row in conversations.values()
            if str(row.get("participant_person_id") or "").strip()
        }
        for row in people_focus_rows:
            person_id = str(row.get("person_id") or "").strip()
            if not person_id:
                continue
            if person_id in active_conversation_participant_ids:
                continue
            if int(row.get("open_commitment_count") or 0) < 1:
                continue
            items.append(
                {
                    "entity_type": "network_nudge",
                    "entity_id": f"nudge:{person_id}",
                    "title": row.get("display_name"),
                    "score": 36,
                    "why": (
                        f"has {row.get('open_commitment_count')} open commitment(s) "
                        "but no active conversation thread"
                    ),
                    "person_id": person_id,
                    "open_commitment_count": row.get("open_commitment_count"),
                    "project_id": row["project_ids"][0] if row.get("project_ids") else None,
                }
            )

        items.sort(key=lambda row: int(row.get("score") or 0), reverse=True)
        items, ranking_mode = self._rerank_items_with_llm(
            items=items,
            operator_context=ctx,
            limit=limit,
        )

        project_focus = self._project_focus_rows(ctx.get("project_summaries", []), limit=5)
        active_conversations = sorted(
            conversations.values(),
            key=lambda row: (
                len(row.get("derived_commitments") or []),
                _conversation_waiting_rank(str(row.get("waiting_state") or "")),
                len(row.get("draft_ids") or []),
                len(row.get("reply_send_action_ids") or []),
            ),
            reverse=True,
        )
        for row in active_conversations[:5]:
            for commitment in list(row.get("derived_commitments") or [])[:3]:
                if commitment.get("promoted_commitment_id"):
                    continue
                items.append(
                    {
                        "entity_type": "conversation_commitment",
                        "entity_id": (
                            f"{row.get('conversation_id')}:{commitment.get('source_message_id')}:"
                            f"{str(commitment.get('title') or '').lower()[:24]}"
                        ),
                        "title": commitment.get("title"),
                        "score": _conversation_commitment_score(commitment),
                        "why": (
                            "promised in email thread"
                            + (
                                f" ({commitment.get('due_hint')})"
                                if commitment.get("due_hint")
                                else ""
                            )
                        ),
                        "conversation_id": row.get("conversation_id"),
                        "thread_id": row.get("thread_id"),
                        "participant_person_id": row.get("participant_person_id"),
                    }
                )
        items.sort(key=lambda row: int(row.get("score") or 0), reverse=True)
        graph_counts = self.graph_store.counts()
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "summary": {
                "active_project_count": len(ctx.get("project_summaries", [])),
                "open_commitment_count": len(ctx.get("commitments", [])),
                "open_task_count": len(ctx.get("scheduled_tasks", [])),
                "stale_commitment_count": len(ctx.get("stale_commitments", [])),
                "pending_approval_count": len(ctx.get("pending_governed_actions", [])),
                "open_loop_count": len(ctx.get("open_loops", [])),
                "waiting_on_count": len(people_focus_rows),
                "active_draft_count": len(ctx.get("active_drafts", [])),
                "inbox_thread_count": len(ctx.get("inbox_threads", [])),
                "conversation_count": len(active_conversations),
                "conversation_followthrough_count": conversation_followthrough_count,
                "meeting_followthrough_count": meeting_followthrough_count,
                "conversation_commitment_count": sum(
                    len(
                        [
                            item
                            for item in row.get("derived_commitments") or []
                            if not item.get("promoted_commitment_id")
                        ]
                    )
                    for row in active_conversations
                ),
                "ranking_mode": ranking_mode,
                "working_set_file_count": int(working_set_payload.get("file_count") or 0)
                if working_set_payload
                else 0,
                "working_set_symbol_count": int(working_set_payload.get("symbol_count") or 0)
                if working_set_payload
                else 0,
            },
            "top_items": items[:limit],
            "project_focus": project_focus,
            "pending_approvals": ctx.get("pending_governed_actions", [])[:10],
            "stale_commitments": ctx.get("stale_commitments", [])[:10],
            "people_focus": people_focus_rows[:10],
            "active_conversations": active_conversations[:10],
            "active_drafts": ctx.get("active_drafts", [])[:10],
            "inbox_threads": ctx.get("inbox_threads", [])[:10],
            "open_loops": ctx.get("open_loops", [])[:10],
            "upcoming_events": ctx.get("upcoming_events", [])[:5],
            "working_set": working_set_payload,
            "graph_counts": graph_counts,
        }

    def sync_graph(
        self,
        *,
        operator_context: dict[str, Any] | None = None,
        run_context: Any | None = None,
    ) -> dict[str, Any]:
        ctx = self._base_context(operator_context=operator_context)
        snapshot_payload = self.snapshot(operator_context=ctx, run_context=run_context, limit=10)
        node_count = 0
        edge_count = 0
        person_nodes: dict[str, str] = {}

        def _upsert_person_node(person_id: str | None, display_name: str | None) -> str | None:
            nonlocal node_count
            key = _person_key(person_id, display_name)
            if key is None:
                return None
            existing = person_nodes.get(key)
            if existing:
                return existing
            node = GraphNode(
                node_id=_stable_node_id("Person", key),
                node_type="Person",
                name=_person_display_name(person_id, display_name),
                metadata={
                    "person_id": str(person_id or "").strip() or None,
                    "display_name": _person_display_name(person_id, display_name),
                },
            )
            self.graph_store.upsert_node(node)
            person_nodes[key] = node.node_id
            node_count += 1
            return node.node_id

        project_nodes: dict[str, str] = {}
        for row in ctx.get("project_summaries", []):
            project_id = str(row.get("project_id") or "")
            if not project_id:
                continue
            node = GraphNode(
                node_id=_stable_node_id("Project", project_id),
                node_type="Project",
                name=str(row.get("name") or project_id),
                metadata={
                    "project_id": project_id,
                    "priority": row.get("priority"),
                    "status": row.get("status"),
                    "deadline": row.get("deadline"),
                    "open_commitment_count": row.get("open_commitment_count", 0),
                    "open_task_count": row.get("open_task_count", 0),
                    "decision_count": row.get("decision_count", 0),
                },
            )
            self.graph_store.upsert_node(node)
            project_nodes[project_id] = node.node_id
            node_count += 1

        commitment_nodes: dict[str, str] = {}
        for row in ctx.get("commitments", []):
            commitment_id = str(row.get("commitment_id") or "")
            if not commitment_id:
                continue
            metadata = row.get("metadata") or {}
            node = GraphNode(
                node_id=_stable_node_id("Commitment", commitment_id),
                node_type="Commitment",
                name=str(row.get("title") or commitment_id),
                source_path=str(row.get("origin_ref") or ""),
                metadata={
                    "commitment_id": commitment_id,
                    "status": row.get("status"),
                    "priority": row.get("priority"),
                    "due_date": row.get("due_date"),
                    "owner": row.get("owner"),
                    "owner_person_id": row.get("owner_person_id"),
                    "project_id": row.get("project_id"),
                    "origin_type": row.get("origin_type"),
                    "origin_ref": row.get("origin_ref"),
                    "meeting_title": metadata.get("meeting_title"),
                    "meeting_date": metadata.get("meeting_date"),
                    "meeting_engine": metadata.get("meeting_engine"),
                    "extraction_mode": metadata.get("extraction_mode"),
                    "extraction_confidence": metadata.get("extraction_confidence"),
                    "evidence_text": metadata.get("evidence_text"),
                    "commitment_keywords": metadata.get("commitment_keywords"),
                },
            )
            self.graph_store.upsert_node(node)
            commitment_nodes[commitment_id] = node.node_id
            node_count += 1
            project_id = str(row.get("project_id") or "")
            if project_id and project_id in project_nodes:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            project_nodes[project_id], node.node_id, "has_commitment", commitment_id
                        ),
                        from_node_id=project_nodes[project_id],
                        to_node_id=node.node_id,
                        edge_type="has_commitment",
                        evidence_path=str(row.get("origin_ref") or ""),
                    )
                )
                edge_count += 1
            owner_node_id = _upsert_person_node(row.get("owner_person_id"), row.get("owner"))
            if owner_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            node.node_id, owner_node_id, "awaits_person", commitment_id
                        ),
                        from_node_id=node.node_id,
                        to_node_id=owner_node_id,
                        edge_type="awaits_person",
                        evidence_path=str(row.get("origin_ref") or ""),
                    )
                )
                edge_count += 1

        task_nodes: dict[str, str] = {}
        for row in ctx.get("scheduled_tasks", []):
            task_id = str(row.get("task_id") or "")
            if not task_id:
                continue
            node = GraphNode(
                node_id=_stable_node_id("Task", task_id),
                node_type="Task",
                name=str(row.get("title") or task_id),
                metadata={
                    "task_id": task_id,
                    "status": row.get("status"),
                    "priority": row.get("priority"),
                    "due_date": row.get("due_date"),
                    "owner": row.get("owner"),
                    "owner_person_id": row.get("owner_person_id"),
                    "project_id": row.get("project_id"),
                },
            )
            self.graph_store.upsert_node(node)
            task_nodes[task_id] = node.node_id
            node_count += 1
            project_id = str(row.get("project_id") or "")
            if project_id and project_id in project_nodes:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            project_nodes[project_id], node.node_id, "has_task", task_id
                        ),
                        from_node_id=project_nodes[project_id],
                        to_node_id=node.node_id,
                        edge_type="has_task",
                    )
                )
                edge_count += 1
            owner_node_id = _upsert_person_node(row.get("owner_person_id"), row.get("owner"))
            if owner_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            node.node_id, owner_node_id, "assigned_to", task_id
                        ),
                        from_node_id=node.node_id,
                        to_node_id=owner_node_id,
                        edge_type="assigned_to",
                    )
                )
                edge_count += 1

        for row in ctx.get("pending_governed_actions", []) + ctx.get("recent_denied_actions", []):
            action_id = str(row.get("action_id") or "")
            if not action_id:
                continue
            metadata = row.get("metadata") or {}
            node = GraphNode(
                node_id=_stable_node_id("Action", action_id),
                node_type="Action",
                name=str(row.get("title") or action_id),
                metadata={
                    "action_id": action_id,
                    "action_type": row.get("action_type"),
                    "status": row.get("status"),
                    "approval_status": row.get("approval_status"),
                    "target": row.get("target"),
                    "target_person_id": metadata.get("owner_person_id"),
                },
            )
            self.graph_store.upsert_node(node)
            node_count += 1
            commitment_id = str(row.get("commitment_id") or metadata.get("commitment_id") or "")
            if commitment_id and commitment_id in commitment_nodes:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            commitment_nodes[commitment_id],
                            node.node_id,
                            "requires_action",
                            action_id,
                        ),
                        from_node_id=commitment_nodes[commitment_id],
                        to_node_id=node.node_id,
                        edge_type="requires_action",
                    )
                )
                edge_count += 1
            target_node_id = _upsert_person_node(metadata.get("owner_person_id"), row.get("target"))
            if target_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            node.node_id, target_node_id, "targets_person", action_id
                        ),
                        from_node_id=node.node_id,
                        to_node_id=target_node_id,
                        edge_type="targets_person",
                    )
                )
                edge_count += 1

        draft_nodes: dict[str, str] = {}
        for row in ctx.get("active_drafts", []):
            draft_id = str(row.get("draft_id") or "")
            if not draft_id:
                continue
            node = GraphNode(
                node_id=_stable_node_id("Draft", draft_id),
                node_type="Draft",
                name=str(row.get("subject") or draft_id),
                source_path=str(row.get("path") or ""),
                metadata={
                    "draft_id": draft_id,
                    "to": row.get("to"),
                    "context": row.get("context"),
                    "source_type": row.get("source_type"),
                    "source_ref": row.get("source_ref"),
                    "thread_id": row.get("thread_id"),
                    "message_id": row.get("message_id"),
                    "target_person_id": row.get("target_person_id"),
                    "send_action_id": row.get("send_action_id"),
                    "send_status": row.get("send_status"),
                    "send_approval_status": row.get("send_approval_status"),
                },
            )
            self.graph_store.upsert_node(node)
            draft_nodes[draft_id] = node.node_id
            node_count += 1
            target_node_id = _upsert_person_node(
                row.get("target_person_id"), row.get("target_display_name") or row.get("to")
            )
            if target_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            node.node_id, target_node_id, "draft_for_person", draft_id
                        ),
                        from_node_id=node.node_id,
                        to_node_id=target_node_id,
                        edge_type="draft_for_person",
                        evidence_path=str(row.get("path") or ""),
                    )
                )
                edge_count += 1
            action_id = str(row.get("send_action_id") or "")
            if action_id:
                action_node_id = _stable_node_id("Action", action_id)
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            action_node_id, node.node_id, "sends_draft", action_id
                        ),
                        from_node_id=action_node_id,
                        to_node_id=node.node_id,
                        edge_type="sends_draft",
                        evidence_path=str(row.get("path") or ""),
                    )
                )
                edge_count += 1

        conversation_nodes: dict[str, str] = {}
        for row in snapshot_payload.get("active_conversations", []):
            conversation_id = str(row.get("conversation_id") or "")
            if not conversation_id:
                continue
            node = GraphNode(
                node_id=_stable_node_id("Conversation", conversation_id),
                node_type="Conversation",
                name=str(row.get("title") or conversation_id),
                metadata={
                    "conversation_id": conversation_id,
                    "stable_key": row.get("stable_key"),
                    "thread_id": row.get("thread_id"),
                    "message_id": row.get("message_id"),
                    "waiting_state": row.get("waiting_state"),
                    "participant_person_id": row.get("participant_person_id"),
                    "participant_display_name": row.get("participant_display_name"),
                    "draft_ids": list(row.get("draft_ids") or []),
                    "reply_send_action_ids": list(row.get("reply_send_action_ids") or []),
                    "thread_message_count": row.get("thread_message_count"),
                    "participant_addresses": list(row.get("participant_addresses") or []),
                    "latest_direction": row.get("latest_direction"),
                    "latest_message_id": row.get("latest_message_id"),
                    "latest_message_date": row.get("latest_message_date"),
                    "derived_commitments": list(row.get("derived_commitments") or []),
                    "source_types": list(row.get("source_types") or []),
                },
            )
            self.graph_store.upsert_node(node)
            conversation_nodes[conversation_id] = node.node_id
            node_count += 1
            person_node_id = _upsert_person_node(
                row.get("participant_person_id"),
                row.get("participant_display_name"),
            )
            if person_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            node.node_id,
                            person_node_id,
                            "with_person",
                            conversation_id,
                        ),
                        from_node_id=node.node_id,
                        to_node_id=person_node_id,
                        edge_type="with_person",
                    )
                )
                edge_count += 1

        for row in ctx.get("inbox_threads", []):
            thread_id = str(row.get("thread_id") or row.get("id") or "")
            if not thread_id:
                continue
            node = GraphNode(
                node_id=_stable_node_id("InboxThread", thread_id),
                node_type="InboxThread",
                name=str(row.get("subject") or thread_id),
                metadata={
                    "thread_id": thread_id,
                    "message_id": row.get("id"),
                    "from": row.get("from"),
                    "reply_to": row.get("reply_to"),
                    "waiting_state": row.get("waiting_state"),
                    "reply_draft_id": row.get("reply_draft_id"),
                    "target_person_id": row.get("target_person_id"),
                },
            )
            self.graph_store.upsert_node(node)
            node_count += 1
            person_node_id = _upsert_person_node(
                row.get("target_person_id"), row.get("target_display_name") or row.get("reply_to")
            )
            if person_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            node.node_id, person_node_id, "with_person", thread_id
                        ),
                        from_node_id=node.node_id,
                        to_node_id=person_node_id,
                        edge_type="with_person",
                    )
                )
                edge_count += 1
            conversation_id = (
                f"email_{_conversation_stable_key(thread_id=thread_id, message_id=row.get('id'), draft_id=row.get('reply_draft_id')).replace(':', '_')}"  # noqa: E501
                if _conversation_stable_key(
                    thread_id=thread_id,
                    message_id=row.get("id"),
                    draft_id=row.get("reply_draft_id"),
                )
                else ""
            )
            conversation_node_id = conversation_nodes.get(conversation_id)
            if conversation_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            node.node_id,
                            conversation_node_id,
                            "part_of_conversation",
                            thread_id,
                        ),
                        from_node_id=node.node_id,
                        to_node_id=conversation_node_id,
                        edge_type="part_of_conversation",
                    )
                )
                edge_count += 1
            draft_id = str(row.get("reply_draft_id") or "")
            draft_node_id = draft_nodes.get(draft_id)
            if draft_id and draft_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(node.node_id, draft_node_id, "has_draft", draft_id),
                        from_node_id=node.node_id,
                        to_node_id=draft_node_id,
                        edge_type="has_draft",
                    )
                )
                edge_count += 1

        for row in ctx.get("active_drafts", []):
            conversation_key = _conversation_stable_key(
                thread_id=row.get("thread_id"),
                message_id=row.get("message_id"),
                draft_id=row.get("draft_id"),
            )
            if conversation_key is None:
                continue
            conversation_id = f"email_{conversation_key.replace(':', '_')}"
            conversation_node_id = conversation_nodes.get(conversation_id)
            draft_node_id = draft_nodes.get(str(row.get("draft_id") or ""))
            if conversation_node_id and draft_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            draft_node_id,
                            conversation_node_id,
                            "part_of_conversation",
                            str(row.get("draft_id") or ""),
                        ),
                        from_node_id=draft_node_id,
                        to_node_id=conversation_node_id,
                        edge_type="part_of_conversation",
                        evidence_path=str(row.get("path") or ""),
                    )
                )
                edge_count += 1

        for row in ctx.get("pending_governed_actions", []) + ctx.get("recent_denied_actions", []):
            action_id = str(row.get("action_id") or "")
            metadata = row.get("metadata") or {}
            conversation_key = _conversation_stable_key(
                thread_id=metadata.get("thread_id"),
                message_id=metadata.get("message_id"),
                draft_id=metadata.get("draft_id") or row.get("source_ref"),
            )
            if not action_id or conversation_key is None:
                continue
            conversation_id = f"email_{conversation_key.replace(':', '_')}"
            conversation_node_id = conversation_nodes.get(conversation_id)
            if conversation_node_id:
                action_node_id = _stable_node_id("Action", action_id)
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            action_node_id,
                            conversation_node_id,
                            "about_conversation",
                            action_id,
                        ),
                        from_node_id=action_node_id,
                        to_node_id=conversation_node_id,
                        edge_type="about_conversation",
                    )
                )
                edge_count += 1

        for row in snapshot_payload.get("active_conversations", []):
            conversation_id = str(row.get("conversation_id") or "")
            conversation_node_id = conversation_nodes.get(conversation_id)
            if not conversation_id or not conversation_node_id:
                continue
            for commitment in list(row.get("derived_commitments") or []):
                title = str(commitment.get("title") or "").strip()
                if not title:
                    continue
                source_message_id = str(commitment.get("source_message_id") or "")
                stable_id = f"{conversation_id}:{source_message_id}:{title.lower()}:{str(commitment.get('due_hint') or '').lower()}"  # noqa: E501
                node = GraphNode(
                    node_id=_stable_node_id("ConversationCommitment", stable_id),
                    node_type="ConversationCommitment",
                    name=title,
                    metadata={
                        "conversation_id": conversation_id,
                        "thread_id": row.get("thread_id"),
                        "source_message_id": source_message_id,
                        "source_date": commitment.get("source_date"),
                        "due_hint": commitment.get("due_hint"),
                        "promoted_commitment_id": commitment.get("promoted_commitment_id"),
                        "participant_person_id": row.get("participant_person_id"),
                    },
                )
                self.graph_store.upsert_node(node)
                node_count += 1
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            conversation_node_id,
                            node.node_id,
                            "has_commitment",
                            stable_id,
                        ),
                        from_node_id=conversation_node_id,
                        to_node_id=node.node_id,
                        edge_type="has_commitment",
                    )
                )
                edge_count += 1
                promoted_commitment_id = str(commitment.get("promoted_commitment_id") or "")
                promoted_node_id = commitment_nodes.get(promoted_commitment_id)
                if promoted_node_id:
                    self.graph_store.upsert_edge(
                        GraphEdge(
                            edge_id=_stable_edge_id(
                                node.node_id,
                                promoted_node_id,
                                "promoted_to",
                                stable_id,
                            ),
                            from_node_id=node.node_id,
                            to_node_id=promoted_node_id,
                            edge_type="promoted_to",
                        )
                    )
                    edge_count += 1
                person_node_id = _upsert_person_node(
                    row.get("participant_person_id"),
                    row.get("participant_display_name"),
                )
                if person_node_id:
                    self.graph_store.upsert_edge(
                        GraphEdge(
                            edge_id=_stable_edge_id(
                                node.node_id,
                                person_node_id,
                                "for_person",
                                stable_id,
                            ),
                            from_node_id=node.node_id,
                            to_node_id=person_node_id,
                            edge_type="for_person",
                        )
                    )
                    edge_count += 1

        for row in ctx.get("open_loops", []):
            loop_key = f"{row.get('path')}:{row.get('line')}:{row.get('text')}"
            node = GraphNode(
                node_id=_stable_node_id("OpenLoop", loop_key),
                node_type="OpenLoop",
                name=str(row.get("text") or loop_key),
                source_path=str(row.get("path") or ""),
                metadata={
                    "path": row.get("path"),
                    "line": row.get("line"),
                    "kind": row.get("kind"),
                    "mtime_days": row.get("mtime_days"),
                    "priority_score": row.get("priority_score"),
                },
            )
            self.graph_store.upsert_node(node)
            node_count += 1
            path = str(row.get("path") or "")
            if path:
                file_node = GraphNode(
                    node_id=_stable_node_id("VaultFile", path),
                    node_type="VaultFile",
                    name=path,
                    source_path=path,
                    metadata={"path": path},
                )
                self.graph_store.upsert_node(file_node)
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            file_node.node_id, node.node_id, "contains_open_loop", loop_key
                        ),
                        from_node_id=file_node.node_id,
                        to_node_id=node.node_id,
                        edge_type="contains_open_loop",
                        evidence_path=path,
                        evidence_line=int(row.get("line") or 0) or None,
                    )
                )
                edge_count += 1

        # Decision nodes — link each watchlist decision to actor (person) and subject projects.
        decision_nodes: dict[str, str] = {}
        for row in ctx.get("decision_watchlist", []):
            decision_id = str(row.get("record_id") or row.get("decision_id") or "")
            if not decision_id:
                continue
            node = GraphNode(
                node_id=_stable_node_id("Decision", decision_id),
                node_type="Decision",
                name=str(row.get("decision_key") or decision_id),
                metadata={
                    "decision_id": decision_id,
                    "decision_key": row.get("decision_key"),
                    "status": row.get("status"),
                    "assessment": row.get("assessment"),
                    "confidence": row.get("confidence"),
                    "timestamp": row.get("timestamp"),
                    "actor_type": row.get("actor_type"),
                    "actor_id": row.get("actor_id"),
                    "tags": list(row.get("tags") or []),
                },
            )
            self.graph_store.upsert_node(node)
            decision_nodes[decision_id] = node.node_id
            node_count += 1
            # Decision → actor person (when actor_type = "user")
            if str(row.get("actor_type") or "") == "user":
                actor_id = str(row.get("actor_id") or "").strip()
                if actor_id:
                    actor_node_id = _upsert_person_node(None, actor_id)
                    if actor_node_id:
                        self.graph_store.upsert_edge(
                            GraphEdge(
                                edge_id=_stable_edge_id(
                                    node.node_id, actor_node_id, "decided_by", decision_id
                                ),
                                from_node_id=node.node_id,
                                to_node_id=actor_node_id,
                                edge_type="decided_by",
                            )
                        )
                        edge_count += 1
            # Decision → subject projects (subject_ids may reference project IDs)
            for subject_id in list(row.get("subject_ids") or []):
                project_node_id = project_nodes.get(str(subject_id))
                if project_node_id:
                    self.graph_store.upsert_edge(
                        GraphEdge(
                            edge_id=_stable_edge_id(
                                node.node_id, project_node_id, "for_project", decision_id
                            ),
                            from_node_id=node.node_id,
                            to_node_id=project_node_id,
                            edge_type="for_project",
                        )
                    )
                    edge_count += 1

        # Commitment → Decision cross-link (second pass — decision_nodes now populated).
        for row in ctx.get("commitments", []):
            commitment_id = str(row.get("commitment_id") or "")
            if not commitment_id:
                continue
            metadata = row.get("metadata") or {}
            decision_id = str(metadata.get("decision_id") or "").strip()
            if not decision_id:
                continue
            commitment_node_id = commitment_nodes.get(commitment_id)
            decision_node_id = decision_nodes.get(decision_id)
            if commitment_node_id and decision_node_id:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            commitment_node_id,
                            decision_node_id,
                            "derived_from_decision",
                            commitment_id,
                        ),
                        from_node_id=commitment_node_id,
                        to_node_id=decision_node_id,
                        edge_type="derived_from_decision",
                    )
                )
                edge_count += 1

        # Project dependency edges (from project_dependencies table).
        for dep in self.project_store.list_dependencies():
            from_node = project_nodes.get(str(dep.get("from_id") or ""))
            to_node = project_nodes.get(str(dep.get("to_id") or ""))
            if from_node and to_node:
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            from_node, to_node, "project_depends_on", str(dep.get("from_id") or "")
                        ),
                        from_node_id=from_node,
                        to_node_id=to_node,
                        edge_type="project_depends_on",
                    )
                )
                edge_count += 1

        for row in ctx.get("upcoming_events", []):
            event_id = str(row.get("id") or f"{row.get('summary')}:{row.get('start')}")
            node = GraphNode(
                node_id=_stable_node_id("Event", event_id),
                node_type="Event",
                name=str(row.get("summary") or event_id),
                metadata={
                    "event_id": event_id,
                    "start": row.get("start"),
                    "location": row.get("location"),
                    "calendar_id": row.get("calendar_id"),
                    "attendees": list(row.get("attendees") or []),
                },
            )
            self.graph_store.upsert_node(node)
            node_count += 1

        if run_context is not None and getattr(run_context, "working_set", None) is not None:
            focus_id = str(run_context.session_id or run_context.trace_id or run_context.run_id)
            focus_node = GraphNode(
                node_id=_stable_node_id("WorkFocus", focus_id),
                node_type="WorkFocus",
                name=str(run_context.intent or run_context.agent_name or "current focus"),
                metadata={
                    "focus_id": focus_id,
                    "run_id": run_context.run_id,
                    "trace_id": run_context.trace_id,
                    "session_id": run_context.session_id,
                },
            )
            self.graph_store.upsert_node(focus_node)
            node_count += 1

            working_set = run_context.working_set.to_dict()
            for entry in working_set.get("files", []):
                key = str(entry.get("key") or "")
                if not key:
                    continue
                node = GraphNode(
                    node_id=_stable_node_id("CodeFile", key),
                    node_type="CodeFile",
                    name=key,
                    source_path=key,
                    metadata={"path": key, "reasons": entry.get("reasons", [])},
                )
                self.graph_store.upsert_node(node)
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            focus_node.node_id, node.node_id, "touches_file", key
                        ),
                        from_node_id=focus_node.node_id,
                        to_node_id=node.node_id,
                        edge_type="touches_file",
                        evidence_path=key,
                    )
                )
                edge_count += 1
            for entry in working_set.get("symbols", []):
                key = str(entry.get("key") or "")
                if not key:
                    continue
                node = GraphNode(
                    node_id=_stable_node_id("CodeSymbol", key),
                    node_type="CodeSymbol",
                    name=key,
                    metadata={"qualified_name": key, "reasons": entry.get("reasons", [])},
                )
                self.graph_store.upsert_node(node)
                self.graph_store.upsert_edge(
                    GraphEdge(
                        edge_id=_stable_edge_id(
                            focus_node.node_id, node.node_id, "touches_symbol", key
                        ),
                        from_node_id=focus_node.node_id,
                        to_node_id=node.node_id,
                        edge_type="touches_symbol",
                    )
                )
                edge_count += 1

        counts = self.graph_store.counts()
        return {
            "nodes_upserted": node_count,
            "edges_upserted": edge_count,
            "graph_nodes": counts["nodes"],
            "graph_edges": counts["edges"],
        }

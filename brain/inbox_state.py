"""Shared inbox thread state for operator surfaces."""

from __future__ import annotations

import json
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

from brain.actions import GovernedActionStore
from brain.chat.antahkarana import build_chat_antahkarana_context
from brain.drafts import DraftManager, DraftStatus
from brain.eval.prompt_runtime import generate_with_prompt
from brain.projects.followthrough import (
    conversation_commitments_ready_for_reminder,
    queue_commitment_reminder,
)
from brain.projects.store import ProjectStore
from brain.prompts import PromptStore
from brain.providers import make_provider
from brain.work_graph.hooks import best_effort_sync_work_graph_context

_PROMPT_STORE = PromptStore(allow_overrides=False)


def _extract_email(value: str) -> str:
    match = re.search(r"<([^>]+)>", value or "")
    if match:
        return match.group(1).strip()
    return str(value or "").strip()


def _load_thread_messages(*, connector: Any, detail: Any) -> list[Any]:
    try:
        rows = connector.get_thread(detail.thread_id)
        if rows:
            return rows
    except Exception:
        pass
    return [detail]


def _parse_message_date(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            return parsedate_to_datetime(text)
        except Exception:
            return None


def _is_outbound_message(message: Any) -> bool:
    labels = {str(label).upper() for label in getattr(message, "labels", []) or []}
    return "SENT" in labels


_PROMISE_SENTENCE_RE = re.compile(
    r"\b(?:i\s+will|i'?ll|i\s+can|i\s+am\s+going\s+to|we\s+will|we'?ll)\b",
    re.IGNORECASE,
)
_PROMISE_ACTION_HINT_RE = re.compile(
    r"\b(?:send|share|confirm|follow\s*up|update|review|prepare|draft|write|schedule|circle\s+back|get\s+back|reply|check|ship|deliver)\b",
    re.IGNORECASE,
)
_DUE_HINT_RE = re.compile(
    r"\b(?:by\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|eod|end of day|next week)|due\s*[:=]?\s*\d{4}-\d{2}-\d{2}|by\s+\d{4}-\d{2}-\d{2})\b",  # noqa: E501
    re.IGNORECASE,
)


def _clean_commitment_text(text: str) -> str:
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned.strip(" -:\t")
    return cleaned.rstrip(".")


def _extract_due_hint(text: str) -> str:
    match = _DUE_HINT_RE.search(str(text or ""))
    if not match:
        return ""
    return _clean_commitment_text(match.group(0))


def _build_inbox_llm_provider(settings: Any) -> Any | None:
    memory_settings = getattr(settings, "memory", None)
    if memory_settings is None or not bool(getattr(memory_settings, "llm_extraction", False)):
        return None
    chat_settings = getattr(settings, "chat", None)
    provider_name = str(getattr(chat_settings, "default_provider", "") or "").strip()
    if not provider_name:
        return None
    model_name = getattr(chat_settings, "default_model", None)
    try:
        return make_provider(provider_name, model_name or None)
    except Exception:
        return None


def _parse_json_payload(text: str) -> dict[str, Any] | None:
    cleaned = str(text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
        if isinstance(value, dict):
            return value
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        snippet = cleaned[start : end + 1]
        try:
            value = json.loads(snippet)
            if isinstance(value, dict):
                return value
        except Exception:
            return None
    return None


def _thread_messages_payload(thread_messages: list[Any]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for row in thread_messages:
        payload.append(
            {
                "id": str(getattr(row, "id", "") or ""),
                "date": str(getattr(row, "date", "") or ""),
                "subject": str(getattr(row, "subject", "") or ""),
                "from": str(getattr(row, "sender", "") or ""),
                "to": str(getattr(row, "recipient", "") or ""),
                "snippet": str(getattr(row, "snippet", "") or ""),
                "body_text": str(getattr(row, "body_text", "") or ""),
                "direction": "outbound" if _is_outbound_message(row) else "inbound",
            }
        )
    return payload


def _extract_conversation_commitments_with_llm(
    *,
    settings: Any,
    thread_messages: list[Any],
    provider: Any,
) -> list[dict[str, Any]]:
    outbound = [row for row in thread_messages if _is_outbound_message(row)]
    if not outbound:
        return []
    thread_payload = _thread_messages_payload(thread_messages)
    payload_json = json.dumps(thread_payload, ensure_ascii=True)
    thread_id = str(
        getattr(thread_messages[0], "thread_id", "") or getattr(thread_messages[0], "id", "") or ""
    )
    antahkarana_context = ""
    try:
        _, rendered = build_chat_antahkarana_context(
            settings,
            user_input=(
                "Extract explicit outbound commitments and due hints from this email thread.\n\n"
                f"{payload_json[:2000]}"
            ),
            session_id=f"inbox_extract:{thread_id or 'thread'}",
            provider=provider,
            decision_store=None,
            event_log=None,
            callsite="inbox.commitment_extractor.antahkarana",
        )
        antahkarana_context = str(rendered or "")
    except Exception:
        antahkarana_context = ""

    try:
        runtime = generate_with_prompt(
            provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="inbox.commitment_extractor.messages",
            variables={
                "thread_payload_json": payload_json,
                "antahkarana_context": antahkarana_context or "none",
            },
            tools=[],
            tool_choice="none",
            timeout_s=20,
            request_text="Extract commitments and due hints from this email thread.",
            context_text=payload_json,
            callsite="inbox.commitment_extractor",
        )
    except Exception:
        return []
    parsed = _parse_json_payload(str(getattr(runtime.result, "text", "") or ""))
    if not isinstance(parsed, dict):
        return []
    rows = parsed.get("commitments")
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = _clean_commitment_text(str(row.get("title", "") or ""))
        if len(title) < 12:
            continue
        due_hint = _clean_commitment_text(str(row.get("due_hint", "") or ""))
        key = f"{title.lower()}|{due_hint.lower()}"
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "title": title,
                "due_hint": due_hint,
                "source_message_id": str(row.get("source_message_id", "") or ""),
                "source_date": str(row.get("source_date", "") or ""),
                "confidence": float(row.get("confidence") or 0.0),
                "extraction_mode": "llm",
            }
        )
    return out[:5]


def _extract_conversation_commitments(
    thread_messages: list[Any],
    *,
    settings: Any | None = None,
) -> list[dict[str, Any]]:
    llm_rows: list[dict[str, Any]] = []
    if settings is not None:
        provider = _build_inbox_llm_provider(settings)
        if provider is not None:
            llm_rows = _extract_conversation_commitments_with_llm(
                settings=settings,
                thread_messages=thread_messages,
                provider=provider,
            )
    if llm_rows:
        return llm_rows

    commitments: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in thread_messages:
        if not _is_outbound_message(row):
            continue
        text = str(getattr(row, "body_text", "") or getattr(row, "snippet", "") or "").strip()
        if not text:
            continue
        sentences = re.split(r"(?<=[.!?])\s+", text)
        for sentence in sentences:
            cleaned = _clean_commitment_text(sentence)
            lowered = cleaned.lower()
            if len(cleaned) < 12:
                continue
            if not _PROMISE_SENTENCE_RE.search(cleaned):
                continue
            if not _PROMISE_ACTION_HINT_RE.search(cleaned):
                continue
            if lowered.startswith(("hi", "hello", "thanks")):
                continue
            due_hint = _extract_due_hint(cleaned)
            key = f"{cleaned.lower()}|{due_hint.lower()}"
            if key in seen:
                continue
            seen.add(key)
            commitments.append(
                {
                    "title": cleaned,
                    "due_hint": due_hint,
                    "source_message_id": str(getattr(row, "id", "") or ""),
                    "source_date": str(getattr(row, "date", "") or ""),
                    "extraction_mode": "rules",
                }
            )
    return commitments[:5]


def _thread_summary(thread_messages: list[Any], *, settings: Any | None = None) -> dict[str, Any]:
    ordered = sorted(
        thread_messages,
        key=lambda row: (
            _parse_message_date(getattr(row, "date", "")) is not None,
            _parse_message_date(getattr(row, "date", "")) or datetime.min,
        ),
    )
    latest = ordered[-1] if ordered else None
    participants: list[str] = []
    for row in ordered:
        for value in (getattr(row, "sender", ""), getattr(row, "recipient", "")):
            email = _extract_email(value)
            if email and email not in participants:
                participants.append(email)
    latest_direction = ""
    if latest is not None:
        latest_direction = "outbound" if _is_outbound_message(latest) else "inbound"
    derived_commitments = _extract_conversation_commitments(ordered, settings=settings)
    return {
        "thread_messages": [
            {
                "id": getattr(row, "id", ""),
                "subject": getattr(row, "subject", ""),
                "from": getattr(row, "sender", ""),
                "to": getattr(row, "recipient", ""),
                "date": getattr(row, "date", ""),
                "snippet": getattr(row, "snippet", ""),
                "body_text": getattr(row, "body_text", ""),
                "labels": list(getattr(row, "labels", []) or []),
                "direction": "outbound" if _is_outbound_message(row) else "inbound",
            }
            for row in ordered
        ],
        "thread_message_count": len(ordered),
        "participant_addresses": participants,
        "latest_message_id": getattr(latest, "id", "") if latest is not None else "",
        "latest_message_date": getattr(latest, "date", "") if latest is not None else "",
        "latest_message_from": getattr(latest, "sender", "") if latest is not None else "",
        "latest_direction": latest_direction,
        "derived_commitments": derived_commitments,
        "derived_commitment_count": len(derived_commitments),
        "derived_commitment_mode": (
            str(derived_commitments[0].get("extraction_mode") or "") if derived_commitments else ""
        ),
    }


def _resolve_thread_target(
    *,
    settings: Any,
    sender: str,
    source_ref: str,
    subject: str,
    snippet: str,
    fallback_person_id: str,
    fallback_display_name: str,
) -> dict[str, str]:
    person_id = str(fallback_person_id or "").strip()
    display_name = str(fallback_display_name or "").strip()
    if person_id:
        return {
            "target_person_id": person_id,
            "target_display_name": display_name or _extract_email(sender) or sender,
            "target_matched_on": "governed_action",
        }

    paths = getattr(settings, "paths", None)
    db_path = getattr(paths, "db_path", None)
    if db_path is None:
        return {
            "target_person_id": "",
            "target_display_name": display_name or _extract_email(sender) or sender,
            "target_matched_on": "",
        }

    from brain.graph import PeopleGraphService

    cleaned = _extract_email(sender) or sender
    resolution = PeopleGraphService(db_path).resolve_owner(
        cleaned,
        source_kind="gmail_inbox_thread",
        source_ref=source_ref,
        source_context=f"subject={subject}\nsnippet={snippet[:240]}",
        create_stub=True,
    )
    return {
        "target_person_id": str(resolution.person_id or ""),
        "target_display_name": str(resolution.display_name or cleaned),
        "target_matched_on": str(resolution.matched_on or ""),
    }


def _waiting_state_for(*, has_active_draft: bool, send_action: dict[str, Any]) -> str:
    if send_action:
        approval_status = str(send_action.get("approval_status") or "")
        status = str(send_action.get("status") or "")
        if approval_status == "pending" or status == "pending_approval":
            return "queued_send"
        if approval_status == "approved" or status in {"completed", "executed", "sent"}:
            return "sent_reply"
    if has_active_draft:
        return "drafted_reply"
    return "needs_reply"


def _conversation_id(*, thread_id: str | None, message_id: str | None) -> str:
    thread = str(thread_id or "").strip()
    if thread:
        return f"email_thread_{thread}"
    message = str(message_id or "").strip()
    return f"email_message_{message}" if message else ""


def _commitment_key(*, conversation_id: str, title: str) -> tuple[str, str]:
    return (conversation_id.strip().lower(), _clean_commitment_text(title).lower())


def _normalize_due_date_from_hint(due_hint: str) -> str | None:
    text = str(due_hint or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    match = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if match:
        return match.group(1)
    return None


def build_inbox_thread_rows(
    *,
    settings: Any,
    query: str = "is:unread",
    max_messages: int = 5,
) -> list[dict[str, Any]]:
    from brain.connectors.gmail import GmailConnector

    connector = GmailConnector.from_settings(settings.connectors.gmail)
    messages = connector.list_messages(max_results=max_messages, query=query)

    action_rows: list[dict[str, Any]] = []
    existing_commitments: list[dict[str, Any]] = []
    paths = getattr(settings, "paths", None)
    drafts = getattr(settings, "drafts", None)
    if paths is not None and getattr(paths, "db_path", None) is not None:
        action_rows = GovernedActionStore(paths.db_path).list_actions(limit=200)
        existing_commitments = ProjectStore(paths.db_path).list_commitments(
            origin_type="conversation"
        )
    create_by_thread: dict[str, dict[str, Any]] = {}
    send_by_draft: dict[str, dict[str, Any]] = {}
    for row in action_rows:
        metadata = row.get("metadata") or {}
        action_type = str(row.get("action_type") or "")
        draft_id = str(metadata.get("draft_id") or row.get("source_ref") or "")
        thread_id = str(metadata.get("thread_id") or "")
        if action_type == "draft_create" and thread_id and thread_id not in create_by_thread:
            create_by_thread[thread_id] = row
        if (
            action_type in {"draft_send", "email_draft_send"}
            and draft_id
            and draft_id not in send_by_draft
        ):
            send_by_draft[draft_id] = row

    active_drafts: dict[str, Any] = {}
    if (
        paths is not None
        and getattr(paths, "vault", None) is not None
        and drafts is not None
        and getattr(drafts, "active_dir", None) is not None
    ):
        manager = DraftManager(
            vault_root=paths.vault,
            active_dir=drafts.active_dir,
            sent_dir=drafts.sent_dir,
            expired_dir=drafts.expired_dir,
            expiry_days=drafts.expiry_days,
        )
        active_drafts = {draft.id: draft for draft in manager.list(DraftStatus.ACTIVE)}

    existing_commitment_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in existing_commitments:
        conversation_id = str(row.get("origin_ref") or "").strip()
        title = str(row.get("title") or "").strip()
        if not conversation_id or not title:
            continue
        existing_commitment_by_key[
            _commitment_key(conversation_id=conversation_id, title=title)
        ] = row

    rows: list[dict[str, Any]] = []
    for row in messages[:max_messages]:
        message_id = str(row.get("id") or "")
        if not message_id:
            continue
        detail = connector.get_message(message_id)
        thread_messages = _load_thread_messages(connector=connector, detail=detail)
        thread_summary = _thread_summary(thread_messages, settings=settings)
        create_action = create_by_thread.get(detail.thread_id) or {}
        create_meta = create_action.get("metadata") or {}
        draft_id = str(create_meta.get("draft_id") or "")
        active_draft = active_drafts.get(draft_id) if draft_id else None
        send_action = send_by_draft.get(draft_id, {}) if draft_id else {}
        waiting_state = _waiting_state_for(
            has_active_draft=active_draft is not None,
            send_action=send_action,
        )
        if waiting_state == "needs_reply" and thread_summary.get("latest_direction") == "outbound":
            waiting_state = "sent_reply"
        conversation_id = _conversation_id(thread_id=detail.thread_id, message_id=detail.id)
        target = _resolve_thread_target(
            settings=settings,
            sender=detail.sender,
            source_ref=detail.thread_id or detail.id,
            subject=detail.subject,
            snippet=detail.snippet,
            fallback_person_id=str(
                create_meta.get("target_person_id")
                or (send_action.get("metadata") or {}).get("target_person_id")
                or ""
            ),
            fallback_display_name=str(
                create_meta.get("target_display_name")
                or (send_action.get("metadata") or {}).get("target_display_name")
                or ""
            ),
        )
        derived_commitments = []
        for item in list(thread_summary.get("derived_commitments") or []):
            existing = existing_commitment_by_key.get(
                _commitment_key(
                    conversation_id=conversation_id,
                    title=str(item.get("title") or ""),
                )
            )
            enriched = dict(item)
            enriched["promoted_commitment_id"] = str(
                existing.get("commitment_id") if existing is not None else ""
            )
            enriched["promoted_status"] = str(
                existing.get("status") if existing is not None else ""
            )
            enriched["promoted_due_date"] = str(
                existing.get("due_date") if existing is not None else ""
            )
            derived_commitments.append(enriched)
        rows.append(
            {
                "id": detail.id,
                "conversation_id": conversation_id,
                "thread_id": detail.thread_id,
                "subject": detail.subject,
                "from": detail.sender,
                "to": detail.recipient,
                "date": detail.date,
                "snippet": detail.snippet,
                "labels": detail.labels,
                "reply_to": _extract_email(detail.sender) or detail.sender,
                "waiting_state": waiting_state,
                "reply_draft_id": active_draft.id if active_draft is not None else "",
                "reply_draft_path": str(active_draft.path)
                if active_draft and active_draft.path
                else "",
                "reply_send_action_id": str(send_action.get("action_id") or ""),
                "reply_send_status": str(send_action.get("status") or ""),
                "reply_send_approval_status": str(send_action.get("approval_status") or ""),
                **{
                    **thread_summary,
                    "derived_commitments": derived_commitments,
                    "derived_commitment_count": len(derived_commitments),
                    "promoted_commitment_count": len(
                        [item for item in derived_commitments if item.get("promoted_commitment_id")]
                    ),
                },
                **target,
            }
        )

    if rows and paths is not None:
        db_path = getattr(paths, "db_path", None)
        vault_path = getattr(paths, "vault", None)
        shell_exec = getattr(settings, "shell_exec", None)
        repo_root = getattr(shell_exec, "cwd_root", None)
        if db_path is not None and vault_path is not None and repo_root is not None:
            best_effort_sync_work_graph_context(
                db_path=db_path,
                vault_path=vault_path,
                repo_root=repo_root,
                operator_context={"inbox_threads": rows},
                reason="inbox thread refresh",
            )
    return rows


def promote_inbox_commitments(
    *,
    settings: Any,
    query: str = "is:unread",
    max_messages: int = 10,
    dry_run: bool = False,
    queue_reminders: bool = False,
    reminder_days_ahead: int = 2,
) -> dict[str, Any]:
    rows = build_inbox_thread_rows(
        settings=settings,
        query=query,
        max_messages=max_messages,
    )
    paths = getattr(settings, "paths", None)
    if paths is None or getattr(paths, "db_path", None) is None:
        return {
            "query": query,
            "dry_run": dry_run,
            "queue_reminders": queue_reminders,
            "reminder_days_ahead": reminder_days_ahead,
            "rows_scanned": len(rows),
            "promotions": [],
            "created_count": 0,
            "existing_count": 0,
            "queued_reminder_count": 0,
        }

    store = ProjectStore(paths.db_path)
    promotions: list[dict[str, Any]] = []
    created_count = 0
    existing_count = 0
    candidate_commitment_ids: set[str] = set()
    for row in rows:
        conversation_id = str(row.get("conversation_id") or "")
        for item in list(row.get("derived_commitments") or []):
            payload = {
                "conversation_id": conversation_id,
                "thread_id": str(row.get("thread_id") or ""),
                "message_id": str(row.get("id") or ""),
                "commitment_title": str(item.get("title") or ""),
                "due_hint": str(item.get("due_hint") or ""),
                "participant_person_id": str(row.get("target_person_id") or ""),
                "participant_display_name": str(
                    row.get("target_display_name") or row.get("reply_to") or ""
                ),
                "source_message_id": str(item.get("source_message_id") or ""),
                "status": "existing" if item.get("promoted_commitment_id") else "created",
                "commitment_id": str(item.get("promoted_commitment_id") or ""),
            }
            if item.get("promoted_commitment_id"):
                existing_count += 1
                promotions.append(payload)
                if queue_reminders and str(item.get("promoted_commitment_id") or ""):
                    candidate_commitment_ids.add(str(item.get("promoted_commitment_id") or ""))
                continue

            if dry_run:
                promotions.append(payload)
                continue

            due_hint = str(item.get("due_hint") or "")
            notes = f"Promoted from email conversation {conversation_id}."
            if due_hint:
                notes += f" Due hint: {due_hint}."
            record = store.create_commitment(
                str(item.get("title") or ""),
                owner=str(row.get("target_display_name") or row.get("reply_to") or ""),
                owner_person_id=str(row.get("target_person_id") or "") or None,
                due_date=_normalize_due_date_from_hint(due_hint),
                origin_type="conversation",
                origin_ref=conversation_id,
                notes=notes,
                metadata={
                    "conversation_id": conversation_id,
                    "thread_id": str(row.get("thread_id") or ""),
                    "message_id": str(row.get("id") or ""),
                    "source_message_id": str(item.get("source_message_id") or ""),
                    "source_date": str(item.get("source_date") or ""),
                    "due_hint": due_hint,
                    "participant_addresses": list(row.get("participant_addresses") or []),
                    "derived_from": "inbox_thread",
                },
            )
            payload["commitment_id"] = record.commitment_id
            promotions.append(payload)
            created_count += 1
            if queue_reminders:
                candidate_commitment_ids.add(record.commitment_id)

    queued_reminder_count = 0
    if queue_reminders and not dry_run and candidate_commitment_ids:
        eligible_rows = {
            str(row.get("commitment_id") or ""): row
            for row in conversation_commitments_ready_for_reminder(
                settings=settings,
                days_ahead=reminder_days_ahead,
                limit=max(len(candidate_commitment_ids) * 3, 50),
            )
        }
        promotions_by_commitment_id = {
            str(row.get("commitment_id") or ""): row
            for row in promotions
            if str(row.get("commitment_id") or "")
        }
        for commitment_id in sorted(candidate_commitment_ids):
            eligible = eligible_rows.get(commitment_id)
            if eligible is None:
                continue
            try:
                action = queue_commitment_reminder(settings=settings, commitment_id=commitment_id)
            except ValueError:
                continue
            queued_reminder_count += 1
            payload = promotions_by_commitment_id.get(commitment_id)
            if payload is not None:
                payload["reminder_status"] = "queued"
                payload["reminder_action_id"] = action.action_id
                payload["reminder_why"] = eligible.get("why")

    return {
        "query": query,
        "dry_run": dry_run,
        "queue_reminders": queue_reminders,
        "reminder_days_ahead": reminder_days_ahead,
        "rows_scanned": len(rows),
        "promotions": promotions,
        "created_count": created_count,
        "existing_count": existing_count,
        "queued_reminder_count": queued_reminder_count,
    }

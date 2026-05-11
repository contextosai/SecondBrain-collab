"""Autonomous research queue and ignorance-triggered learning loop."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.eval import generate_with_prompt
from brain.prompts import PromptStore
from brain.retrieve import HybridRetriever
from brain.state.db import get_connection
from brain.state.event_log import EventLog

_PROMPT_STORE = PromptStore(allow_overrides=False)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True)


def _json_loads_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, str) or not payload:
        return {}
    try:
        value = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    if isinstance(value, dict):
        return value
    return {}


@dataclass(frozen=True)
class ResearchQueueItem:
    queue_id: str
    status: str
    priority: int
    topic: str
    query_text: str
    query_hash: str
    trigger_type: str
    trigger_text: str
    session_id: str | None = None
    source_event_id: str | None = None
    attempt_count: int = 0
    last_error: str = ""
    patch_path: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    run_after: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "queue_id": self.queue_id,
            "status": self.status,
            "priority": self.priority,
            "topic": self.topic,
            "query_text": self.query_text,
            "query_hash": self.query_hash,
            "trigger_type": self.trigger_type,
            "trigger_text": self.trigger_text,
            "session_id": self.session_id,
            "source_event_id": self.source_event_id,
            "attempt_count": self.attempt_count,
            "last_error": self.last_error,
            "patch_path": self.patch_path,
            "payload": dict(self.payload),
            "run_after": self.run_after,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class IgnoranceSignal:
    topic: str
    query_text: str
    trigger_text: str
    reason: str
    confidence: float


def _row_to_item(row: Any) -> ResearchQueueItem:
    return ResearchQueueItem(
        queue_id=str(row["queue_id"]),
        status=str(row["status"]),
        priority=int(row["priority"]),
        topic=str(row["topic"]),
        query_text=str(row["query_text"]),
        query_hash=str(row["query_hash"]),
        trigger_type=str(row["trigger_type"]),
        trigger_text=str(row["trigger_text"]),
        session_id=row["session_id"],
        source_event_id=row["source_event_id"],
        attempt_count=int(row["attempt_count"]),
        last_error=str(row["last_error"]),
        patch_path=str(row["patch_path"]),
        payload=_json_loads_dict(row["payload_json"]),
        run_after=row["run_after"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class ResearchQueueStore:
    """Persistent queue for autonomous research tasks."""

    def __init__(self, db_path: Path, *, event_log: EventLog | None = None):
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.event_log = event_log

    def enqueue(
        self,
        *,
        topic: str,
        query_text: str = "",
        trigger_type: str = "ignorance_signal",
        trigger_text: str = "",
        session_id: str | None = None,
        source_event_id: str | None = None,
        priority: int = 5,
        payload: dict[str, Any] | None = None,
        run_after: str | None = None,
        dedup_window_hours: int = 24,
    ) -> ResearchQueueItem:
        now = _utc_now()
        normalized_topic = _normalize_text(topic) or "unknown topic"
        normalized_query = _normalize_text(query_text or topic)
        query_hash = hashlib.sha256(normalized_query.encode("utf-8")).hexdigest()[:24]
        queue_id = f"rq_{uuid4().hex}"
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=max(1, int(dedup_window_hours)))
        ).isoformat()

        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            existing_id = conn.execute(
                """
                SELECT queue_id
                FROM research_queue
                WHERE query_hash = ?
                  AND status IN ('pending', 'running')
                  AND created_at >= ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (query_hash, cutoff),
            ).fetchone()
            if existing_id is not None:
                existing = self.get(str(existing_id[0]))
                if existing is not None:
                    return existing

            conn.execute(
                """
                INSERT INTO research_queue (
                    queue_id, status, priority, topic, query_text, query_hash,
                    trigger_type, trigger_text, session_id, source_event_id,
                    attempt_count, last_error, patch_path, payload_json,
                    run_after, created_at, updated_at
                )
                VALUES (?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, 0, '', '', ?, ?, ?, ?)
                """,
                (
                    queue_id,
                    int(priority),
                    normalized_topic,
                    query_text.strip(),
                    query_hash,
                    trigger_type,
                    trigger_text.strip()[:500],
                    session_id,
                    source_event_id,
                    _json_dumps(payload or {}),
                    run_after or now,
                    now,
                    now,
                ),
            )
            conn.commit()

        item = self.get(queue_id)
        if item is None:
            raise RuntimeError("Failed to enqueue research task")
        self._audit("enqueue", queue_id=queue_id, after=item.to_dict())
        return item

    def get(self, queue_id: str) -> ResearchQueueItem | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT queue_id, status, priority, topic, query_text, query_hash,
                       trigger_type, trigger_text, session_id, source_event_id,
                       attempt_count, last_error, patch_path, payload_json,
                       run_after, created_at, updated_at
                FROM research_queue
                WHERE queue_id = ?
                LIMIT 1
                """,
                (queue_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_item(row)

    def list(self, *, status: str | None = None, limit: int = 50) -> list[ResearchQueueItem]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT queue_id, status, priority, topic, query_text, query_hash,
                       trigger_type, trigger_text, session_id, source_event_id,
                       attempt_count, last_error, patch_path, payload_json,
                       run_after, created_at, updated_at
                FROM research_queue
                {where}
                ORDER BY priority ASC, created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_row_to_item(row) for row in rows]

    def list_due(self, *, limit: int = 10, as_of: str | None = None) -> list[ResearchQueueItem]:
        now = as_of or _utc_now()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT queue_id, status, priority, topic, query_text, query_hash,
                       trigger_type, trigger_text, session_id, source_event_id,
                       attempt_count, last_error, patch_path, payload_json,
                       run_after, created_at, updated_at
                FROM research_queue
                WHERE status = 'pending' AND run_after <= ?
                ORDER BY priority ASC, created_at ASC
                LIMIT ?
                """,
                (now, max(1, int(limit))),
            ).fetchall()
        return [_row_to_item(row) for row in rows]

    def claim_due(self, *, max_items: int = 3, as_of: str | None = None) -> list[ResearchQueueItem]:
        now = as_of or _utc_now()
        due = self.list_due(limit=max_items, as_of=now)
        claimed: list[ResearchQueueItem] = []
        for item in due:
            with get_connection(self.db_path) as conn:
                cursor = conn.execute(
                    """
                    UPDATE research_queue
                    SET status = 'running', attempt_count = attempt_count + 1, updated_at = ?
                    WHERE queue_id = ? AND status = 'pending'
                    """,
                    (now, item.queue_id),
                )
                conn.commit()
            if int(getattr(cursor, "rowcount", 0) or 0) <= 0:
                continue
            updated = self.get(item.queue_id)
            if updated is not None:
                claimed.append(updated)
                self._audit("claim", queue_id=updated.queue_id, after=updated.to_dict())
        return claimed

    def mark_completed(
        self,
        queue_id: str,
        *,
        patch_path: str = "",
        payload: dict[str, Any] | None = None,
    ) -> ResearchQueueItem:
        current = self.get(queue_id)
        if current is None:
            raise ValueError(f"Research queue item not found: {queue_id}")
        merged_payload = dict(current.payload)
        if payload:
            merged_payload.update(payload)
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE research_queue
                SET status = 'completed', patch_path = ?, last_error = '', payload_json = ?, updated_at = ?
                WHERE queue_id = ?
                """,  # noqa: E501
                (patch_path or current.patch_path, _json_dumps(merged_payload), now, queue_id),
            )
            conn.commit()
        updated = self.get(queue_id)
        if updated is None:
            raise RuntimeError("Failed to mark research queue item completed")
        self._audit(
            "complete", queue_id=queue_id, before=current.to_dict(), after=updated.to_dict()
        )
        return updated

    def mark_failed(
        self,
        queue_id: str,
        *,
        error: str,
        payload: dict[str, Any] | None = None,
        requeue: bool = False,
        retry_delay_minutes: int = 30,
    ) -> ResearchQueueItem:
        current = self.get(queue_id)
        if current is None:
            raise ValueError(f"Research queue item not found: {queue_id}")
        merged_payload = dict(current.payload)
        if payload:
            merged_payload.update(payload)
        now = _utc_now()
        next_run = (
            datetime.now(timezone.utc) + timedelta(minutes=max(1, int(retry_delay_minutes)))
        ).isoformat()
        status = "pending" if requeue else "failed"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE research_queue
                SET status = ?, last_error = ?, payload_json = ?, run_after = ?, updated_at = ?
                WHERE queue_id = ?
                """,
                (
                    status,
                    error[:1000],
                    _json_dumps(merged_payload),
                    next_run if requeue else current.run_after,
                    now,
                    queue_id,
                ),
            )
            conn.commit()
        updated = self.get(queue_id)
        if updated is None:
            raise RuntimeError("Failed to mark research queue item failed")
        self._audit("fail", queue_id=queue_id, before=current.to_dict(), after=updated.to_dict())
        return updated

    def count(self, *, status: str | None = None) -> int:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                f"SELECT COUNT(*) FROM research_queue {where}", tuple(params)
            ).fetchone()
        return int((row[0] if row else 0) or 0)

    def _audit(
        self,
        action: str,
        *,
        queue_id: str,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="research_queue_mutation",
            actor="autonomous_research",
            inputs={"action": action, "queue_id": queue_id},
            outputs={"before": before, "after": after},
            status="completed",
            trace_id=f"research_queue:{action}:{queue_id}",
            metadata={"source": "ResearchQueueStore"},
        )


class IgnoranceDetector:
    """Detect assistant uncertainty that should trigger autonomous research."""

    def __init__(self):
        self._patterns: list[tuple[re.Pattern[str], str, float]] = [
            (
                re.compile(r"\bi\s+(?:do\s+not|don't)\s+know\b", re.IGNORECASE),
                "explicit_unknown",
                0.95,
            ),
            (re.compile(r"\bnot\s+sure\b", re.IGNORECASE), "uncertain_answer", 0.82),
            (
                re.compile(r"\binsufficient\s+(?:information|context|data)\b", re.IGNORECASE),
                "insufficient_information",
                0.90,
            ),
            (
                re.compile(
                    r"\b(?:unable|can(?:not|'t))\s+to\s+(?:answer|determine|verify|confirm)\b",
                    re.IGNORECASE,
                ),
                "unable_to_determine",
                0.88,
            ),
            (
                re.compile(
                    r"\bneed\s+(?:more|additional)\s+(?:context|information|details|sources)\b",
                    re.IGNORECASE,
                ),
                "needs_more_context",
                0.80,
            ),
        ]

    def detect(self, *, user_text: str, assistant_text: str) -> list[IgnoranceSignal]:
        text = str(assistant_text or "").strip()
        if not text:
            return []
        topic = self._derive_topic(user_text=user_text, assistant_text=text)
        query = str(user_text or topic).strip()[:300]
        out: list[IgnoranceSignal] = []
        for pattern, reason, confidence in self._patterns:
            match = pattern.search(text)
            if match is None:
                continue
            out.append(
                IgnoranceSignal(
                    topic=topic,
                    query_text=query,
                    trigger_text=text[:500],
                    reason=reason,
                    confidence=confidence,
                )
            )
        return out

    @staticmethod
    def _derive_topic(*, user_text: str, assistant_text: str) -> str:
        raw = _normalize_text(user_text)
        if raw:
            return raw[:200]
        fallback = _normalize_text(assistant_text)
        return fallback[:200] or "unknown topic"


class AutonomousResearchLearner:
    """Observe ignorance signals and produce knowledge patches from queued items."""

    def __init__(
        self,
        *,
        queue_store: ResearchQueueStore,
        retriever: HybridRetriever,
        event_log: EventLog,
        vault_path: Path,
        patch_dir: str = "vault/05_playbooks/knowledge_patches",
        detector: IgnoranceDetector | None = None,
        llm_provider: Any | None = None,
        enabled: bool = True,
        auto_queue: bool = True,
        max_pending: int = 200,
    ):
        self.queue_store = queue_store
        self.retriever = retriever
        self.event_log = event_log
        self.vault_path = Path(vault_path)
        self.patch_dir = patch_dir
        self.detector = detector or IgnoranceDetector()
        self.llm_provider = llm_provider
        self.enabled = bool(enabled)
        self.auto_queue = bool(auto_queue)
        self.max_pending = max(1, int(max_pending))

    def observe_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        assistant_text: str,
        source_event_id: str | None = None,
    ) -> list[ResearchQueueItem]:
        if not self.enabled or not self.auto_queue:
            return []
        signals = self.detector.detect(user_text=user_text, assistant_text=assistant_text)
        if not signals:
            return []
        if self.queue_store.count(status="pending") >= self.max_pending:
            self.event_log.log_event(
                event_type="research_queue_skip",
                actor="autonomous_research",
                session_id=session_id,
                inputs={"reason": "queue_at_capacity", "max_pending": self.max_pending},
                outputs={"pending_count": self.queue_store.count(status="pending")},
                status="completed",
            )
            return []

        created: list[ResearchQueueItem] = []
        seen_queue_ids: set[str] = set()
        for signal in signals:
            item = self.queue_store.enqueue(
                topic=signal.topic,
                query_text=signal.query_text,
                trigger_type=signal.reason,
                trigger_text=signal.trigger_text,
                session_id=session_id,
                source_event_id=source_event_id,
                priority=self._priority_for_confidence(signal.confidence),
                payload={"confidence": signal.confidence},
            )
            if item.queue_id in seen_queue_ids:
                continue
            seen_queue_ids.add(item.queue_id)
            created.append(item)

        if created:
            self.event_log.log_event(
                event_type="research_queue_enqueued",
                actor="autonomous_research",
                session_id=session_id,
                inputs={"signals": [s.reason for s in signals], "query": user_text[:200]},
                outputs={"created_queue_ids": [item.queue_id for item in created]},
                status="completed",
            )
        return created

    def process_due(self, *, max_items: int = 3, dry_run: bool = False) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        if dry_run:
            return [self._preview_item(item) for item in self.queue_store.list_due(limit=max_items)]

        results: list[dict[str, Any]] = []
        for item in self.queue_store.claim_due(max_items=max_items):
            try:
                findings = self._build_local_findings(item.query_text or item.topic)
                patch_path = self._write_patch(item=item, findings=findings)
                updated = self.queue_store.mark_completed(
                    item.queue_id,
                    patch_path=str(patch_path),
                    payload={"findings_count": len(findings)},
                )
                results.append(
                    {
                        "queue_id": updated.queue_id,
                        "status": updated.status,
                        "topic": updated.topic,
                        "patch_path": updated.patch_path,
                        "findings_count": len(findings),
                    }
                )
                self.event_log.log_event(
                    event_type="research_patch_generated",
                    actor="autonomous_research",
                    session_id=updated.session_id,
                    inputs={"queue_id": updated.queue_id, "topic": updated.topic},
                    outputs={"patch_path": updated.patch_path, "findings_count": len(findings)},
                    artifacts=[updated.patch_path] if updated.patch_path else [],
                    status="completed",
                )
            except Exception as exc:  # pragma: no cover - defensive path
                failed = self.queue_store.mark_failed(item.queue_id, error=str(exc), requeue=False)
                results.append(
                    {
                        "queue_id": failed.queue_id,
                        "status": failed.status,
                        "topic": failed.topic,
                        "error": failed.last_error,
                    }
                )
        return results

    @staticmethod
    def _priority_for_confidence(confidence: float) -> int:
        if confidence >= 0.9:
            return 2
        if confidence >= 0.8:
            return 3
        return 5

    def _preview_item(self, item: ResearchQueueItem) -> dict[str, Any]:
        return {
            "queue_id": item.queue_id,
            "status": item.status,
            "priority": item.priority,
            "topic": item.topic,
            "query_text": item.query_text,
            "run_after": item.run_after,
        }

    def _build_local_findings(self, query: str) -> list[dict[str, Any]]:
        try:
            hits = self.retriever.search(query, top_k=6)
        except Exception:
            hits = []
        findings: list[dict[str, Any]] = []
        for hit in hits:
            findings.append(
                {
                    "source_path": hit.source_path,
                    "anchor": hit.anchor,
                    "source_type": hit.source_type,
                    "score": float(hit.score),
                    "snippet": str(hit.content or "").strip().replace("\n", " ")[:360],
                }
            )
        return findings

    def _write_patch(self, *, item: ResearchQueueItem, findings: list[dict[str, Any]]) -> Path:
        patch_root = self._resolve_patch_root()
        patch_root.mkdir(parents=True, exist_ok=True)
        slug = _slugify(item.topic)[:48] or "knowledge-gap"
        filename = (
            f"{datetime.now(timezone.utc).strftime('%Y-%m-%d')}-{slug}-{item.queue_id[-8:]}.md"
        )
        patch_path = patch_root / filename

        content = self._llm_render_patch(item=item, findings=findings)
        if not content:
            content = self._render_patch_heuristic(item=item, findings=findings)

        patch_path.write_text(content, encoding="utf-8")
        return patch_path

    def _resolve_patch_root(self) -> Path:
        raw = Path(self.patch_dir)
        if raw.is_absolute():
            return raw
        parts = raw.parts
        if parts and parts[0].lower() == "vault":
            rel = Path(*parts[1:]) if len(parts) > 1 else Path(".")
            return self.vault_path / rel
        return self.vault_path / raw

    def _llm_render_patch(
        self, *, item: ResearchQueueItem, findings: list[dict[str, Any]]
    ) -> str | None:
        if self.llm_provider is None or not findings:
            return None

        context = []
        for finding in findings:
            context.append(f"- Source ({finding.get('source_type')}): {finding.get('snippet')}")
        context_str = "\n".join(context)

        try:
            runtime = generate_with_prompt(
                self.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="intelligence.knowledge_patch",
                variables={
                    "topic": item.topic,
                    "trigger_text": item.trigger_text,
                    "context": context_str,
                },
                tools=[],
                request_text=item.query_text or item.topic,
                context_text=context_str,
                callsite="intelligence.autonomous.knowledge_patch",
                session_id=item.session_id,
                trace_id=item.queue_id,
                event_log=self.event_log,
            )
            text = runtime.result.text.strip()
            if not text:
                return None
            return (
                f"{text}\n\n"
                f"---\n"
                f"**Metadata**\n"
                f"- Queue ID: {item.queue_id}\n"
                f"- Method: llm_synthesis\n"
                f"- Created: {_utc_now()}\n"
            )
        except Exception:
            return None

    @staticmethod
    def _render_patch_heuristic(*, item: ResearchQueueItem, findings: list[dict[str, Any]]) -> str:
        lines = [
            f"# Knowledge Patch: {item.topic}",
            "",
            "## Trigger",
            f"- Queue ID: {item.queue_id}",
            f"- Trigger Type: {item.trigger_type}",
            f"- Session: {item.session_id or 'n/a'}",
            f"- Created: {item.created_at or _utc_now()}",
            "",
            "## Research Query",
            item.query_text or item.topic,
            "",
            "## Observed Gap",
            item.trigger_text or "Assistant flagged insufficient certainty.",
            "",
            "## Local Findings",
        ]
        if not findings:
            lines.append("- No local findings. Add relevant docs and re-run this research item.")
        else:
            for idx, finding in enumerate(findings, 1):
                lines.append(
                    f"{idx}. [{finding.get('source_type')}] {finding.get('source_path')} "
                    f"(score={finding.get('score'):.3f})"
                )
                lines.append(f"   - Anchor: {finding.get('anchor')}")
                lines.append(f"   - Snippet: {finding.get('snippet')}")
        lines.extend(
            [
                "",
                "## Suggested Next Steps",
                "- Validate the top findings against the original question.",
                "- Convert confirmed findings into durable docs or playbooks.",
                "- Re-run `sb brain dream --json` after additional sessions to synthesize new patterns.",  # noqa: E501
                "",
            ]
        )
        return "\n".join(lines)


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip())


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", str(text or "").strip().lower())
    return cleaned.strip("-")

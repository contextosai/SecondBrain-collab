"""Outcome feedback and attribution for MCP-assisted tasks."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from brain.intelligence.feedback_store import FeedbackStore
from brain.intelligence.models import FeedbackRecord
from brain.state.event_log import EventLog

from .models import McpOutcomeFeedback


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MCPFeedbackService:
    """Record task outcomes and attribute them to MCP capabilities."""

    def __init__(self, *, db_path: Path, event_log: EventLog | None = None):
        self.db_path = Path(db_path)
        self.event_log = event_log
        self.store = FeedbackStore(self.db_path, event_log=event_log)

    def record(
        self,
        *,
        session_id: str,
        task: str,
        success: bool,
        notes: str = "",
        used_capabilities: tuple[str, ...] = (),
    ) -> McpOutcomeFeedback:
        capabilities = tuple(used_capabilities or self._capabilities_for_session(session_id))
        record = self.store.add(
            FeedbackRecord(
                feedback_id="",
                feedback_type="rating",
                context_summary=task,
                correction=notes or ("task_succeeded" if success else "task_failed"),
                session_id=session_id,
                original_response="",
                applied=success,
                strategy_adjustment="",
                metadata={
                    "source": "mcp",
                    "success": success,
                    "used_capabilities": list(capabilities),
                    "notes": notes,
                },
            )
        )
        payload = McpOutcomeFeedback(
            feedback_id=record.feedback_id,
            session_id=session_id,
            task=task,
            success=success,
            used_capabilities=capabilities,
            notes=notes,
            created_at=record.created_at,
        )
        if self.event_log is not None:
            self.event_log.log_event(
                event_type="mcp.outcome.recorded",
                actor="user",
                session_id=session_id,
                outputs=payload.to_dict(),
                status="completed",
                metadata={"used_capabilities": list(capabilities)},
            )
        return payload

    def list_recent(self, *, limit: int = 20) -> list[McpOutcomeFeedback]:
        rows = []
        for item in self.store.list_recent(feedback_type="rating", limit=limit):
            if str(item.metadata.get("source")) != "mcp":
                continue
            rows.append(
                McpOutcomeFeedback(
                    feedback_id=item.feedback_id,
                    session_id=str(item.session_id or ""),
                    task=item.context_summary,
                    success=bool(item.metadata.get("success")),
                    used_capabilities=tuple(
                        str(x) for x in item.metadata.get("used_capabilities", []) if str(x)
                    ),
                    notes=str(item.metadata.get("notes") or item.correction or ""),
                    created_at=item.created_at,
                )
            )
        return rows

    def summary(self, *, limit: int = 200) -> dict[str, int]:
        total = 0
        success = 0
        failure = 0
        for row in self.list_recent(limit=limit):
            total += 1
            if row.success:
                success += 1
            else:
                failure += 1
        return {"total": total, "success": success, "failure": failure}

    def _capabilities_for_session(self, session_id: str) -> list[str]:
        if self.event_log is None:
            return []
        rows = self.event_log.list_tool_calls(limit=100, session_id=session_id)
        seen: list[str] = []
        for row in rows:
            tool_name = str(row.get("tool_name") or "")
            if tool_name.startswith("mcp:"):
                _, server_id, capability_name = tool_name.split(":", 2)
                qualified = f"{server_id}:{capability_name}"
                if qualified not in seen:
                    seen.append(qualified)
        return seen

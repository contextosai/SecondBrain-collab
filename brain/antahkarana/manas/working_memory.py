"""Manas working memory assembly.

Short-horizon context selection that keeps the current focus, recalled memory,
identity cues, and goal cues in a compact deterministic window for Buddhi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.contracts import Impulse

_DEFAULT_TOKEN_BUDGET = 1200
_MAX_HISTORY = 8
_MAX_MEMORY_MATCHES = 4


def _content_text(payload: dict[str, Any]) -> str:
    for key in ("content", "query", "raw_text", "output_summary"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _approx_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text.split()))


def _compact_query(text: str, max_terms: int = 6) -> str:
    words = [part.strip(".,!?():;[]{}").lower() for part in text.split()]
    filtered = [word for word in words if len(word) >= 4]
    if not filtered:
        filtered = [word for word in words if word]
    return " ".join(filtered[:max_terms])


def _query_candidates(text: str) -> list[str]:
    candidates: list[str] = []
    for term_count in (1, 2, 4, 6):
        query = _compact_query(text, max_terms=term_count)
        if query and query not in candidates:
            candidates.append(query)
    return candidates


def _identity_summary(self_model: Any | None) -> dict[str, Any]:
    if self_model is None:
        return {"themes": [], "roles": [], "values": [], "constraints": []}

    if hasattr(self_model, "to_dict"):
        model_dict = self_model.to_dict()
    elif isinstance(self_model, dict):
        model_dict = dict(self_model)
    else:
        model_dict = {}

    roles = model_dict.get("roles", [])
    role_names = []
    for role in roles:
        if isinstance(role, dict):
            name = role.get("name")
        else:
            name = getattr(role, "name", str(role))
        if name:
            role_names.append(str(name))

    return {
        "themes": list(model_dict.get("current_themes", model_dict.get("themes", []))),
        "roles": role_names,
        "values": list(model_dict.get("values", [])),
        "constraints": list(model_dict.get("constraints", [])),
        "ambitions": list(model_dict.get("long_term_ambitions", [])),
        "project_ownership": dict(model_dict.get("project_ownership", {})),
    }


@dataclass
class WorkingContext:
    """Compact attention window passed from Manas to Buddhi."""

    focus: dict[str, Any]
    context_items: list[dict[str, Any]] = field(default_factory=list)
    identity_context: dict[str, Any] = field(default_factory=dict)
    active_goals: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    memory_hits: int = 0
    token_estimate: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "focus": self.focus,
            "context_items": self.context_items,
            "identity_context": self.identity_context,
            "active_goals": self.active_goals,
            "sources": self.sources,
            "memory_hits": self.memory_hits,
            "token_estimate": self.token_estimate,
        }


class WorkingMemory:
    """Assemble a short deterministic working context for Buddhi."""

    def __init__(self, max_history: int = _MAX_HISTORY) -> None:
        self._history: list[WorkingContext] = []
        self._max_history = max_history

    @property
    def history(self) -> list[WorkingContext]:
        return list(self._history)

    def assemble(
        self,
        focus: Impulse | None,
        *,
        focus_score: float = 0.0,
        chitta: Any | None = None,
        self_model: Any | None = None,
        goals: list[str] | None = None,
        budget_tokens: int = _DEFAULT_TOKEN_BUDGET,
    ) -> WorkingContext:
        goals = goals or []
        focus_payload = dict(focus.payload) if focus else {}
        focus_text = _content_text(focus_payload)

        focus_item = {
            "content": focus_text,
            "source": "focus",
            "confidence": round(max(focus_score, 0.1), 4),
            "kind": focus.kind if focus else "none",
            "trace_id": focus.trace_id if focus else "",
        }

        token_budget = max(int(budget_tokens or _DEFAULT_TOKEN_BUDGET), 100)
        token_estimate = _approx_tokens(focus_text)

        context_items: list[dict[str, Any]] = []
        if focus_text:
            context_items.append(focus_item)

        memory_hits = 0
        if focus_text and chitta is not None and hasattr(chitta, "recall"):
            memories = []

            # Phase 12 - Load Shedding: Limit Chitta search depth if Prana is critical
            is_prana_critical = focus_payload.get("prana_critical", False)
            max_memory_matches = 1 if is_prana_critical else _MAX_MEMORY_MATCHES
            search_candidates = _query_candidates(focus_text)
            if is_prana_critical:
                search_candidates = search_candidates[:1]

            for query in search_candidates:
                try:
                    memories = chitta.recall(query, top_k=max_memory_matches)
                except Exception:
                    memories = []
                    break
                if memories:
                    break
            for memory in memories:
                memory_text = getattr(memory, "content", "")
                next_tokens = token_estimate + _approx_tokens(memory_text)
                if next_tokens > token_budget:
                    break
                context_items.append(
                    {
                        "id": getattr(memory, "id", ""),
                        "content": memory_text,
                        "source": f"chitta:{getattr(memory, 'store_type', 'memory')}",
                        "confidence": round(getattr(memory, "strength", 0.5), 4),
                        "importance": round(getattr(memory, "importance", 0.5), 4),
                    }
                )
                token_estimate = next_tokens
            memory_hits = len(context_items) - (1 if focus_text else 0)

        identity_context = _identity_summary(self_model)
        identity_text = " ".join(
            [
                " ".join(identity_context.get("themes", [])),
                " ".join(identity_context.get("roles", [])),
                " ".join(identity_context.get("values", [])),
            ]
        ).strip()
        if identity_text:
            identity_tokens = _approx_tokens(identity_text)
            if token_estimate + identity_tokens <= token_budget:
                context_items.append(
                    {
                        "content": identity_text,
                        "source": "ahamkara",
                        "confidence": 0.7,
                        "kind": "identity",
                    }
                )
                token_estimate += identity_tokens

        goal_text = " ".join(goals[:3]).strip()
        if goal_text:
            goal_tokens = _approx_tokens(goal_text)
            if token_estimate + goal_tokens <= token_budget:
                context_items.append(
                    {
                        "content": goal_text,
                        "source": "sankalpa",
                        "confidence": 0.7,
                        "kind": "goal",
                    }
                )
                token_estimate += goal_tokens

        sources = []
        for item in context_items:
            source = item.get("source")
            if source and source not in sources:
                sources.append(source)

        context = WorkingContext(
            focus=focus_item,
            context_items=context_items,
            identity_context=identity_context,
            active_goals=list(goals),
            sources=sources,
            memory_hits=max(memory_hits, 0),
            token_estimate=token_estimate,
        )
        self._history.append(context)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history :]
        return context

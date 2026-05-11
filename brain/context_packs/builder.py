"""Compatibility adapter for callers that still expect the legacy ContextPack shape."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Optional

from brain.retrieve import HybridRetriever

from .schema import ContextPack, RelevantFact

if TYPE_CHECKING:
    from brain.memory import MemoryContext
    from brain.ontology.service import OntologyService

    from .schema_v2 import ContextPackV2


def legacy_context_pack_from_v2(
    pack: "ContextPackV2",
    *,
    constraints: list[str] | None = None,
    preferences: list[str] | None = None,
    allowed_actions: list[str] | None = None,
    success_criteria: list[str] | None = None,
) -> ContextPack:
    """Project a v2 pack into the legacy ContextPack schema."""
    facts: list[RelevantFact] = []
    seen: set[str] = set()
    for item in pack.durable_facts:
        if item.category == "workflow_asset":
            anchor = f"workflow://{item.memory_id}"
        elif item.category == "fact":
            anchor = f"fact://{item.memory_id}"
        else:
            anchor = f"memory://{item.memory_id}"
        key = f"{anchor}::{item.text}"
        if key in seen:
            continue
        seen.add(key)
        facts.append(
            RelevantFact(
                content=item.text,
                source_anchor=anchor,
                relevance_score=item.score,
            )
        )
    for item in pack.evidence:
        anchor = item.anchor or item.path
        key = f"{anchor}::{item.text}"
        if key in seen:
            continue
        seen.add(key)
        facts.append(
            RelevantFact(
                content=item.text,
                source_anchor=anchor,
                relevance_score=item.score,
            )
        )

    return ContextPack(
        intent=pack.intent,
        constraints=_merge_list(pack.constraints, constraints or []),
        preferences=_merge_list(pack.preferences, preferences or []),
        relevant_facts=facts,
        prior_decisions=[
            f"{item.title} — {item.rationale}" if item.rationale else item.title
            for item in pack.prior_decisions
        ],
        open_loops=list(pack.open_loops),
        allowed_actions=_merge_list(pack.allowed_actions, allowed_actions or []),
        success_criteria=_merge_list(pack.success_criteria, success_criteria or []),
    )


class ContextPackBuilder:
    """Thin compatibility wrapper over ContextPackService."""

    def __init__(
        self,
        retriever: HybridRetriever,
        vault_path: Optional[Path] = None,
        ontology_service: "OntologyService | None" = None,
    ):
        self.retriever = retriever
        self.vault_path = vault_path or Path("vault")
        self.ontology_service = ontology_service
        try:
            from brain.config import get_settings

            self.settings = get_settings()
        except Exception:
            self.settings = None

    def build(
        self,
        intent: str,
        constraints: Optional[list[str]] = None,
        preferences: Optional[list[str]] = None,
        memory_context: "MemoryContext | None" = None,
        allowed_actions: Optional[list[str]] = None,
        success_criteria: Optional[list[str]] = None,
        top_k: int = 5,
    ) -> ContextPack:
        # Load local music profile if available
        music_prefs = []
        try:
            from brain.integrations.music.context import load_music_context_preferences

            db_path = self.settings.paths.db_path if self.settings is not None else None
            music_prefs = load_music_context_preferences(db_path)
        except Exception:
            pass

        merged_preferences = _merge_list(
            preferences or [],
            _memory_preferences(memory_context),
        )
        merged_preferences = _merge_list(merged_preferences, music_prefs)
        pack = self._service_pack(
            intent=intent,
            constraints=constraints or [],
            preferences=merged_preferences,
            allowed_actions=allowed_actions or ["suggest", "clarify", "summarize"],
            success_criteria=success_criteria or ["grounded in vault content", "cites sources"],
            top_k=top_k,
        )
        if pack is None:
            pack = self._fallback_pack(
                intent=intent,
                constraints=constraints or [],
                preferences=merged_preferences,
                allowed_actions=allowed_actions or ["suggest", "clarify", "summarize"],
                success_criteria=success_criteria or ["grounded in vault content", "cites sources"],
                top_k=top_k,
            )

        if self.ontology_service is not None:
            try:
                pack.ontology_context = self.ontology_service.schema_prompt_context()
            except Exception:
                pass
        return pack

    def _service_pack(
        self,
        *,
        intent: str,
        constraints: list[str],
        preferences: list[str],
        allowed_actions: list[str],
        success_criteria: list[str],
        top_k: int,
    ) -> ContextPack | None:
        if self.settings is None or not hasattr(self.retriever, "search"):
            return None
        try:
            from brain.context_packs.service import ContextPackService
            from brain.state import EventLog

            service = ContextPackService(
                db_path=self.settings.paths.db_path,
                state_dir=self.settings.paths.state_dir,
                vault_path=self.settings.paths.vault,
                retriever=self.retriever,
                event_log=EventLog(self.settings.paths.db_path),
            )
            pack_v2 = service.build(intent=intent, top_k=top_k, persist=False, include_plan=False)
            return legacy_context_pack_from_v2(
                pack_v2,
                constraints=constraints,
                preferences=preferences,
                allowed_actions=allowed_actions,
                success_criteria=success_criteria,
            )
        except Exception:
            return None

    def _fallback_pack(
        self,
        *,
        intent: str,
        constraints: list[str],
        preferences: list[str],
        allowed_actions: list[str],
        success_criteria: list[str],
        top_k: int,
    ) -> ContextPack:
        facts: list[RelevantFact] = []
        seen: set[str] = set()
        if hasattr(self.retriever, "search"):
            for result in self.retriever.search(intent, top_k=top_k):
                anchor = getattr(result, "anchor", "") or getattr(result, "source_path", "")
                text = getattr(result, "content", "")
                key = f"{anchor}::{text}"
                if not text or key in seen:
                    continue
                seen.add(key)
                facts.append(
                    RelevantFact(
                        content=text,
                        source_anchor=anchor,
                        relevance_score=float(getattr(result, "score", 0.0)),
                    )
                )
        return ContextPack(
            intent=intent,
            constraints=constraints,
            preferences=preferences,
            relevant_facts=facts,
            prior_decisions=[],
            open_loops=[],
            allowed_actions=allowed_actions,
            success_criteria=success_criteria,
        )


def _merge_list(left: list[str], right: list[str]) -> list[str]:
    return list(dict.fromkeys([*left, *right]))


def _memory_preferences(memory_context: "MemoryContext | None") -> list[str]:
    if memory_context is None:
        return []
    prefs: list[str] = []
    for item in memory_context.items:
        memory_type = getattr(item, "memory_type", "")
        category = getattr(item, "category", "")
        content = getattr(item, "content", "")
        if not content:
            continue
        if memory_type == "preference_signal" or category in {"preference", "habit"}:
            prefs.append(str(content))
    return list(dict.fromkeys(prefs))

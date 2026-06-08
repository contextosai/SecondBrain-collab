"""Situation-aware memory: retrieval keyed to the current situation, not just similarity.

Implements the ContextOS article's core innovation — memories carry a
situation_index (purpose / domain / risk_class / operating_window) and the
retriever ranks them by how well they match the current situation, so the same
query surfaces different memories in routine vs incident vs offboarding contexts.
"""

from __future__ import annotations

import pytest

from brain.config import Settings
from brain.memory import LongTermMemory, MemoryRetriever, content_hash
from brain.memory.models import (
    infer_situation_from_text,
    infer_situation_index,
    normalize_situation,
    situation_match,
)
from brain.memory.policy import MemoryPolicy
from tests.memory.helpers import memory_store


class TestSituationMatch:
    def test_neutral_when_no_current_situation(self):
        assert situation_match({"operating_window": "routine"}, {}) == 0.5

    def test_neutral_when_memory_unsituated(self):
        assert situation_match({}, {"operating_window": "incident"}) == 0.5

    def test_full_agreement_is_one(self):
        assert (
            situation_match(
                {"domain": "access", "operating_window": "incident"},
                {"operating_window": "incident"},
            )
            == 1.0
        )

    def test_full_conflict_is_zero(self):
        assert (
            situation_match({"operating_window": "routine"}, {"operating_window": "incident"})
            == 0.0
        )

    def test_mixed_match_and_conflict_averages(self):
        # domain agrees (+1), window conflicts (-1) over 2 considered → 0.5
        assert (
            situation_match(
                {"domain": "access", "operating_window": "routine"},
                {"domain": "access", "operating_window": "incident"},
            )
            == 0.5
        )

    def test_unknown_facet_on_memory_is_ignored(self):
        # current asks about window; memory only knows domain → no overlap → neutral
        assert situation_match({"domain": "access"}, {"operating_window": "incident"}) == 0.5

    def test_case_and_whitespace_insensitive(self):
        assert (
            situation_match({"Operating_Window": " Incident "}, {"operating_window": "incident"})
            == 1.0
        )

    def test_normalize_drops_empties(self):
        assert normalize_situation({"a": "X", "b": "", "c": None, "": "z"}) == {"a": "x"}

    def test_infer_baseline_uses_category_as_domain(self):
        assert infer_situation_index(category="Access") == {"domain": "access"}
        assert infer_situation_index(category="") == {}


class TestLexicalSituationInference:
    def test_incident_signals(self):
        for text in ["we have a SEV-1 outage", "grant break-glass access", "the incident is open"]:
            assert infer_situation_from_text(text) == {"operating_window": "incident"}

    def test_offboarding_signals(self):
        assert infer_situation_from_text("offboarding the departing employee") == {
            "operating_window": "offboarding"
        }

    def test_audit_signals(self):
        assert infer_situation_from_text("quarterly access review") == {"operating_window": "audit"}

    def test_ordinary_text_is_neutral(self):
        assert infer_situation_from_text("what did we decide about the logo color") == {}
        assert infer_situation_from_text("") == {}

    def test_content_baseline_merges_operating_window(self):
        # category → domain, content lexical signal → operating_window
        sit = infer_situation_index(category="access", content="during a sev-1 incident")
        assert sit == {"domain": "access", "operating_window": "incident"}


@pytest.mark.slow
class TestSituationStorage:
    def test_explicit_situation_persists(self, test_env):
        _ = test_env
        store = memory_store()
        mem = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="access",
                content="break-glass grant",
                content_hash=content_hash("break-glass grant"),
                situation_index={"operating_window": "incident"},
            )
        )
        assert store.ltm_get(mem.memory_id).situation_index == {"operating_window": "incident"}

    def test_baseline_situation_inferred_from_category(self, test_env):
        _ = test_env
        store = memory_store()
        mem = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="project",
                content="unsituated note",
                content_hash=content_hash("unsituated note"),
            )
        )
        # No explicit situation → baseline domain == category.
        assert store.ltm_get(mem.memory_id).situation_index == {"domain": "project"}

    def test_situation_index_is_editable(self, test_env):
        _ = test_env
        store = memory_store()
        mem = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="access",
                content="grant",
                content_hash=content_hash("grant"),
            )
        )
        updated = store.ltm_edit(mem.memory_id, situation_index={"operating_window": "offboarding"})
        assert updated.situation_index == {"operating_window": "offboarding"}


@pytest.mark.slow
class TestSituationRanking:
    def _retriever(self, store):
        return MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=400,
            topk_semantic=10,
            topk_fts=10,
        )

    def _add(self, store, content: str, situation: dict[str, str]) -> LongTermMemory:
        return store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="access",
                content=content,
                content_hash=content_hash(content),
                importance=0.4,
                situation_index=situation,
            )
        )

    def test_matching_situation_outranks_conflicting(self, test_env):
        _ = test_env
        store = memory_store()
        incident = self._add(store, "grant alpha beta one", {"operating_window": "incident"})
        routine = self._add(store, "grant alpha beta two", {"operating_window": "routine"})
        ctx = self._retriever(store).retrieve_for_context(
            "grant alpha beta",
            session_id="s_inc",
            top_k=2,
            situation={"operating_window": "incident"},
        )
        ids = [m.memory_id for m in ctx.items if hasattr(m, "memory_id")]
        assert ids.index(incident.memory_id) < ids.index(routine.memory_id)

    def test_same_query_flips_with_situation(self, test_env):
        _ = test_env
        store = memory_store()
        incident = self._add(store, "grant alpha beta one", {"operating_window": "incident"})
        routine = self._add(store, "grant alpha beta two", {"operating_window": "routine"})
        # Flip the situation → the routine memory should now lead.
        ctx = self._retriever(store).retrieve_for_context(
            "grant alpha beta",
            session_id="s_rout",
            top_k=2,
            situation={"operating_window": "routine"},
        )
        ids = [m.memory_id for m in ctx.items if hasattr(m, "memory_id")]
        assert ids.index(routine.memory_id) < ids.index(incident.memory_id)

    def test_symmetric_lexical_inference_end_to_end(self, test_env):
        """Content flags the window at capture; the query flags it at retrieval — they match."""
        _ = test_env
        store = memory_store()
        # No explicit situation: operating_window is inferred from content lexically.
        incident = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="access",
                content="During a sev-1 incident, break-glass grants need VP approval. alpha beta",
                content_hash=content_hash("inc-content"),
                importance=0.4,
            )
        )
        store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="access",
                content="Routine read access is auto-approved for the team. alpha beta",
                content_hash=content_hash("rout-content"),
                importance=0.4,
            )
        )
        assert incident.situation_index.get("operating_window") == "incident"
        situation = infer_situation_from_text("we hit a sev-1 incident — access alpha beta")
        ctx = self._retriever(store).retrieve_for_context(
            "access alpha beta", session_id="s_sym", top_k=2, situation=situation
        )
        ids = [m.memory_id for m in ctx.items if hasattr(m, "memory_id")]
        assert ids and ids[0] == incident.memory_id

    def test_no_situation_is_neutral(self, test_env):
        _ = test_env
        store = memory_store()
        self._add(store, "grant alpha beta one", {"operating_window": "incident"})
        self._add(store, "grant alpha beta two", {"operating_window": "routine"})
        ctx = self._retriever(store).retrieve_for_context(
            "grant alpha beta", session_id="s_none", top_k=5
        )
        scored = ctx.debug["scored"]
        assert scored
        # Every candidate is neutral and contributes zero situational adjustment.
        assert all(row["situation_match"] == 0.5 for row in scored)
        assert all(row["situation_adjustment"] == 0.0 for row in scored)

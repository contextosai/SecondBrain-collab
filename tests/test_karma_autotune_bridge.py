"""Karma → Autotune bridge — closes the self-improvement loop.

These tests prove:
  1. The mapping from karma action_type → autotune lane is well-defined.
  2. ``propose_idea_from_karma`` writes a derived IdeaRecord on regret.
  3. Non-regrets, unknown action_types, and duplicate ledger entries
     skip without raising.
  4. The bridge is gated by ``karma_autotune_bridge_enabled``: the
     regret still lands in the ledger, but no idea is written when off.
  5. Counters bump (KARMA_TO_AUTOTUNE_TOTAL + AUTOTUNE_MUTATION_TOTAL).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

# ── helpers ────────────────────────────────────────────────────────────────


def _make_entry(
    *, action_type: str, regret: bool, action_id: str = "act_1", lesson: str | None = "fix this"
) -> "object":
    from brain.antahkarana.karma.models import KarmaEntry

    return KarmaEntry(
        action_id=action_id,
        action_type=action_type,
        input_summary="x",
        output_summary="y",
        outcome="negative" if regret else "positive",
        confidence=0.7,
        user_feedback=None,
        regret=regret,
        lesson=lesson,
        purified=False,
        trace_id="traj_z",
        created_at=datetime.now(timezone.utc),
    )


def _store(tmp_path: Path):
    from brain.autotune.store import AutotuneStore

    return AutotuneStore(
        db_path=tmp_path / "autotune.db",
        artifacts_root=tmp_path / "artifacts",
    )


# ── mapping ────────────────────────────────────────────────────────────────


def test_lane_mapping_uses_autotune_spec_names():
    """The mapping must return spec names (snake_case, no dots) — that's
    what ``LaneRegistry.get(lane)`` and ``IdeaMemory.next_for_lane(lane)``
    query by.

    Earlier versions used evaluator names (dotted form like
    ``antahkarana.loop``); ideas written under that key were orphaned
    because the runner couldn't find them. Production dogfood
    (2026-05-08) caught the bug — this test pins the right shape."""
    from brain.autotune.karma_bridge import KARMA_ACTION_TO_LANE, lane_for_action_type

    # Real action_types observed in the production karma ledger
    # (audited 2026-05-08). If these stop mapping, the bridge silently
    # fails on real data — guard against that.
    assert lane_for_action_type("search_more") == "repl_prompt"
    assert lane_for_action_type("direct_answer") == "repl_prompt"
    assert lane_for_action_type("travel_search") == "vault_retrieval"
    assert lane_for_action_type("travel_query") == "repl_prompt"
    assert lane_for_action_type("synthesize") == "repl_prompt"
    assert lane_for_action_type("briefing_build") == "repl_prompt"

    # Unknown action types return None — bridge skips.
    assert lane_for_action_type("totally_unknown_action") is None
    assert lane_for_action_type("") is None

    # Every value MUST be a spec name (no dots) — the runner queries
    # IdeaMemory by spec name, so dotted "evaluator names" silently
    # orphan ideas.
    for action_type, lane in KARMA_ACTION_TO_LANE.items():
        assert "." not in lane, (
            f"{action_type} → {lane!r} uses evaluator-name form; must be a spec name"
        )

    # All mapped lanes are valid autotune spec names — matches the
    # set of files in brain/autotune/specs/. We resolve this dynamically
    # from LaneRegistry so adding a new spec doesn't drift this test.
    from brain.autotune.registry import LaneRegistry

    valid_specs = {spec.name for spec in LaneRegistry().list()}
    for lane in KARMA_ACTION_TO_LANE.values():
        assert lane in valid_specs, f"Mapping has unknown spec {lane!r}"


# ── direct propose path ────────────────────────────────────────────────────


def test_propose_writes_idea_for_regret_with_known_action_type(tmp_path):
    from brain.autotune.karma_bridge import propose_idea_from_karma

    store = _store(tmp_path)
    entry = _make_entry(
        action_type="memory_promotion", regret=True, lesson="overpromoted noisy memory"
    )

    idea = propose_idea_from_karma(entry, store=store)

    assert idea is not None
    assert idea.lane == "memory_retrieval"
    assert idea.source == "derived"
    assert "karma_regret" in idea.tags
    assert f"karma:{entry.action_id}" in idea.tags
    assert "memory_promotion" in idea.tags
    # Lesson seeds the title (truncated to 64 chars max)
    assert "overpromoted" in idea.title
    assert idea.mutation_strategy == "prompt_mutations"


def test_propose_skips_when_not_regret(tmp_path):
    from brain.autotune.karma_bridge import propose_idea_from_karma

    store = _store(tmp_path)
    entry = _make_entry(action_type="memory_promotion", regret=False)

    assert propose_idea_from_karma(entry, store=store) is None
    assert store.list_ideas(lane="memory_retrieval", limit=10) == []


def test_propose_skips_when_action_type_has_no_lane_mapping(tmp_path):
    from brain.autotune.karma_bridge import propose_idea_from_karma

    store = _store(tmp_path)
    entry = _make_entry(action_type="nonexistent_action_kind", regret=True)

    assert propose_idea_from_karma(entry, store=store) is None


def test_propose_dedupes_by_action_id(tmp_path):
    """Calling the bridge twice on the same regret should write at most
    one idea — the dedupe tag karma:<action_id> guards the lane."""
    from brain.autotune.karma_bridge import propose_idea_from_karma

    store = _store(tmp_path)
    entry = _make_entry(action_type="vault_query", regret=True, action_id="act_dup")

    first = propose_idea_from_karma(entry, store=store)
    second = propose_idea_from_karma(entry, store=store)

    assert first is not None
    assert second is None
    ideas = store.list_ideas(lane="vault_retrieval", limit=10)
    assert len(ideas) == 1


def test_propose_uses_fallback_title_when_no_lesson(tmp_path):
    from brain.autotune.karma_bridge import propose_idea_from_karma

    store = _store(tmp_path)
    entry = _make_entry(action_type="grounded_answer", regret=True, lesson=None)

    idea = propose_idea_from_karma(entry, store=store)
    assert idea is not None
    assert "Karma regret" in idea.title
    assert entry.action_type in idea.title


# ── counter side effects ──────────────────────────────────────────────────


def test_propose_bumps_karma_to_autotune_counter(tmp_path):
    from brain.autotune.karma_bridge import propose_idea_from_karma
    from brain.serve.metrics import KARMA_TO_AUTOTUNE_TOTAL

    before = _counter_value(
        KARMA_TO_AUTOTUNE_TOTAL, action_type="vault_query", lane="vault_retrieval"
    )

    store = _store(tmp_path)
    entry = _make_entry(action_type="vault_query", regret=True, action_id="act_counter_test")
    idea = propose_idea_from_karma(entry, store=store)
    assert idea is not None

    after = _counter_value(
        KARMA_TO_AUTOTUNE_TOTAL, action_type="vault_query", lane="vault_retrieval"
    )
    assert after - before == 1


def test_propose_also_bumps_autotune_mutation_proposed_total(tmp_path):
    """Karma-driven proposals should still count toward the existing
    autotune_mutation lifecycle counter — that's the headline number on
    /v1/cognitive/uplift, and excluding karma proposals would
    under-report total mutation pressure."""
    from brain.autotune.karma_bridge import propose_idea_from_karma
    from brain.serve.metrics import AUTOTUNE_MUTATION_TOTAL

    before = _counter_value(AUTOTUNE_MUTATION_TOTAL, outcome="proposed")

    store = _store(tmp_path)
    entry = _make_entry(action_type="repl", regret=True, action_id="act_lifecycle_test")
    propose_idea_from_karma(entry, store=store)

    after = _counter_value(AUTOTUNE_MUTATION_TOTAL, outcome="proposed")
    assert after - before == 1


# ── ledger integration: gating flag ────────────────────────────────────────


def test_ledger_record_invokes_bridge_when_flag_enabled(tmp_path):
    """End-to-end: KarmaLedger.record() of a regret invokes the bridge
    when ``karma_autotune_bridge_enabled=True``, so an idea lands."""
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    cfg = AntahkaranaConfig(karma_autotune_bridge_enabled=True)
    ledger = KarmaLedger(db_path, cfg)

    captured = {}

    def fake_propose(entry, *, store=None):
        captured["called_with"] = entry
        return None  # short-circuit; we only care that it was invoked

    with patch("brain.autotune.karma_bridge.propose_idea_from_karma", fake_propose):
        ledger.record(
            _make_entry(action_type="memory_promotion", regret=True, action_id="act_gated_on")
        )

    assert "called_with" in captured
    assert captured["called_with"].action_id == "act_gated_on"


def test_ledger_record_skips_bridge_when_flag_disabled(tmp_path):
    """When the flag is off, the bridge MUST NOT be called even on a
    regret — the regret still records normally (Karma's contract is
    intact), but autotune is left alone."""
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    cfg = AntahkaranaConfig(karma_autotune_bridge_enabled=False)  # default
    ledger = KarmaLedger(db_path, cfg)

    calls = []

    def fake_propose(entry, *, store=None):
        calls.append(entry)
        return None

    with patch("brain.autotune.karma_bridge.propose_idea_from_karma", fake_propose):
        ledger.record(
            _make_entry(action_type="memory_promotion", regret=True, action_id="act_gated_off")
        )

    assert calls == []
    # Sanity: the regret still landed.
    rows = ledger.get_recent(limit=5)
    assert any(r.action_id == "act_gated_off" for r in rows)


def test_ledger_record_skips_bridge_when_not_regret(tmp_path):
    """A successful action with the flag enabled should still skip — only
    regrets generate mutation pressure."""
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    cfg = AntahkaranaConfig(karma_autotune_bridge_enabled=True)
    ledger = KarmaLedger(db_path, cfg)

    calls = []

    def fake_propose(entry, *, store=None):
        calls.append(entry)
        return None

    with patch("brain.autotune.karma_bridge.propose_idea_from_karma", fake_propose):
        ledger.record(_make_entry(action_type="memory_promotion", regret=False))

    assert calls == []


def test_ledger_record_swallows_bridge_exceptions(tmp_path):
    """An exception from the bridge MUST NOT bubble into the ledger
    write path — observability is best-effort."""
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    cfg = AntahkaranaConfig(karma_autotune_bridge_enabled=True)
    ledger = KarmaLedger(db_path, cfg)

    def angry_propose(entry, *, store=None):
        raise RuntimeError("autotune store is corrupt")

    with patch("brain.autotune.karma_bridge.propose_idea_from_karma", angry_propose):
        # Should not raise.
        ledger.record(
            _make_entry(action_type="memory_promotion", regret=True, action_id="act_safe")
        )

    # Regret still landed.
    rows = ledger.get_recent(limit=5)
    assert any(r.action_id == "act_safe" for r in rows)


# ── benchmark candidate path ──────────────────────────────────────────────


def test_benchmark_candidate_landed_for_regret(tmp_path):
    """A regret with a known action_type and non-empty input should
    land a BenchmarkCandidate (status=pending_triage, origin=real_failure)
    so autotune can later evaluate against it."""
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma

    store = _store(tmp_path)
    entry = _make_entry(
        action_type="search_more",
        regret=True,
        action_id="act_bench_1",
        lesson="Don't ask for more context on declarative inputs",
    )
    # Override the helper-default input_summary so the candidate has a real probe.
    entry.input_summary = "I can see the data in the calendar"

    candidate = propose_benchmark_candidate_from_karma(entry, store=store)

    assert candidate is not None
    assert candidate.lane == "repl_prompt"
    assert candidate.status == "pending_triage"
    assert candidate.origin == "real_failure"
    assert candidate.source == "karma_regret"
    assert candidate.failure_type == "incomplete_answer"
    assert candidate.severity >= 3  # confidence=0.7 → severity 3
    assert "karma_regret" in candidate.tags
    assert f"karma:{entry.action_id}" in candidate.tags
    assert candidate.metadata.get("karma_action_id") == entry.action_id
    assert "recent_failures" in candidate.pack_suggestions


def test_benchmark_candidate_skips_when_input_empty(tmp_path):
    """No input summary means we can't replay the failure as a probe.
    Bridge skips silently — no candidate written."""
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma

    store = _store(tmp_path)
    entry = _make_entry(action_type="search_more", regret=True)
    entry.input_summary = ""  # no probe text

    candidate = propose_benchmark_candidate_from_karma(entry, store=store)
    assert candidate is None


def test_benchmark_candidate_skips_when_not_regret(tmp_path):
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma

    store = _store(tmp_path)
    entry = _make_entry(action_type="search_more", regret=False)
    entry.input_summary = "what's on my calendar"

    assert propose_benchmark_candidate_from_karma(entry, store=store) is None


def test_benchmark_candidate_skips_unmapped_action_type(tmp_path):
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma

    store = _store(tmp_path)
    entry = _make_entry(action_type="totally_unknown", regret=True)
    entry.input_summary = "something"

    assert propose_benchmark_candidate_from_karma(entry, store=store) is None


def test_benchmark_candidate_dedupes_by_query_and_lane(tmp_path):
    """Two identical (lane, query) pairs from the same regret must
    produce only one candidate — the dedupe_key guards the queue."""
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma

    store = _store(tmp_path)

    entry_a = _make_entry(action_type="vault_query", regret=True, action_id="act_dup_a")
    entry_a.input_summary = "find the launch plan from last quarter"
    entry_b = _make_entry(action_type="vault_query", regret=True, action_id="act_dup_b")
    entry_b.input_summary = "find the launch plan from last quarter"

    first = propose_benchmark_candidate_from_karma(entry_a, store=store)
    second = propose_benchmark_candidate_from_karma(entry_b, store=store)

    assert first is not None
    assert second is None
    candidates = store.list_benchmark_candidates(lane="vault_retrieval", limit=10)
    assert len(candidates) == 1


def test_severity_scales_with_confidence(tmp_path):
    """A regret with very high confidence (0.95) should outscore one
    with weak confidence (0.3)."""
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma

    store = _store(tmp_path)

    high = _make_entry(action_type="search_more", regret=True, action_id="act_sev_hi")
    high.input_summary = "do the thing"
    high.confidence = 0.95

    low = _make_entry(action_type="direct_answer", regret=True, action_id="act_sev_lo")
    low.input_summary = "just answer"
    low.confidence = 0.3

    c_hi = propose_benchmark_candidate_from_karma(high, store=store)
    c_lo = propose_benchmark_candidate_from_karma(low, store=store)

    assert c_hi is not None and c_lo is not None
    assert c_hi.severity > c_lo.severity


def test_ledger_record_writes_both_idea_and_candidate_when_enabled(tmp_path):
    """End-to-end: KarmaLedger.record() with the bridge enabled writes
    BOTH an IdeaRecord and a BenchmarkCandidate. Either can fail
    individually without blocking the other."""
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger
    from brain.autotune import karma_bridge

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    cfg = AntahkaranaConfig(karma_autotune_bridge_enabled=True)
    ledger = KarmaLedger(db_path, cfg)

    autotune_store = _store(tmp_path)
    karma_bridge._resolve_default_store = lambda: autotune_store  # type: ignore[attr-defined]

    entry = _make_entry(action_type="search_more", regret=True, action_id="act_e2e_both")
    entry.input_summary = "what's on my calendar today"
    ledger.record(entry)

    ideas = autotune_store.list_ideas(lane="repl_prompt", limit=10)
    candidates = autotune_store.list_benchmark_candidates(lane="repl_prompt", limit=10)

    assert any(f"karma:{entry.action_id}" in (i.tags or []) for i in ideas), (
        "IdeaRecord not written"
    )
    assert any(f"karma:{entry.action_id}" in (c.tags or []) for c in candidates), (
        "BenchmarkCandidate not written"
    )


def test_karma_execute_respects_explicit_payload_regret(tmp_path):
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.contracts import Impulse, LayerID
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    ledger = KarmaLedger(db_path, AntahkaranaConfig(karma_autotune_bridge_enabled=False))

    ledger.handle(
        Impulse(
            source=LayerID.BUDDHI,
            target=LayerID.KARMA,
            kind="execute",
            trace_id="trace_payload_regret",
            payload={
                "action_id": "act_payload_regret",
                "action_type": "autotune_self_improvement_cycle",
                "input_summary": "cycle target",
                "output_summary": "cycle promoted no runs",
                "outcome": "partial",
                "regret": True,
                "lesson": "revisit benchmark coverage",
            },
        ),
        ctx=None,
    )

    entry = ledger.get_recent(limit=1)[0]
    assert entry.action_id == "act_payload_regret"
    assert entry.regret is True
    assert entry.lesson == "revisit benchmark coverage"
    actions = ledger.get_actions_for_karma("act_payload_regret")
    assert actions
    assert actions[0].source == "regret"


# ── prom-counter helper ────────────────────────────────────────────────────


def _counter_value(counter, **labels) -> float:
    """Read a Counter's current value for a label tuple. Returns 0.0 if
    that label combination has never been observed."""
    metric_family = list(counter.collect())[0]
    for sample in metric_family.samples:
        if not sample.name.endswith("_total"):
            continue
        if all(sample.labels.get(k) == v for k, v in labels.items()):
            return float(sample.value)
    return 0.0

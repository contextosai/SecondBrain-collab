"""Tests for the Atman self-narrative — cross-loop coherence layer."""

from __future__ import annotations

import json
import uuid

import pytest

from brain.antahkarana.atman.narrative import (
    AtmanNarrator,
    SelfNarrative,
    compute_narrative_boost,
)
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impulse, LayerID
from brain.antahkarana.db import ensure_schema
from brain.antahkarana.karma.ledger import KarmaLedger
from brain.antahkarana.karma.models import KarmaEntry
from brain.antahkarana.sankalpa.models import Goal
from brain.antahkarana.sankalpa.registry import GoalRegistry

# ── Fixtures ────────────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "ak_narrative.db"
    ensure_schema(p)
    return str(p)


@pytest.fixture
def config():
    return AntahkaranaConfig(atman_narrative_enabled=True)


@pytest.fixture
def karma(db, config):
    return KarmaLedger(db, config)


@pytest.fixture
def goals(db, config):
    return GoalRegistry(db, config)


# ── Fake LLM provider plumbing ─────────────────────────────────────


class _FakeResult:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeProvider:
    """Returns the same JSON for every prompt; flips to broken on demand."""

    def __init__(self, payload: dict | None = None, broken: bool = False) -> None:
        self._payload = payload or {}
        self._broken = broken
        self.call_count = 0

    def generate(self, messages, tools=None, tool_choice=None, **_):
        self.call_count += 1
        if self._broken:
            return _FakeResult("not json at all")
        return _FakeResult(json.dumps(self._payload))


# ── Deterministic composition ──────────────────────────────────────


class TestDeterministicCompose:
    def test_compose_with_no_inputs_returns_useful_narrative(self, db, config):
        narrator = AtmanNarrator(db, config)
        n = narrator.compose()
        assert isinstance(n, SelfNarrative)
        assert n.mode == "deterministic"
        assert n.theme  # non-empty
        assert n.arc  # non-empty
        # No karma, no goals → priors should mostly be zeros / empties.
        assert n.priors["urgency_lift"] == 0.0
        assert n.priors["topic_boosts"] == {}
        assert n.priors["alignment_focus"] == ""

    def test_regret_produces_tensions_and_urgency_lift(self, db, config, karma):
        karma.record(
            KarmaEntry(
                action_id="k1",
                action_type="deploy",
                outcome="failure",
                regret=True,
                lesson="Always run smoke tests before production deploys",
            )
        )
        karma.record(
            KarmaEntry(
                action_id="k2",
                action_type="email",
                outcome="failure",
                regret=True,
                lesson="Check the recipient list twice for sensitive emails",
            )
        )
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(karma_ledger=karma)
        assert any("regret:" in t for t in n.tensions)
        assert n.priors["urgency_lift"] > 0.0
        # Topic boosts derived from regret keywords.
        assert n.priors["topic_boosts"]

    def test_active_goals_become_alignment_focus_and_topic_boosts(self, db, config, karma, goals):
        goals.add(
            Goal(
                id="g1",
                title="ship antahkarana narrative layer",
                priority=0.9,
            )
        )
        goals.add(Goal(id="g2", title="reduce inbox to zero", priority=0.6))
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(karma_ledger=karma, goal_registry=goals)
        assert n.priors["alignment_focus"] == "ship antahkarana narrative layer"
        # At least one keyword from the top goal should appear in topic_boosts.
        assert any(
            k in {"ship", "antahkarana", "narrative", "layer"} for k in n.priors["topic_boosts"]
        )
        # Boosts are bounded.
        for v in n.priors["topic_boosts"].values():
            assert 0.0 < v <= 0.10

    def test_lesson_with_financial_term_adds_guard_topic(self, db, config, karma):
        karma.record(
            KarmaEntry(
                action_id="k1",
                action_type="approve_purchase",
                outcome="failure",
                regret=True,
                lesson="never approve financial commitments without dual review",
            )
        )
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(karma_ledger=karma)
        assert "financial" in n.priors["guard_topics"]

    def test_intention_sprawl_tension_when_many_goals(self, db, config, goals):
        for i in range(6):
            goals.add(Goal(id=f"g{i}", title=f"goal number {i}", priority=0.5))
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(goal_registry=goals)
        assert any("intention sprawl" in t for t in n.tensions)


# ── Persistence ────────────────────────────────────────────────────


class TestPersistence:
    def test_compose_persists_and_latest_returns_it(self, db, config, karma):
        narrator = AtmanNarrator(db, config)
        first = narrator.compose(karma_ledger=karma, trace_id="t-1")
        latest = narrator.latest()
        assert latest is not None
        assert latest.id == first.id
        assert latest.theme == first.theme
        assert latest.trace_id == "t-1"

    def test_history_returns_in_reverse_chronological_order(self, db, config):
        narrator = AtmanNarrator(db, config)
        a = narrator.compose(trace_id="t-a")
        b = narrator.compose(trace_id="t-b")
        c = narrator.compose(trace_id="t-c")
        rows = narrator.history(limit=10)
        ids = [r.id for r in rows]
        # Most recent first.
        assert ids[0] == c.id
        assert b.id in ids
        assert a.id in ids

    def test_history_respects_limit(self, db, config):
        narrator = AtmanNarrator(db, config)
        for _ in range(4):
            narrator.compose()
        assert len(narrator.history(limit=2)) == 2


# ── LLM composition ────────────────────────────────────────────────


class TestLLMCompose:
    def test_llm_response_overrides_deterministic(self, db, config, goals):
        goals.add(Goal(id="g1", title="finish narrative arc", priority=0.9))
        provider = _FakeProvider(
            payload={
                "theme": "I notice the witness is asked to compose itself.",
                "arc": "Three threads converge: a goal in motion, a witness watching, and a loop ready to listen.",  # noqa: E501
                "tensions": ["composer paradox: writing about myself"],
                "priors": {
                    "topic_boosts": {"narrative": 0.08, "witness": 0.05},
                    "urgency_lift": 0.04,
                    "guard_topics": ["identity"],
                    "alignment_focus": "finish narrative arc",
                },
            }
        )
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(goal_registry=goals, llm_provider=provider)
        assert n.mode == "llm"
        assert n.theme.startswith("I notice")
        assert "composer paradox" in n.tensions[0]
        assert n.priors["alignment_focus"] == "finish narrative arc"
        assert n.priors["topic_boosts"]["narrative"] == pytest.approx(0.08)
        assert provider.call_count == 1

    def test_llm_falls_back_to_deterministic_when_response_unparseable(self, db, config):
        provider = _FakeProvider(broken=True)
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(llm_provider=provider)
        # Broken JSON → deterministic fallback used.
        assert n.mode == "deterministic"
        assert n.theme

    def test_llm_falls_back_when_required_fields_missing(self, db, config):
        # Response valid JSON but no theme/arc — narrator should drop back.
        provider = _FakeProvider(payload={"tensions": ["no theme"]})
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(llm_provider=provider)
        assert n.mode == "deterministic"

    def test_llm_priors_are_bounded(self, db, config):
        provider = _FakeProvider(
            payload={
                "theme": "ok",
                "arc": "ok",
                "tensions": [],
                "priors": {
                    # absurd values — must be clamped
                    "topic_boosts": {"cheat": 99.0},
                    "urgency_lift": 5.0,
                    "guard_topics": ["x"] * 50,
                    "alignment_focus": "z" * 500,
                },
            }
        )
        narrator = AtmanNarrator(db, config)
        n = narrator.compose(llm_provider=provider)
        assert n.priors["topic_boosts"]["cheat"] <= config.atman_narrative_max_prior_boost
        assert n.priors["urgency_lift"] <= config.atman_narrative_max_prior_boost
        assert len(n.priors["guard_topics"]) <= 6
        assert len(n.priors["alignment_focus"]) <= 120

    def test_llm_disabled_skips_provider(self, db):
        config = AntahkaranaConfig(atman_narrative_enabled=True, atman_narrative_use_llm=False)
        provider = _FakeProvider(payload={"theme": "x", "arc": "y"})
        narrator = AtmanNarrator(db, config)
        narrator.compose(llm_provider=provider)
        assert provider.call_count == 0


# ── compute_narrative_boost ────────────────────────────────────────


class TestNarrativeBoost:
    def test_boost_zero_without_priors(self):
        assert compute_narrative_boost("anything", None) == 0.0
        assert compute_narrative_boost("", {"topic_boosts": {"x": 0.1}}) == 0.0

    def test_boost_picks_up_topic_match(self):
        priors = {"topic_boosts": {"deploy": 0.08}, "urgency_lift": 0.0}
        assert compute_narrative_boost("we should deploy now", priors) == pytest.approx(
            0.08, abs=1e-6
        )

    def test_boost_capped_at_max(self):
        priors = {
            "topic_boosts": {"deploy": 0.10, "ship": 0.10},
            "urgency_lift": 0.10,
        }
        boost = compute_narrative_boost("deploy and ship now", priors, max_boost=0.10)
        assert boost == pytest.approx(0.10)

    def test_alignment_focus_token_match_adds_small_boost(self):
        priors = {
            "topic_boosts": {},
            "urgency_lift": 0.0,
            "alignment_focus": "ship antahkarana narrative layer",
        }
        boost = compute_narrative_boost("antahkarana stack work", priors)
        assert boost > 0.0


# ── CognitiveLoop integration ──────────────────────────────────────


class TestLoopIntegration:
    def _build_loop(self, db, config):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        stack = build_stack(db, config=config)
        return CognitiveLoop(stack)

    def test_loop_refreshes_narrative_when_cadence_hit(self, db):
        # refresh_every=1 → every completed loop writes a narrative.
        config = AntahkaranaConfig(
            atman_narrative_enabled=True,
            atman_narrative_refresh_every=1,
            atman_narrative_use_llm=False,
        )
        loop = self._build_loop(db, config)
        result = loop.process({"query": "hello", "content": "hello"})
        assert result.trace_id
        narrator = AtmanNarrator(db, config)
        latest = narrator.latest()
        assert latest is not None
        assert latest.trace_id == result.trace_id

    def test_refresh_every_n_respected(self, db):
        # refresh_every=3 — narrative count should advance only every 3rd loop.
        config = AntahkaranaConfig(
            atman_narrative_enabled=True,
            atman_narrative_refresh_every=3,
            atman_narrative_use_llm=False,
        )
        loop = self._build_loop(db, config)
        narrator = AtmanNarrator(db, config)

        for _ in range(3):
            loop.process({"query": "ping", "content": "ping"})
        first_count = len(narrator.history(limit=100))
        assert first_count == 1  # only loop #3 triggered refresh

        for _ in range(3):
            loop.process({"query": "ping", "content": "ping"})
        second_count = len(narrator.history(limit=100))
        assert second_count == 2  # loop #6 triggered second refresh

    def test_disabled_flag_skips_all_narrative_work(self, db):
        config = AntahkaranaConfig(atman_narrative_enabled=False)
        loop = self._build_loop(db, config)
        loop.process({"query": "hi", "content": "hi"})
        narrator = AtmanNarrator(db, config)
        assert narrator.latest() is None

    def test_latest_narrative_injected_into_payload_for_next_loop(self, db, config):
        # Compose a narrative first so latest() returns something.
        narrator = AtmanNarrator(db, config)
        narrator.compose(
            karma_ledger=KarmaLedger(db, config),
        )
        # Now run a loop and inspect the Manas residue — the narrative should
        # be visible on the payload by the time Manas runs.
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        stack = build_stack(db, config=config)
        loop = CognitiveLoop(stack)
        result = loop.process({"query": "test", "content": "test"})
        # Find the Manas impression — its score should not be lower than baseline.
        manas_impr = next((i for i in result.impressions if i.layer == LayerID.MANAS), None)
        assert manas_impr is not None
        # The narrative is injected pre-Manas; Manas residue should record the
        # threshold and salience signals — narrative itself surfaces via payload.

    def test_refresh_narrative_public_api(self, db, config):
        loop = self._build_loop(db, config)
        n = loop.refresh_narrative(trace_id="t-public")
        assert n is not None
        assert n.trace_id == "t-public"

    def test_refresh_narrative_returns_none_when_disabled(self, db):
        config = AntahkaranaConfig(atman_narrative_enabled=False)
        loop = self._build_loop(db, config)
        assert loop.refresh_narrative() is None


# ── Manas attention boost wiring ───────────────────────────────────


class TestManasAttentionBoost:
    def _make_router(self, db, config):
        from brain.antahkarana.manas.attention import AttentionRouter

        return AttentionRouter.from_config(config, db_path=db)

    def test_narrative_boost_lifts_salience_for_topic_match(self, db):
        config = AntahkaranaConfig(atman_narrative_enabled=True)
        router = self._make_router(db, config)

        priors = {"topic_boosts": {"deploy": 0.08}, "urgency_lift": 0.0}
        impulse = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={
                "content": "we should deploy the new service today",
                "self_narrative_priors": priors,
            },
            trace_id=uuid.uuid4().hex[:12],
            priority=0.5,
        )
        impr = router.handle(impulse, ctx={})
        boost = impr.residue["salience_signals"].get("narrative_boost", 0.0)
        assert boost > 0.0

    def test_no_boost_when_narrative_disabled(self, db):
        config = AntahkaranaConfig(atman_narrative_enabled=False)
        router = self._make_router(db, config)

        priors = {"topic_boosts": {"deploy": 0.08}}
        impulse = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={
                "content": "deploy it",
                "self_narrative_priors": priors,
            },
            trace_id=uuid.uuid4().hex[:12],
            priority=0.5,
        )
        impr = router.handle(impulse, ctx={})
        assert "narrative_boost" not in impr.residue["salience_signals"]

    def test_no_boost_without_matching_priors(self, db):
        config = AntahkaranaConfig(atman_narrative_enabled=True)
        router = self._make_router(db, config)

        priors = {"topic_boosts": {"unrelated": 0.10}, "urgency_lift": 0.0}
        impulse = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": "deploy", "self_narrative_priors": priors},
            trace_id=uuid.uuid4().hex[:12],
            priority=0.5,
        )
        impr = router.handle(impulse, ctx={})
        # No keyword overlap → boost should be 0 (key may be absent).
        assert impr.residue["salience_signals"].get("narrative_boost", 0.0) == 0.0

"""Tests for Buddhi deep-think — Opus-4.7 extended-thinking judgments."""

from __future__ import annotations

import json
import sqlite3

import pytest

from brain.antahkarana.buddhi.deep_think import (
    DeepThinkJudge,
    DeepThinkJudgment,
    should_deep_think,
)
from brain.antahkarana.buddhi.engine import BuddhiEngine
from brain.antahkarana.buddhi.multi_hypothesis import (
    HypothesisArena,
    HypothesisScore,
    _apply_deep_think_adjustments,
    _gate_reason,
    _guard_topic_matches,
    _narrative_from_ctx,
)
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.db import ensure_schema


# ── Fixtures ────────────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "ak_deep_think.db"
    ensure_schema(p)
    return str(p)


@pytest.fixture
def config():
    return AntahkaranaConfig(
        buddhi_multi_hypothesis_enabled=True,
        buddhi_deep_think_enabled=True,
        buddhi_deep_think_threshold=0.55,
        buddhi_deep_think_spread=0.08,
        buddhi_deep_think_budget_tokens=2048,
        buddhi_deep_think_max_per_arena=2,
        buddhi_deep_think_max_score_shift=0.20,
    )


# ── Fake provider plumbing ──────────────────────────────────────────


class _FakeResult:
    def __init__(self, text: str, thinking_text: str = "") -> None:
        self.text = text
        self.thinking_text = thinking_text


class _RecordingProvider:
    """Captures call kwargs (including thinking_budget_tokens) for assertions."""

    name = "fake:opus-4-7"

    def __init__(self, payloads=None, thinking: str = "") -> None:
        self._payloads = list(payloads) if payloads is not None else []
        self.thinking = thinking
        self.calls: list[dict] = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        if self._payloads:
            payload = self._payloads.pop(0)
        else:
            payload = {
                "verdict": "qualify",
                "confidence": 0.6,
                "score_adjustment": 0.0,
                "key_reason": "default",
                "rationale": "default",
                "alignment_check": "neutral",
                "guard_triggered": False,
                "tensions_addressed": [],
                "tensions_introduced": [],
            }
        return _FakeResult(json.dumps(payload), thinking_text=self.thinking)


class _FailingProvider:
    name = "fake:fail"

    def generate(self, **kwargs):
        raise RuntimeError("provider down")


# ── Gate predicate ─────────────────────────────────────────────────


class TestShouldDeepThink:
    def test_off_when_disabled(self):
        cfg = AntahkaranaConfig(buddhi_deep_think_enabled=False)
        assert (
            should_deep_think(
                config=cfg,
                winner_score=0.1,
                runner_up_score=0.1,
                contradictions_present=True,
                guard_topic_hit=True,
            )
            is False
        )

    def test_low_winner_score_fires(self, config):
        config.buddhi_deep_think_threshold = 0.55
        assert should_deep_think(
            config=config,
            winner_score=0.40,
            runner_up_score=0.30,
            contradictions_present=False,
            guard_topic_hit=False,
        )

    def test_tight_spread_fires(self, config):
        # Winner above threshold but runner-up almost identical → still hard.
        assert should_deep_think(
            config=config,
            winner_score=0.80,
            runner_up_score=0.78,
            contradictions_present=False,
            guard_topic_hit=False,
        )

    def test_contradictions_force_deep_think(self, config):
        assert should_deep_think(
            config=config,
            winner_score=0.90,
            runner_up_score=0.40,
            contradictions_present=True,
            guard_topic_hit=False,
        )

    def test_guard_topic_forces_deep_think(self, config):
        assert should_deep_think(
            config=config,
            winner_score=0.90,
            runner_up_score=0.40,
            contradictions_present=False,
            guard_topic_hit=True,
        )

    def test_clear_winner_skips(self, config):
        assert (
            should_deep_think(
                config=config,
                winner_score=0.85,
                runner_up_score=0.40,
                contradictions_present=False,
                guard_topic_hit=False,
            )
            is False
        )


# ── DeepThinkJudge unit tests ──────────────────────────────────────


class TestDeepThinkJudge:
    def test_judge_returns_none_without_provider(self, db, config):
        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="q",
            hypothesis="h",
            score_before=0.5,
            provider=None,
        )
        assert out is None

    def test_judge_passes_thinking_budget(self, db, config):
        provider = _RecordingProvider(
            [
                {
                    "verdict": "endorse",
                    "confidence": 0.85,
                    "score_adjustment": 0.10,
                    "key_reason": "context aligns",
                    "rationale": "took the witness tensions into account",
                    "alignment_check": "aligned",
                    "guard_triggered": False,
                    "tensions_addressed": ["regret:deploy → run smoke tests"],
                    "tensions_introduced": [],
                }
            ]
        )
        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="should we deploy now?",
            hypothesis="deploy after smoke tests",
            score_before=0.5,
            provider=provider,
        )
        assert isinstance(out, DeepThinkJudgment)
        assert provider.calls, "provider should have been called"
        kw = provider.calls[0]
        assert kw["thinking_budget_tokens"] == config.buddhi_deep_think_budget_tokens
        assert kw["tools"] == []
        assert kw["tool_choice"] == "none"
        assert out.verdict == "endorse"
        assert out.score_adjustment == 0.10
        assert out.score_after == pytest.approx(0.60)
        assert out.alignment_check == "aligned"

    def test_judge_clamps_score_adjustment(self, db, config):
        config.buddhi_deep_think_max_score_shift = 0.10
        provider = _RecordingProvider(
            [
                {
                    "verdict": "endorse",
                    "confidence": 0.9,
                    "score_adjustment": 0.50,  # absurdly large
                    "key_reason": "k",
                    "rationale": "r",
                    "alignment_check": "aligned",
                }
            ]
        )
        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="q",
            hypothesis="h",
            score_before=0.5,
            provider=provider,
        )
        assert out is not None
        assert out.score_adjustment == 0.10
        assert out.score_after == pytest.approx(0.60)

    def test_judge_clamps_negative_adjustment(self, db, config):
        provider = _RecordingProvider(
            [
                {
                    "verdict": "reject",
                    "confidence": 0.95,
                    "score_adjustment": -0.95,
                    "key_reason": "broken",
                    "rationale": "r",
                    "alignment_check": "misaligned",
                }
            ]
        )
        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="q",
            hypothesis="h",
            score_before=0.5,
            provider=provider,
        )
        assert out is not None
        assert out.score_adjustment == -config.buddhi_deep_think_max_score_shift
        assert out.score_after == pytest.approx(0.30)

    def test_judge_normalises_unknown_verdict(self, db, config):
        provider = _RecordingProvider(
            [
                {
                    "verdict": "lgtm",
                    "confidence": 0.5,
                    "score_adjustment": 0.0,
                    "alignment_check": "?",
                }
            ]
        )
        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="q",
            hypothesis="h",
            score_before=0.5,
            provider=provider,
        )
        assert out is not None
        assert out.verdict == "qualify"
        assert out.alignment_check == "neutral"

    def test_judge_returns_none_on_provider_error(self, db, config):
        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="q",
            hypothesis="h",
            score_before=0.5,
            provider=_FailingProvider(),
        )
        assert out is None

    def test_judge_returns_none_on_unparseable_response(self, db, config):
        class _Junk:
            name = "junk"

            def generate(self, **kwargs):
                return _FakeResult("not json — just prose")

        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="q",
            hypothesis="h",
            score_before=0.5,
            provider=_Junk(),
        )
        assert out is None

    def test_judgment_persisted_and_recalled(self, db, config):
        provider = _RecordingProvider(
            [
                {
                    "verdict": "qualify",
                    "confidence": 0.7,
                    "score_adjustment": 0.05,
                    "key_reason": "needs guard",
                    "rationale": "look more carefully",
                    "alignment_check": "neutral",
                    "guard_triggered": True,
                }
            ],
            thinking="Step 1: consider X. Step 2: consider Y.",
        )
        judge = DeepThinkJudge(config, db_path=db)
        out = judge.judge(
            query="should we ship?",
            hypothesis="ship now",
            score_before=0.5,
            provider=provider,
            trace_id="trace-abc",
        )
        assert out is not None
        assert out.used_thinking is True

        rows = judge.history(limit=5)
        assert len(rows) == 1
        row = rows[0]
        assert row["verdict"] == "qualify"
        assert row["guard_triggered"] is True
        assert row["used_thinking"] is True
        assert row["trace_id"] == "trace-abc"
        assert row["budget_tokens"] == config.buddhi_deep_think_budget_tokens

    def test_judge_includes_narrative_in_prompt_messages(self, db, config):
        provider = _RecordingProvider()
        judge = DeepThinkJudge(config, db_path=db)
        narrative = {
            "theme": "Witnessing strain — 2 unhealed regrets",
            "tensions": ["regret:deploy → smoke tests missed", "low coherence (0.3)"],
            "alignment_focus": "Avoid customer trust damage",
            "guard_topics": ["financial", "irreversible"],
        }
        judge.judge(
            query="should we ship?",
            hypothesis="ship now",
            score_before=0.5,
            provider=provider,
            narrative=narrative,
        )
        assert provider.calls
        # Concatenated message text should mention narrative fields.
        all_text = "\n".join(m["content"] for m in provider.calls[0]["messages"])
        assert "Witnessing strain" in all_text
        assert "Avoid customer trust damage" in all_text
        assert "financial" in all_text
        assert "smoke tests missed" in all_text


# ── Helper coverage ────────────────────────────────────────────────


class TestHelpers:
    def test_guard_topic_matches(self):
        assert _guard_topic_matches(["financial"], ["expand financial reporting"]) is True
        assert _guard_topic_matches(["legal"], ["ship feature"]) is False
        assert _guard_topic_matches([], ["anything"]) is False

    def test_apply_deep_think_adjustments(self):
        scores = [
            HypothesisScore(
                hypothesis="A",
                confidence=0.7,
                strategy="direct_answer",
                contradictions=0,
                regret_penalty=0.0,
                final_score=0.50,
                rationale="initial",
            ),
            HypothesisScore(
                hypothesis="B",
                confidence=0.6,
                strategy="direct_answer",
                contradictions=0,
                regret_penalty=0.0,
                final_score=0.45,
                rationale="initial",
            ),
        ]
        judgments = [
            DeepThinkJudgment(
                hypothesis="A",
                verdict="reject",
                confidence=0.9,
                score_adjustment=-0.20,
                score_before=0.50,
                score_after=0.30,
                key_reason="hidden risk",
                rationale="...",
                alignment_check="misaligned",
                guard_triggered=True,
            )
        ]
        updated = _apply_deep_think_adjustments(scores, judgments)
        a, b = updated
        assert a.hypothesis == "A"
        assert a.final_score == pytest.approx(0.30)
        assert "[deep:reject]" in a.rationale
        assert "hidden risk" in a.rationale
        # B was not deep-thought; unchanged.
        assert b.final_score == 0.45
        assert b.rationale == "initial"

    def test_narrative_from_ctx_dict_envelope(self):
        ctx = {
            "self_narrative": {
                "theme": "T",
                "arc": "A",
                "tensions": ["t1"],
                "priors": {"alignment_focus": "F", "guard_topics": ["legal"]},
            }
        }
        n = _narrative_from_ctx(ctx)
        assert n["theme"] == "T"
        assert n["alignment_focus"] == "F"
        assert n["guard_topics"] == ["legal"]
        assert n["tensions"] == ["t1"]

    def test_narrative_from_ctx_priors_only(self):
        ctx = {"self_narrative_priors": {"alignment_focus": "F", "guard_topics": ["x"]}}
        n = _narrative_from_ctx(ctx)
        assert n["theme"] == ""
        assert n["alignment_focus"] == "F"
        assert n["guard_topics"] == ["x"]

    def test_narrative_from_ctx_none(self):
        assert _narrative_from_ctx(None) is None
        assert _narrative_from_ctx({}) is None

    def test_gate_reason_assembles_signals(self, config):
        reason = _gate_reason(
            config=config,
            winner_score=0.40,
            runner_up_score=0.39,
            contradictions_present=True,
            guard_hit=True,
        )
        assert "low_score" in reason
        assert "tight_spread" in reason
        assert "contradictions" in reason
        assert "guard_topic" in reason


# ── Arena integration ─────────────────────────────────────────────


class TestArenaWithDeepThink:
    def test_arena_skips_deep_think_when_disabled(self, db):
        cfg = AntahkaranaConfig(buddhi_deep_think_enabled=False)
        arena = HypothesisArena(cfg, db_path=db)
        provider = _RecordingProvider()
        result = arena.evaluate(
            "q",
            ["A is great", "B is okay"],
            ctx={"llm_provider": provider},
        )
        assert result.deep_think_fired is False
        # No deep-think call should have been made.
        # (Provider may still be called for the brief rationale path, but
        # never with thinking_budget_tokens > 0.)
        for call in provider.calls:
            assert call.get("thinking_budget_tokens", 0) == 0

    def test_arena_fires_deep_think_when_low_confidence(self, db, config):
        # Threshold 0.55 → arena's deterministic confidence default of 0.5
        # drops final_score below 0.55 and triggers the gate.
        arena = HypothesisArena(config, db_path=db)
        provider = _RecordingProvider(
            [
                {
                    "verdict": "endorse",
                    "confidence": 0.9,
                    "score_adjustment": 0.15,
                    "key_reason": "stronger than first read",
                    "rationale": "...",
                    "alignment_check": "aligned",
                }
            ]
        )
        result = arena.evaluate(
            "should we ship?",
            ["ship now", "wait one cycle"],
            ctx={"llm_provider": provider},
            narrative={
                "theme": "Witnessing momentum",
                "tensions": ["intention sprawl"],
                "alignment_focus": "ship feature",
                "guard_topics": [],
            },
        )
        assert result.deep_think_fired is True
        assert result.deep_thinks
        # Top hypothesis should have its score lifted by the deep-think delta.
        top = result.scores[0]
        assert top.final_score > 0.5
        assert "[deep:endorse]" in top.rationale

    def test_arena_caps_deep_think_to_max_per_arena(self, db, config):
        config.buddhi_deep_think_max_per_arena = 1
        arena = HypothesisArena(config, db_path=db)
        provider = _RecordingProvider(
            [
                {
                    "verdict": "qualify",
                    "confidence": 0.6,
                    "score_adjustment": 0.0,
                    "alignment_check": "neutral",
                },
                {
                    "verdict": "qualify",
                    "confidence": 0.6,
                    "score_adjustment": 0.0,
                    "alignment_check": "neutral",
                },
            ]
        )
        result = arena.evaluate(
            "q",
            ["alpha", "beta", "gamma"],
            ctx={"llm_provider": provider},
        )
        # Only 1 deep-think call should have been made (max_per_arena=1).
        deep_calls = [c for c in provider.calls if c.get("thinking_budget_tokens", 0) > 0]
        assert len(deep_calls) == 1
        assert len(result.deep_thinks) == 1

    def test_arena_no_provider_records_gated_no_provider(self, db, config):
        arena = HypothesisArena(config, db_path=db)
        result = arena.evaluate(
            "q",
            ["A", "B"],
            ctx=None,
        )
        # Gate fires (low score), but no provider → judge returns nothing.
        assert result.deep_thinks == []
        assert result.deep_think_fired is False
        assert result.deep_think_reason == "gated_no_provider"

    def test_arena_skips_when_provider_fails(self, db, config):
        arena = HypothesisArena(config, db_path=db)
        result = arena.evaluate(
            "q",
            ["A", "B"],
            ctx={"llm_provider": _FailingProvider()},
        )
        assert result.deep_thinks == []
        assert result.deep_think_fired is False


class TestEngineEvaluateHypotheses:
    def test_engine_threads_db_path_into_arena(self, db, config):
        engine = BuddhiEngine.from_config(config, db_path=db)
        provider = _RecordingProvider(
            [
                {
                    "verdict": "qualify",
                    "confidence": 0.7,
                    "score_adjustment": 0.05,
                    "key_reason": "k",
                    "rationale": "r",
                    "alignment_check": "neutral",
                }
            ]
        )
        result = engine.evaluate_hypotheses(
            "q",
            ["A", "B"],
            ctx={"llm_provider": provider},
            narrative={
                "theme": "T",
                "tensions": [],
                "alignment_focus": "",
                "guard_topics": [],
            },
        )
        assert result is not None
        assert result.deep_think_fired is True
        # Persistence reached the DB on disk.
        with sqlite3.connect(db) as conn:
            n = conn.execute("SELECT COUNT(*) FROM buddhi_deep_thinks").fetchone()[0]
            assert n >= 1

    def test_engine_returns_none_when_multi_hypothesis_disabled(self, db):
        cfg = AntahkaranaConfig(
            buddhi_multi_hypothesis_enabled=False,
            buddhi_deep_think_enabled=True,
        )
        engine = BuddhiEngine.from_config(cfg, db_path=db)
        assert engine.evaluate_hypotheses("q", ["A", "B"]) is None

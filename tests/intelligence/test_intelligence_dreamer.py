"""Tests for the intelligence Dreamer and InsightStore."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from brain.config import get_settings
from brain.intelligence import Dreamer, Insight, InsightStore
from brain.memory import MemoryStore, content_hash
from brain.memory.models import Episode, EpisodicEvent
from brain.state import EventLog, run_migrations


def _build_components() -> tuple[MemoryStore, InsightStore, Dreamer]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    store = MemoryStore(settings.paths.db_path, event_log=event_log)
    insight_store = InsightStore(settings.paths.db_path, event_log=event_log)
    dreamer = Dreamer(
        memory_store=store,
        insight_store=insight_store,
        event_log=event_log,
    )
    return store, insight_store, dreamer


def _seed_episodes(store: MemoryStore, *, count: int = 5, entity: str = "deployment") -> list[str]:
    """Create episodes with events that reference a common entity."""
    episode_ids: list[str] = []
    now = datetime.now(timezone.utc)
    for i in range(count):
        ep = store.ep_create(
            Episode(
                episode_id=f"ep_{uuid4().hex}",
                episode_type="session",
                session_id=f"sess_dream_{i}",
                title=f"Dream test session {i}",
                summary=f"User discussed {entity} configuration and performance tuning.",
                started_at=(now - timedelta(days=count - i)).isoformat(),
            )
        )
        episode_ids.append(ep.episode_id)
        for j in range(3):
            store.ee_append(
                EpisodicEvent(
                    event_id="",
                    episode_id=ep.episode_id,
                    ts=(now - timedelta(days=count - i, hours=j)).isoformat(),
                    seq_no=0,
                    event_type="user_message",
                    actor="user",
                    summary=f"Discussed {entity} issue #{j}",
                    entities=[entity, "performance"],
                    session_id=f"sess_dream_{i}",
                )
            )
    return episode_ids


def test_dream_heuristic_fallback(test_env):
    """Dreamer produces insights without an LLM provider."""
    _ = test_env
    store, insight_store, dreamer = _build_components()
    _seed_episodes(store, count=5, entity="kubernetes")

    report = dreamer.dream(lookback_days=30, dry_run=False)
    assert report.method == "heuristic"
    assert report.proposed
    assert report.created_ids
    # Verify insights persisted
    for iid in report.created_ids:
        ins = insight_store.get(iid)
        assert ins is not None
        assert ins.status == "active"


def test_dream_with_mock_provider(test_env):
    """Dreamer uses LLM provider when available."""
    _ = test_env
    store, insight_store, _ = _build_components()
    _seed_episodes(store, count=3, entity="auth_service")

    @dataclass
    class MockResult:
        text: str = ""
        tool_calls: list[Any] = field(default_factory=list)
        input_tokens: int = 0
        output_tokens: int = 0

    class MockProvider:
        name = "mock"

        def generate(self, messages, tools, tool_choice="auto"):
            return MockResult(
                text='[{"title": "Auth pattern", "content": "Auth service appears repeatedly", '
                '"insight_type": "pattern", "importance": 0.7, "entities": ["auth_service"]}]'
            )

    dreamer = Dreamer(
        memory_store=store,
        insight_store=insight_store,
        llm_provider=MockProvider(),
    )
    report = dreamer.dream(lookback_days=30, dry_run=False)
    assert report.method == "llm"
    assert report.created_ids
    ins = insight_store.get(report.created_ids[0])
    assert ins is not None
    assert "auth" in ins.title.lower() or "auth" in ins.content.lower()


def test_dream_dedup(test_env):
    """Second dream run deduplicates against existing insights."""
    _ = test_env
    store, insight_store, dreamer = _build_components()
    _seed_episodes(store, count=5, entity="redis")

    first = dreamer.dream(lookback_days=30, dry_run=False)
    assert first.created_ids

    second = dreamer.dream(lookback_days=30, dry_run=False)
    assert second.dedup_hits >= len(first.created_ids)
    # No new insights should be created
    assert len(second.created_ids) == 0


def test_dream_dry_run(test_env):
    """Dry-run proposes but doesn't persist insights."""
    _ = test_env
    store, insight_store, dreamer = _build_components()
    _seed_episodes(store, count=5, entity="monitoring")

    report = dreamer.dream(lookback_days=30, dry_run=True)
    assert report.dry_run is True
    assert report.proposed
    assert report.created_ids == []
    # Verify nothing was persisted
    all_insights = insight_store.list(limit=1000)
    assert len(all_insights) == 0


def test_insight_promote_to_ltm(test_env):
    """Promoting an insight creates an LTM entry."""
    _ = test_env
    store, insight_store, _ = _build_components()

    insight = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="pattern",
            title="Test pattern",
            content="Users consistently request concise output.",
            content_hash=content_hash("Test pattern: Users consistently request concise output."),
            importance=0.85,
        )
    )

    ltm_id = insight_store.promote_to_ltm(insight.insight_id, store)
    ltm = store.ltm_get(ltm_id)
    assert ltm is not None
    assert "concise" in ltm.content.lower()
    assert ltm.metadata.get("promoted_from_insight") == insight.insight_id

    # Verify insight metadata updated
    updated_insight = insight_store.get(insight.insight_id)
    assert updated_insight is not None
    assert updated_insight.metadata.get("promoted_to_ltm") == ltm_id


def test_dream_empty_lookback(test_env):
    """Dream with no episodes in lookback window produces empty report."""
    _ = test_env
    _, insight_store, dreamer = _build_components()

    report = dreamer.dream(lookback_days=1, dry_run=False)
    assert report.method == "heuristic"
    assert report.proposed == []
    assert report.created_ids == []
    assert report.diagnostics.get("reason")
    assert insight_store.list(limit=10) == []


def test_dream_llm_failure_falls_back_to_heuristic(test_env):
    """When LLM provider raises, Dreamer falls back to heuristic."""
    _ = test_env
    store, insight_store, _ = _build_components()
    _seed_episodes(store, count=5, entity="fallback_entity")

    class FailingProvider:
        name = "failing"

        def generate(self, messages, tools, tool_choice="auto"):
            raise RuntimeError("LLM unavailable")

    dreamer = Dreamer(
        memory_store=store,
        insight_store=insight_store,
        llm_provider=FailingProvider(),
    )
    report = dreamer.dream(lookback_days=30, dry_run=False)
    # Should fall back to heuristic, not raise
    assert report.method == "heuristic"
    assert report.proposed


def test_insight_store_edit(test_env):
    """InsightStore.edit() updates fields correctly."""
    _ = test_env
    _, insight_store, _ = _build_components()

    original = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="theme",
            title="Original title",
            content="Original content.",
            content_hash=content_hash("Original content."),
            importance=0.5,
        )
    )

    updated = insight_store.edit(
        original.insight_id,
        title="Updated title",
        importance=0.9,
        status="pending",
    )
    assert updated.title == "Updated title"
    assert updated.importance == 0.9
    assert updated.status == "pending"
    # Original content preserved
    assert updated.content == "Original content."


def test_insight_store_dedup_by_hash(test_env):
    """Adding an insight with duplicate content_hash returns existing."""
    _ = test_env
    _, insight_store, _ = _build_components()

    first = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="pattern",
            title="Dedup test",
            content="Exactly the same content.",
            content_hash=content_hash("Exactly the same content."),
            importance=0.6,
        )
    )

    second = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="pattern",
            title="Different title same content",
            content="Exactly the same content.",
            content_hash=content_hash("Exactly the same content."),
            importance=0.8,
        ),
        dedup=True,
    )

    # Should return the first one, not create a new one
    assert second.insight_id == first.insight_id
    assert insight_store.list(limit=100) == [first]


def test_dream_logs_event(test_env):
    """Dream cycle logs to EventLog when not dry-run."""
    _ = test_env
    store, insight_store, dreamer = _build_components()
    _seed_episodes(store, count=5, entity="event_log_test")

    settings = get_settings()
    event_log = EventLog(settings.paths.db_path)
    dreamer.event_log = event_log

    dreamer.dream(lookback_days=30, dry_run=False)

    events = event_log.list_events(event_type="dream_cycle", limit=10)
    assert events
    latest = events[0]
    assert latest.get("actor") == "dreamer"


def test_dream_detects_recurring_gap_signals(test_env):
    """Heuristic dreamer emits gap insights for recurring unresolved signals."""
    _ = test_env
    store, _insight_store, dreamer = _build_components()
    now = datetime.now(timezone.utc)

    for i in range(3):
        ep = store.ep_create(
            Episode(
                episode_id=f"ep_gap_{i}_{uuid4().hex}",
                episode_type="session",
                session_id=f"sess_gap_{i}",
                title=f"Gap session {i}",
                summary="Blocked release due to unknown OAuth callback behavior.",
                started_at=(now - timedelta(days=3 - i)).isoformat(),
            )
        )
        store.ee_append(
            EpisodicEvent(
                event_id="",
                episode_id=ep.episode_id,
                ts=(now - timedelta(days=3 - i)).isoformat(),
                seq_no=0,
                event_type="user_message",
                actor="user",
                summary="Still blocked on oauth verification; need to investigate callback mismatch.",  # noqa: E501
                entities=["oauth", "release"],
                session_id=f"sess_gap_{i}",
            )
        )

    report = dreamer.dream(lookback_days=30, dry_run=True)
    gap_insights = [ins for ins in report.proposed if ins.insight_type == "gap"]
    assert gap_insights
    assert any(
        "oauth" in ins.title.lower() or "oauth" in ins.content.lower() for ins in gap_insights
    )


def test_insight_store_search_returns_relevant_matches(test_env):
    """InsightStore.search() ranks query-relevant items via FTS."""
    _ = test_env
    _, insight_store, _ = _build_components()

    deployment = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="pattern",
            title="Deployment rollback pattern",
            content="Production deployment rollbacks cluster around schema drift incidents.",
            content_hash=content_hash(
                "Deployment rollback pattern: Production deployment rollbacks cluster around schema drift incidents."  # noqa: E501
            ),
            importance=0.40,
        )
    )
    _ = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="theme",
            title="Billing optimization",
            content="Invoices are reduced by improving cache hit rates.",
            content_hash=content_hash(
                "Billing optimization: Invoices are reduced by improving cache hit rates."
            ),
            importance=0.95,
        )
    )

    hits = insight_store.search("deployment rollback incidents", limit=5)
    assert hits
    assert hits[0].insight_id == deployment.insight_id


def test_insight_store_search_falls_back_for_empty_query(test_env):
    """InsightStore.search() with no valid terms falls back to list ordering."""
    _ = test_env
    _, insight_store, _ = _build_components()

    high = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="theme",
            title="Higher importance",
            content="General planning note.",
            content_hash=content_hash("Higher importance: General planning note."),
            importance=0.9,
        )
    )
    _ = insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="theme",
            title="Lower importance",
            content="Another planning note.",
            content_hash=content_hash("Lower importance: Another planning note."),
            importance=0.4,
        )
    )

    hits = insight_store.search("???", limit=5)
    assert hits
    assert hits[0].insight_id == high.insight_id


def test_intelligence_context_with_stores(test_env):
    """IntelligenceContext fetches tips and insights from real stores."""
    _ = test_env
    from brain.agent_runtime.runner import IntelligenceContext
    from brain.intelligence import FeedbackStore, InsightStore, MetaCognition
    from brain.intelligence.models import FeedbackRecord

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    insight_store = InsightStore(settings.paths.db_path, event_log=event_log)
    feedback_store = FeedbackStore(settings.paths.db_path, event_log=event_log)
    meta = MetaCognition(feedback_store=feedback_store)

    # Seed an insight
    insight_store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="pattern",
            title="Test insight",
            content="Deployment is a recurring concern.",
            content_hash=content_hash("Test insight: Deployment is a recurring concern."),
            importance=0.7,
        )
    )

    # Seed and apply feedback
    fb = feedback_store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="file search",
            correction="skip hidden directories",
        )
    )
    feedback_store.mark_applied(
        fb.feedback_id, strategy_adjustment="Skip hidden directories in file searches"
    )

    ctx = IntelligenceContext(
        insight_store=insight_store,
        feedback_store=feedback_store,
        meta_cognition=meta,
    )

    tips = ctx.get_strategy_tips("file search")
    assert any("hidden" in t.lower() for t in tips)

    insights = ctx.get_insights("deployment")
    assert any("deployment" in i.lower() for i in insights)


def test_intelligence_context_noop_when_empty():
    """IntelligenceContext returns empty lists when no stores provided."""
    from brain.agent_runtime.runner import IntelligenceContext

    ctx = IntelligenceContext()
    assert ctx.get_strategy_tips("anything") == []
    assert ctx.get_insights() == []


def test_intelligence_context_uses_query_search_when_available():
    """IntelligenceContext uses store.search() for query-aware insight retrieval."""
    from brain.agent_runtime.runner import IntelligenceContext

    class _StubInsight:
        def __init__(self, title: str, content: str):
            self.title = title
            self.content = content

    class _StubStore:
        def __init__(self):
            self.search_calls: list[str] = []
            self.list_calls = 0

        def search(self, query: str, *, status: str | None = "active", limit: int = 20):
            _ = (status, limit)
            self.search_calls.append(query)
            return [_StubInsight("Search hit", "query-aware result")]

        def list(self, *, status: str | None = None, limit: int = 200):
            _ = (status, limit)
            self.list_calls += 1
            return [_StubInsight("List hit", "fallback result")]

    store = _StubStore()
    ctx = IntelligenceContext(insight_store=store)
    insights = ctx.get_insights("deployment rollback")

    assert insights
    assert "search hit" in insights[0].lower()
    assert store.search_calls == ["deployment rollback"]
    assert store.list_calls == 0


def test_dream_diagnostics_for_insufficient_cross_session_data(test_env):
    """Dream diagnostics explain sparse-data empty reports."""
    _ = test_env
    store, _insight_store, dreamer = _build_components()
    _seed_episodes(store, count=1, entity="single_episode")

    report = dreamer.dream(lookback_days=30, dry_run=True)
    assert report.proposed == []
    reason = str(report.diagnostics.get("reason") or "").lower()
    assert "insufficient cross-session data" in reason


# ---------------------------------------------------------------------------
# Instructions parameter (mirrors Anthropic Dreams API)
# ---------------------------------------------------------------------------


def test_dream_instructions_recorded_on_heuristic_report(test_env):
    """Heuristic path captures the instructions string on the report."""
    _ = test_env
    store, _insight_store, dreamer = _build_components()
    _seed_episodes(store, count=5, entity="latency")

    steering = "Focus on coding-style preferences; ignore one-off debugging notes."
    report = dreamer.dream(lookback_days=30, dry_run=True, instructions=steering)
    assert report.instructions == steering
    # And it round-trips through to_dict() so JSON consumers see it too.
    assert report.to_dict()["instructions"] == steering


def test_dream_instructions_default_empty_string(test_env):
    """Without an instructions arg, the report carries an empty string (not None)."""
    _ = test_env
    store, _insight_store, dreamer = _build_components()
    _seed_episodes(store, count=3, entity="cache")

    report = dreamer.dream(lookback_days=30, dry_run=True)
    assert report.instructions == ""


def test_dream_instructions_truncated_at_4096_chars(test_env):
    """Oversized instructions are truncated to mirror Anthropic's 4096 cap."""
    _ = test_env
    store, _insight_store, dreamer = _build_components()
    _seed_episodes(store, count=3, entity="storage")

    long_steering = "x" * 5000
    report = dreamer.dream(lookback_days=30, dry_run=True, instructions=long_steering)
    assert len(report.instructions) == 4096


def test_dream_instructions_normalized_strips_whitespace(test_env):
    """Surrounding whitespace is stripped so the string fits cleanly into the prompt."""
    _ = test_env
    store, _insight_store, dreamer = _build_components()
    _seed_episodes(store, count=3, entity="tracing")

    report = dreamer.dream(
        lookback_days=30, dry_run=True, instructions="  prefer architecture themes  \n"
    )
    assert report.instructions == "prefer architecture themes"


def test_dream_instructions_threaded_into_llm_prompt(test_env):
    """LLM path folds instructions into the rendered prompt text."""
    _ = test_env
    store, insight_store, _ = _build_components()
    _seed_episodes(store, count=3, entity="payments")

    captured: dict[str, str] = {}

    @dataclass
    class MockResult:
        text: str = "[]"
        tool_calls: list[Any] = field(default_factory=list)
        input_tokens: int = 0
        output_tokens: int = 0

    class CapturingProvider:
        name = "capturing"

        def generate(self, messages, tools, tool_choice="auto"):
            for msg in messages:
                content = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(content, str):
                    captured.setdefault("text", "")
                    captured["text"] += content
            return MockResult(text="[]")

    dreamer = Dreamer(
        memory_store=store,
        insight_store=insight_store,
        llm_provider=CapturingProvider(),
    )
    steering = "PROMPT_MARKER_XYZ_focus_on_payments"
    report = dreamer.dream(lookback_days=30, dry_run=True, instructions=steering)
    assert report.method == "llm"
    assert report.instructions == steering
    assert "text" in captured
    assert steering in captured["text"]


def test_dream_instructions_logged_to_event_log(test_env):
    """The event log captures `instructions` so audit trails stay intact."""
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    store = MemoryStore(settings.paths.db_path, event_log=event_log)
    insight_store = InsightStore(settings.paths.db_path, event_log=event_log)
    dreamer = Dreamer(
        memory_store=store,
        insight_store=insight_store,
        event_log=event_log,
    )
    _seed_episodes(store, count=5, entity="indexing")

    steering = "AUDIT_MARKER_QQQ"
    dreamer.dream(lookback_days=30, dry_run=False, instructions=steering)
    rows = event_log.list_events(event_type="dream_cycle", limit=5)
    assert rows
    import json as _json

    latest = rows[0]
    inputs = _json.loads(latest.get("inputs_json") or "{}")
    assert inputs.get("instructions") == steering

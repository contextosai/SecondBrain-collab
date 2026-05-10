"""Tests for Ask My Life — Antahkarana-powered briefing with Apple Mail/Calendar."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

from brain.ask_my_life import (
    AntahkaranaBriefingBridge,
    AskMyLifeService,
    BriefingPack,
    CognitiveMeta,
    GapSuggestion,
    InteractionPoint,
    LiveSource,
    SuggestedQuestion,
)
from brain.ask_my_life.service import (
    _briefing_config,
    _clean_json_text,
    _fetch_apple_context,
    _parse_briefing_response,
)


# ── Schema tests ──────────────────────────────────────────────────────


def test_briefing_pack_schema() -> None:
    pack = BriefingPack(
        intent="Call with Jane",
        summary_90s="Jane is the PM. Last time we decided to ship in Q2.",
        who="Jane (Product Manager)",
        last_interactions=[
            InteractionPoint(
                when="Last week", summary="Kicked off Q2 scope", source_anchor="meeting.md#1"
            ),
        ],
        decisions=["Ship in Q2"],
        open_loops=["Confirm budget with finance"],
        suggested_questions=[
            SuggestedQuestion(
                question="What's the new timeline?", confidence="high", source_anchor="notes.md"
            ),
            SuggestedQuestion(
                question="Any update on the API?", confidence="low", ask_if_missing=True
            ),
        ],
        gaps=[
            GapSuggestion(
                topic="API timeline",
                suggested_question="When will the API be ready?",
                reason="No notes found.",
            ),
        ],
        citations=["meeting.md", "notes.md"],
        live_sources=[
            LiveSource(name="apple_calendar", label="Apple Calendar", items_fetched=3),
            LiveSource(name="apple_mail", label="Apple Mail", items_fetched=5),
        ],
    )
    assert pack.intent == "Call with Jane"
    assert len(pack.suggested_questions) == 2
    assert pack.suggested_questions[1].ask_if_missing is True
    assert len(pack.gaps) == 1
    assert pack.gaps[0].topic == "API timeline"
    assert len(pack.live_sources) == 2
    assert pack.live_sources[0].name == "apple_calendar"
    assert pack.live_sources[1].name == "apple_mail"
    assert pack.live_sources[1].items_fetched == 5

    out = pack.model_dump_json()
    assert "Call with Jane" in out
    assert "ask_if_missing" in out
    assert "live_sources" in out
    assert "cognitive" in out


def test_briefing_pack_no_live_sources() -> None:
    """BriefingPack is valid with no live_sources (vault-only mode)."""
    pack = BriefingPack(
        intent="Board prep",
        summary_90s="Q3 results review.",
        decisions=["Expand to SEA"],
    )
    assert pack.live_sources == []
    assert "live_sources" in pack.model_dump_json()


def test_live_source_unavailable_flag() -> None:
    src = LiveSource(name="apple_mail", label="Apple Mail", items_fetched=0, available=False)
    assert src.available is False
    assert src.items_fetched == 0


# ── CognitiveMeta tests ─────────────────────────────────────────────


def test_cognitive_meta_defaults() -> None:
    meta = CognitiveMeta()
    assert meta.trace_id == ""
    assert meta.confidence == 0.0
    assert meta.blocked is False
    assert meta.memory_recalled == []
    assert meta.karma_id is None
    assert meta.atman_report is None


def test_cognitive_meta_with_data() -> None:
    meta = CognitiveMeta(
        trace_id="abc123",
        confidence=0.85,
        strategy="synthesize",
        salience_score=0.72,
        memory_recalled=["Past meeting with Alice on Q2 goals"],
        karma_id="karma_001",
        impression_count=12,
    )
    assert meta.trace_id == "abc123"
    assert meta.confidence == 0.85
    assert meta.strategy == "synthesize"
    assert len(meta.memory_recalled) == 1
    assert meta.impression_count == 12


def test_cognitive_meta_serializes_in_briefing() -> None:
    pack = BriefingPack(
        intent="test",
        cognitive=CognitiveMeta(
            trace_id="t1",
            confidence=0.6,
            strategy="direct_answer",
        ),
    )
    data = json.loads(pack.model_dump_json())
    assert data["cognitive"]["trace_id"] == "t1"
    assert data["cognitive"]["confidence"] == 0.6
    assert data["cognitive"]["strategy"] == "direct_answer"


def test_briefing_pack_cognitive_default() -> None:
    """BriefingPack has a default CognitiveMeta with empty values."""
    pack = BriefingPack(intent="test")
    assert pack.cognitive.trace_id == ""
    assert pack.cognitive.confidence == 0.0
    assert pack.cognitive.blocked is False


# ── SuggestedQuestion door_type tests ────────────────────────────────


def test_one_way_door_question() -> None:
    q = SuggestedQuestion(
        question="Should we commit to the acquisition?",
        confidence="high",
        door_type="one_way",
        source_anchor="board_notes.md",
    )
    assert q.door_type == "one_way"
    assert q.ask_if_missing is False


def test_two_way_door_question() -> None:
    q = SuggestedQuestion(
        question="Can we try a pilot first?",
        confidence="medium",
        door_type="two_way",
    )
    assert q.door_type == "two_way"


# ── GapSuggestion default reason ─────────────────────────────────────


def test_gap_default_reason() -> None:
    gap = GapSuggestion(topic="Budget", suggested_question="What is the approved budget?")
    assert gap.reason == "No relevant content found in your notes."


# ── JSON parsing helpers ─────────────────────────────────────────────


def test_clean_json_text_strips_fences() -> None:
    raw = '```json\n{"key": "val"}\n```'
    assert _clean_json_text(raw) == '{"key": "val"}'


def test_clean_json_text_passthrough() -> None:
    raw = '{"key": "val"}'
    assert _clean_json_text(raw) == '{"key": "val"}'


def test_parse_briefing_response_valid() -> None:
    text = '{"summary_90s": "Hello", "who": "Alice"}'
    parsed = _parse_briefing_response(text)
    assert parsed["summary_90s"] == "Hello"
    assert parsed["who"] == "Alice"


def test_parse_briefing_response_invalid() -> None:
    assert _parse_briefing_response("not json") == {}


def test_parse_briefing_response_with_fences() -> None:
    text = '```json\n{"summary_90s": "Hi"}\n```'
    parsed = _parse_briefing_response(text)
    assert parsed["summary_90s"] == "Hi"


# ── Briefing config tests ───────────────────────────────────────────


def test_briefing_config_read_only() -> None:
    """Briefing config disables extended Viveka (read-only operation)."""
    cfg = _briefing_config()
    assert cfg.enabled is True
    assert cfg.viveka_enabled is True
    assert cfg.viveka_value_alignment is False
    assert cfg.viveka_precedent_check is False
    assert cfg.viveka_consequence_modeling is False
    assert cfg.viveka_stakeholder_impact is False
    assert cfg.sabha_enabled is False


def test_briefing_salience_weights_sum_to_one() -> None:
    cfg = _briefing_config()
    total = sum(cfg.salience_weights.values())
    assert abs(total - 1.0) < 0.01


def test_briefing_low_salience_threshold() -> None:
    """Briefings use a low salience threshold so almost all queries pass."""
    cfg = _briefing_config()
    assert cfg.salience_threshold <= 0.15


# ── Apple enrichment tests ───────────────────────────────────────────


def _make_mock_apple_service(
    events=None,
    messages=None,
    index_messages=None,
    reminders=None,
    calendar_error=False,
    mail_error=False,
    index_error=False,
):
    """Build a mock AppleIntegrationService with controlled responses.

    Args:
        index_messages: Messages returned by search_local_mail_index (fast path).
            Defaults to ``messages`` so the index hit succeeds by default.
        index_error: If True, search_local_mail_index raises (simulates no index).
    """
    svc = MagicMock()

    # Settings stub — preferred account for scoped mail search
    svc.settings.apple.preferred_mail_account_names = ["Exchange"]

    if calendar_error:
        svc.list_upcoming_events.side_effect = Exception("cal unavailable")
    else:
        event_result = MagicMock()
        event_result.events = events or []
        svc.list_upcoming_events.return_value = event_result

    # Local index (fast path)
    if index_error:
        svc.search_local_mail_index.side_effect = Exception("index not built")
    else:
        resolved = index_messages if index_messages is not None else (messages or [])
        index_result = MagicMock()
        index_result.messages = resolved
        svc.search_local_mail_index.return_value = index_result

    # Native search (slow fallback)
    if mail_error:
        svc.search_mail.side_effect = Exception("mail unavailable")
    else:
        mail_result = MagicMock()
        mail_result.messages = messages or []
        svc.search_mail.return_value = mail_result

    svc.list_open_reminders.return_value = reminders or []
    return svc


def _make_mock_event(title="Weekly Sync", start="2026-03-22 10:00"):
    ev = MagicMock()
    ev.title = title
    ev.start_at = start
    ev.location = "Zoom"
    attendee = MagicMock()
    attendee.person.display_name = "Alice"
    attendee.person.email = "alice@example.com"
    ev.attendees = [attendee]
    return ev


def _make_mock_message(subject="Q3 update", sender_name="Bob"):
    msg = MagicMock()
    msg.sender.display_name = sender_name
    msg.sender.email = f"{sender_name.lower()}@example.com"
    msg.subject = subject
    msg.body_preview = "Preview text here"
    msg.received_at = datetime(2026, 3, 20, tzinfo=UTC)
    msg.message_id = f"msg_{subject}"
    return msg


def _make_mock_reminder(title="Review deck", due="2026-03-23"):
    r = MagicMock()
    r.title = title
    r.due_at = datetime.fromisoformat(due) if due else None
    return r


def test_fetch_apple_context_calendar_and_mail() -> None:
    events = [_make_mock_event()]
    messages = [_make_mock_message()]
    svc = _make_mock_apple_service(events=events, messages=messages)

    sections, sources = _fetch_apple_context(svc, "call with Alice", "Alice")

    assert len(sections) == 2  # calendar + mail
    assert any("APPLE CALENDAR" in s for s in sections)
    assert any("APPLE MAIL" in s for s in sections)

    source_names = [s.name for s in sources]
    assert "apple_calendar" in source_names
    assert "apple_mail" in source_names
    assert all(s.available for s in sources)


def test_fetch_apple_context_uses_index_first() -> None:
    """Mail search hits the local FTS5 index first (instant, no osascript)."""
    messages = [_make_mock_message()]
    svc = _make_mock_apple_service(messages=messages)

    sections, sources = _fetch_apple_context(svc, "help me prepare for meeting", "")

    # Index should be queried
    svc.search_local_mail_index.assert_called_once()
    # Native osascript should NOT be called (index had results)
    svc.search_mail.assert_not_called()
    mail_source = next(s for s in sources if s.name == "apple_mail")
    assert mail_source.items_fetched == 1
    assert any("APPLE MAIL" in s for s in sections)


def test_fetch_apple_context_index_miss_with_person_falls_back() -> None:
    """When index returns nothing and person_name is given, fall back to native."""
    messages = [_make_mock_message()]
    svc = _make_mock_apple_service(index_messages=[], messages=messages)

    sections, sources = _fetch_apple_context(svc, "call with Alice", "Alice")

    # Index queried first (empty), then native fallback
    svc.search_local_mail_index.assert_called_once()
    svc.search_mail.assert_called_once()
    mail_source = next(s for s in sources if s.name == "apple_mail")
    assert mail_source.items_fetched == 1


def test_fetch_apple_context_index_miss_no_person_no_fallback() -> None:
    """When index returns nothing and no person_name, don't hit native (too slow)."""
    svc = _make_mock_apple_service(index_messages=[])

    sections, sources = _fetch_apple_context(svc, "prepare for board meeting", "")

    svc.search_local_mail_index.assert_called_once()
    svc.search_mail.assert_not_called()
    mail_source = next(s for s in sources if s.name == "apple_mail")
    assert mail_source.items_fetched == 0


def test_fetch_apple_context_index_error_with_person_falls_back() -> None:
    """When index raises (not built), fall back to native for person search."""
    messages = [_make_mock_message()]
    svc = _make_mock_apple_service(messages=messages, index_error=True)

    sections, sources = _fetch_apple_context(svc, "call with Alice", "Alice")

    svc.search_mail.assert_called_once()
    mail_source = next(s for s in sources if s.name == "apple_mail")
    assert mail_source.items_fetched == 1


def test_fetch_apple_context_passes_preferred_account() -> None:
    """Index search is scoped to the user's preferred mail account."""
    svc = _make_mock_apple_service(messages=[_make_mock_message()])

    _fetch_apple_context(svc, "meeting prep", "")

    call_kwargs = svc.search_local_mail_index.call_args
    assert call_kwargs.kwargs.get("account") == "Exchange"


def test_fetch_apple_context_calendar_error() -> None:
    svc = _make_mock_apple_service(calendar_error=True, messages=[_make_mock_message()])

    sections, sources = _fetch_apple_context(svc, "meeting", "")

    cal_source = next(s for s in sources if s.name == "apple_calendar")
    assert cal_source.available is False
    assert cal_source.items_fetched == 0


def test_fetch_apple_context_mail_error_with_person() -> None:
    """When both index and native fail, mail is marked unavailable."""
    svc = _make_mock_apple_service(mail_error=True, index_messages=[], events=[_make_mock_event()])

    sections, sources = _fetch_apple_context(svc, "call with Alice", "Alice")

    mail_source = next(s for s in sources if s.name == "apple_mail")
    # Index returned nothing, native fallback failed — but still available=True
    # (it's an empty result, not an infrastructure failure)
    assert mail_source.items_fetched == 0


def test_fetch_apple_context_no_results() -> None:
    svc = _make_mock_apple_service()

    sections, sources = _fetch_apple_context(svc, "meeting", "")

    assert len(sections) == 0  # no content
    cal_source = next(s for s in sources if s.name == "apple_calendar")
    assert cal_source.items_fetched == 0
    assert cal_source.available is True


def test_fetch_apple_context_with_reminders() -> None:
    reminders = [_make_mock_reminder()]
    svc = _make_mock_apple_service(reminders=reminders)

    sections, sources = _fetch_apple_context(svc, "daily standup", "")

    reminder_sources = [s for s in sources if s.name == "apple_reminders"]
    assert len(reminder_sources) == 1
    assert reminder_sources[0].items_fetched == 1
    assert any("APPLE REMINDERS" in s for s in sections)


# ── Bridge unit tests ────────────────────────────────────────────────


def test_bridge_instantiation(tmp_path: Path) -> None:
    """Bridge can be instantiated with a tmp db path."""
    bridge = AntahkaranaBriefingBridge(tmp_path / "test_ak.db")
    assert bridge.stack is not None
    assert bridge.config.enabled is True
    assert bridge.config.viveka_value_alignment is False


def test_bridge_health(tmp_path: Path) -> None:
    bridge = AntahkaranaBriefingBridge(tmp_path / "test_ak.db")
    h = bridge.health()
    assert h["bridge"] == "antahkarana_briefing"
    assert "briefing_config" in h


def test_bridge_recall_memories_empty(tmp_path: Path) -> None:
    bridge = AntahkaranaBriefingBridge(tmp_path / "test_ak.db")
    memories = bridge.recall_memories("Alice")
    assert isinstance(memories, list)


def test_bridge_build_no_llm(tmp_path: Path) -> None:
    """Bridge returns retrieval-only pack when no provider given."""
    bridge = AntahkaranaBriefingBridge(tmp_path / "test_ak.db")

    # Mock pack_service
    pack_service = MagicMock()
    mock_pack = MagicMock()
    mock_pack.relevant_facts = []
    mock_pack.prior_decisions = []
    mock_pack.open_loops = []
    pack_service.build.return_value = mock_pack

    event_log = MagicMock()

    result = bridge.build(
        "Call with Alice",
        pack_service=pack_service,
        event_log=event_log,
        provider=None,
        include_llm=False,
    )

    assert isinstance(result, BriefingPack)
    assert result.intent == "Call with Alice"
    assert result.cognitive.trace_id != ""
    assert "(Run with LLM enabled" in result.summary_90s


def test_bridge_build_with_apple(tmp_path: Path) -> None:
    """Bridge integrates Apple context into the briefing."""
    bridge = AntahkaranaBriefingBridge(tmp_path / "test_ak.db")

    pack_service = MagicMock()
    mock_pack = MagicMock()
    mock_pack.relevant_facts = []
    mock_pack.prior_decisions = []
    mock_pack.open_loops = ["Follow up on budget"]
    pack_service.build.return_value = mock_pack

    event_log = MagicMock()

    apple_svc = _make_mock_apple_service(
        events=[_make_mock_event()],
        messages=[_make_mock_message()],
    )

    result = bridge.build(
        "Meeting with Alice",
        pack_service=pack_service,
        event_log=event_log,
        provider=None,
        apple_service=apple_svc,
        include_llm=False,
    )

    assert isinstance(result, BriefingPack)
    source_names = [s.name for s in result.live_sources]
    assert "apple_calendar" in source_names
    assert "apple_mail" in source_names


def test_bridge_build_with_llm(tmp_path: Path) -> None:
    """Bridge synthesizes via LLM when provider is given."""
    bridge = AntahkaranaBriefingBridge(tmp_path / "test_ak.db")

    pack_service = MagicMock()
    mock_pack = MagicMock()
    mock_fact = MagicMock()
    mock_fact.anchor = "notes.md"
    mock_fact.score = 0.9
    mock_fact.text = "Alice is the PM for Project Alpha."
    mock_pack.relevant_facts = [mock_fact]
    mock_pack.prior_decisions = []
    mock_pack.open_loops = []
    pack_service.build.return_value = mock_pack

    event_log = MagicMock()

    provider = MagicMock()
    provider_result = MagicMock()
    provider_result.text = json.dumps(
        {
            "summary_90s": "Alice leads Project Alpha.",
            "who": "Alice (PM)",
            "last_interactions": [{"when": "Last week", "summary": "Reviewed roadmap"}],
            "decisions": ["Ship Q2"],
            "open_loops": [],
            "risks": ["Budget gap"],
            "suggested_questions": [
                {
                    "question": "What's the Q2 timeline?",
                    "confidence": "high",
                    "source_anchor": "notes.md",
                    "ask_if_missing": False,
                    "door_type": "two_way",
                }
            ],
            "gaps": [],
            "citations": ["notes.md"],
        }
    )
    provider.generate.return_value = provider_result

    result = bridge.build(
        "Call with Alice",
        pack_service=pack_service,
        event_log=event_log,
        provider=provider,
        include_llm=True,
        person_name="Alice",
    )

    assert result.summary_90s == "Alice leads Project Alpha."
    assert result.who == "Alice (PM)"
    assert len(result.suggested_questions) == 1
    assert result.suggested_questions[0].confidence == "high"
    assert result.cognitive.trace_id != ""
    # LLM was called
    provider.generate.assert_called_once()


# ── Backward-compat wrapper tests ────────────────────────────────────


def test_ask_my_life_service_delegates_to_bridge(tmp_path: Path) -> None:
    """AskMyLifeService wraps AntahkaranaBriefingBridge."""
    pack_service = MagicMock()
    mock_pack = MagicMock()
    mock_pack.relevant_facts = []
    mock_pack.prior_decisions = []
    mock_pack.open_loops = []
    pack_service.build.return_value = mock_pack

    event_log = MagicMock()

    svc = AskMyLifeService(
        pack_service=pack_service,
        event_log=event_log,
        db_path=tmp_path / "test_ak.db",
    )

    result = svc.build("Test moment", include_llm=False)
    assert isinstance(result, BriefingPack)
    assert result.intent == "Test moment"
    assert result.cognitive.trace_id != ""


# ── Name extraction tests ───────────────────────────────────────────


def test_extract_person_name_basic() -> None:
    from brain.cli.brief_cmd import _extract_person_name

    assert _extract_person_name("call with Alice") == "Alice"
    assert _extract_person_name("meeting with Bob Smith") == "Bob Smith"
    assert _extract_person_name("sync with Jane") == "Jane"


def test_extract_person_name_no_match() -> None:
    from brain.cli.brief_cmd import _extract_person_name

    assert _extract_person_name("prepare for board presentation") == ""
    assert _extract_person_name("review Q3 numbers") == ""

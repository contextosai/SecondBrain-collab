from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from brain.antahkarana.contracts import Impression, LayerID
from brain.antahkarana.loop import CognitiveResult
from brain.chat.antahkarana import (
    build_chat_antahkarana_context,
    infer_antahkarana_priority,
    render_antahkarana_context,
    summarize_antahkarana_result,
)
from brain.obs import RuntimeObservationStore


def test_infer_antahkarana_priority_escalates_urgent_requests() -> None:
    assert infer_antahkarana_priority("production down, fix it immediately") == 0.95
    assert infer_antahkarana_priority("What should I focus on today?") == 0.75
    assert infer_antahkarana_priority("hello") == 0.5


def test_summarize_antahkarana_result_prefers_karma_next_actions() -> None:
    result = CognitiveResult(
        confidence=0.82,
        trace_id="trace-ak-1",
        blocked=False,
        impressions=[
            Impression(
                impulse_id="imp-1",
                layer=LayerID.MANAS,
                outcome="accepted",
                residue={
                    "attention_state": "engaged",
                    "salience": 0.73,
                    "focus": {"payload": {"content": "Roadmap planning"}},
                    "working_memory": {"active_goals": ["ship shared antahkarana bridge"]},
                },
            ),
            Impression(
                impulse_id="imp-2",
                layer=LayerID.AHAMKARA,
                outcome="accepted",
                residue={"identity_context": {"current_themes": ["clarity"]}},
            ),
            Impression(
                impulse_id="imp-3",
                layer=LayerID.BUDDHI,
                outcome="accepted",
                residue={
                    "decision": "direct_answer",
                    "best_next_action": "Fallback next action",
                    "plan": {"strategy": "direct_answer"},
                },
            ),
            Impression(
                impulse_id="imp-4",
                layer=LayerID.KARMA,
                outcome="accepted",
                residue={
                    "action_id": "karma-1",
                    "next_actions": [
                        {
                            "id": "na-1",
                            "description": "Draft the next three milestones",
                            "source": "reflection",
                        }
                    ],
                },
            ),
        ],
    )

    summary = summarize_antahkarana_result(result)

    assert summary["trace_id"] == "trace-ak-1"
    assert summary["next_actions"] == ["Draft the next three milestones"]
    assert summary["cognition_summary"]["headline"] == "Draft the next three milestones"
    assert summary["focus_state"]["focus_content"] == "Roadmap planning"
    assert summary["memory_effects"]["karma_id"] == "karma-1"
    assert summary["runtime_model"]["name"] == "Antahkarana runtime responsibility map"
    assert summary["layer_catalog"]["atman"]["display_name"] == "Witness/Sakshi"
    assert summary["layer_catalog"]["dhyana"]["display_name"] == "Dharana/Dhyana"


def test_render_antahkarana_context_includes_next_actions() -> None:
    rendered = render_antahkarana_context(
        {
            "trace_id": "trace-1",
            "confidence": 0.82,
            "blocked": False,
            "decision": "direct_answer",
            "identity_context": {"values": ["transparency"]},
            "working_memory": {"active_goals": ["ship prompt wiring"]},
            "focus_state": {"focus_content": "Roadmap planning"},
            "next_actions": ["Draft the next three milestones"],
        }
    )

    assert "[Antahkarana]" in rendered
    assert "Use this runtime-responsibility guidance" in rendered
    assert "Vedic-inspired engineering runtime" in rendered
    assert "- decision: direct_answer" in rendered
    assert "- next_actions: Draft the next three milestones" in rendered


def test_build_chat_antahkarana_context_passes_trace_and_runtime_dependencies(
    monkeypatch,
    tmp_path,
) -> None:
    settings = SimpleNamespace(
        paths=SimpleNamespace(
            antahkarana_db_path=Path("/tmp/antahkarana.db"),
            db_path=Path("/tmp/runtime.db"),
        )
    )
    provider = object()
    event_log = SimpleNamespace(db_path=tmp_path / "runtime.db")
    captured: dict[str, object] = {}
    fake_store = object()

    def _fake_build_stack(db_path, config=None, policy_catalog=None, **kwargs):
        _ = (config, policy_catalog)
        captured["stack_db_path"] = db_path
        captured["stack_kwargs"] = kwargs
        return SimpleNamespace(config=SimpleNamespace())

    class _FakeLoop:
        def __init__(self, stack) -> None:
            captured["stack"] = stack

        def process(self, payload, *, trace_id, priority, ctx):
            captured["payload"] = payload
            captured["trace_id"] = trace_id
            captured["priority"] = priority
            captured["ctx"] = ctx
            return CognitiveResult(
                trace_id=trace_id,
                confidence=0.61,
                blocked=False,
                impressions=[],
            )

    class _FakeBridge:
        def __init__(self, store, config=None) -> None:
            captured["bridge_store"] = store
            captured["bridge_config"] = config

        def emit_from_result(self, result, event_log=None):
            captured["bridge_result"] = result
            captured["bridge_event_log"] = event_log
            return ["dec_1"]

    monkeypatch.setattr("brain.antahkarana.builder.build_stack", _fake_build_stack)
    monkeypatch.setattr("brain.antahkarana.loop.CognitiveLoop", _FakeLoop)
    monkeypatch.setattr(
        "brain.antahkarana.decision_bridge.AntahkaranaDecisionBridge",
        _FakeBridge,
    )
    monkeypatch.setattr(
        "brain.decisions.store.RuntimeDecisionStore",
        lambda db_path: fake_store if db_path == Path("/tmp/runtime.db") else None,
    )

    summary, rendered = build_chat_antahkarana_context(
        settings,
        user_input="What should I focus on today?",
        session_id="sess-1",
        provider=provider,
        decision_store=None,
        event_log=event_log,
        callsite="chat.repl.antahkarana",
    )

    assert summary is not None
    assert rendered is not None
    assert summary["decision_record_ids"] == ["dec_1"]
    assert summary["trace_id"].startswith("sess-1:ak:")
    assert captured["stack_db_path"] == Path("/tmp/antahkarana.db")
    assert captured["stack_kwargs"] == {"decision_store": fake_store, "llm_provider": provider}
    assert captured["ctx"] == {
        "llm_provider": provider,
        "decision_store": fake_store,
        "session_id": "sess-1",
        "trace_id": captured["trace_id"],
        "event_log": event_log,
        "callsite": "chat.repl.antahkarana",
    }
    assert captured["bridge_store"] is fake_store
    assert captured["bridge_event_log"] is event_log
    observations = RuntimeObservationStore(event_log).list_recent(limit=5, session_id="sess-1")
    assert [row["event_type"] for row in observations][:2] == [
        "cognition.decision_bridge",
        "cognition.completed",
    ]
    assert observations[1]["trace_id"] == summary["trace_id"]

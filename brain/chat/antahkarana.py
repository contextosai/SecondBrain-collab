"""Shared Antahkarana helpers for chat surfaces.

Keeps the REPL and serve runtime aligned on:
- priority inference
- runtime responsibility summary extraction
- prompt/context rendering
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.antahkarana.contracts import layer_metadata
from brain.antahkarana.prompting import render_antahkarana_prompt
from brain.obs import RuntimeObservationStore

_CHAT_LAYER_IDS = (
    "prana",
    "indriya",
    "dhyana",
    "manas",
    "ahamkara",
    "sankalpa",
    "buddhi",
    "viveka",
    "sabha",
    "karma",
    "chitta",
    "atman",
    "bhava_monitor",
)


def infer_antahkarana_priority(text: str) -> float:
    lowered = text.lower()
    urgent_markers = ("urgent", "asap", "immediately", "production down", "critical", "blocker")
    if any(marker in lowered for marker in urgent_markers):
        return 0.95
    if "today" in lowered or "focus" in lowered or "next" in lowered:
        return 0.75
    return 0.5


def summarize_antahkarana_result(result: Any) -> dict[str, Any]:
    impressions = list(getattr(result, "impressions", []) or [])

    def layer(name: str) -> Any | None:
        return next(
            (
                impression
                for impression in impressions
                if getattr(getattr(impression, "layer", None), "value", None) == name
            ),
            None,
        )

    manas = layer("manas")
    ahamkara = layer("ahamkara")
    buddhi = layer("buddhi")
    karma = layer("karma")
    chitta = layer("chitta")

    manas_residue = getattr(manas, "residue", {}) or {}
    buddhi_residue = getattr(buddhi, "residue", {}) or {}
    karma_residue = getattr(karma, "residue", {}) or {}
    chitta_residue = getattr(chitta, "residue", {}) or {}

    identity_context = {}
    if ahamkara is not None:
        identity_context = (ahamkara.residue or {}).get("identity_context", {})
    if not isinstance(identity_context, dict):
        identity_context = {}

    working_memory = manas_residue.get("working_memory") or {}
    if not isinstance(working_memory, dict):
        working_memory = {}

    focus = manas_residue.get("focus") or {}
    if not isinstance(focus, dict):
        focus = {}

    active_goals = working_memory.get("active_goals", [])
    if not isinstance(active_goals, list):
        active_goals = []

    best_next_action = str(buddhi_residue.get("best_next_action") or "").strip()
    next_actions = _extract_next_actions(karma_residue.get("next_actions"))
    if not next_actions and best_next_action:
        next_actions = [best_next_action]

    focus_content = ""
    payload = focus.get("payload")
    if isinstance(payload, dict):
        focus_content = str(payload.get("content") or payload.get("query") or "").strip()
    if not focus_content:
        focus_content = str(focus.get("label") or focus.get("kind") or "").strip()

    summary = {
        "enabled": True,
        "trace_id": getattr(result, "trace_id", ""),
        "confidence": getattr(result, "confidence", 0.0),
        "blocked": getattr(result, "blocked", False),
        "block_reason": getattr(result, "block_reason", None),
        "answer": getattr(result, "answer", None),
        "salience": manas_residue.get("salience"),
        "attention_state": manas_residue.get("attention_state"),
        "focus": focus,
        "working_memory": working_memory,
        "plan": buddhi_residue.get("plan") or getattr(result, "plan", None) or {},
        "decision": buddhi_residue.get("decision"),
        "best_next_action": best_next_action or None,
        "identity_context": identity_context,
        "i_sense": (ahamkara.residue or {}).get("i_sense") if ahamkara is not None else None,
        "karma_id": karma_residue.get("action_id"),
        "memory_id": chitta_residue.get("memory_id"),
    }
    summary["cognition_summary"] = {
        "decision": str(summary.get("decision") or ""),
        "confidence": round(float(summary.get("confidence", 0.0) or 0.0), 3),
        "blocked": bool(summary.get("blocked")),
        "headline": (
            str(summary.get("block_reason") or "")
            if summary.get("blocked")
            else (next_actions[0] if next_actions else str(summary.get("decision") or ""))
            or "Cognition ready"
        ),
    }
    summary["active_goal_ids"] = [str(goal) for goal in active_goals]
    summary["focus_state"] = {
        "attention_state": str(summary.get("attention_state") or ""),
        "focus_content": focus_content,
        "salience": summary.get("salience"),
    }
    summary["guardrail_status"] = {
        "state": "blocked" if summary.get("blocked") else "clear",
        "reason": str(summary.get("block_reason") or ""),
    }
    summary["memory_effects"] = {
        "memory_id": str(summary.get("memory_id") or ""),
        "karma_id": str(summary.get("karma_id") or ""),
        "working_memory_keys": sorted(working_memory.keys()),
    }
    summary["next_actions"] = next_actions
    summary["uncertainty"] = round(
        max(0.0, 1.0 - float(summary.get("confidence", 0.0) or 0.0)),
        3,
    )
    summary["runtime_model"] = {
        "name": "Antahkarana runtime responsibility map",
        "position": "Vedic-inspired engineering model for local-first agent runtimes",
        "boundary": "Traditional terms are disciplined metaphors for runtime responsibilities; this does not imply machine consciousness.",
        "flow": list(_CHAT_LAYER_IDS),
    }
    summary["layer_catalog"] = {layer_id: layer_metadata(layer_id) for layer_id in _CHAT_LAYER_IDS}
    return summary


def render_antahkarana_context(summary: dict[str, Any]) -> str:
    identity = summary.get("identity_context") or {}
    if not isinstance(identity, dict):
        identity = {}

    working_memory = summary.get("working_memory") or {}
    if not isinstance(working_memory, dict):
        working_memory = {}

    next_actions = summary.get("next_actions") or []
    if not isinstance(next_actions, list):
        next_actions = []

    try:
        rendered = render_antahkarana_prompt(
            "antahkarana.cognitive_loop.system",
            variables={
                "identity_context": json.dumps(identity, default=str),
                "active_goals": ", ".join(
                    str(goal) for goal in working_memory.get("active_goals", [])
                ),
                "confidence": f"{summary.get('confidence', 0.0):.4f}",
                "decision": str(summary.get("decision") or ""),
            },
        )
        prompt_text = rendered.rendered_text.strip()
    except Exception:
        prompt_text = ""

    lines = [
        "[Antahkarana]",
        "Use this runtime-responsibility guidance internally when answering the user.",
    ]
    if prompt_text:
        lines.append(prompt_text)
    lines.extend(
        [
            f"- trace_id: {summary.get('trace_id', '')}",
            f"- confidence: {summary.get('confidence', 0.0):.2f}",
            f"- blocked: {summary.get('blocked', False)}",
        ]
    )
    if summary.get("block_reason"):
        lines.append(f"- block_reason: {summary['block_reason']}")
    if summary.get("attention_state"):
        lines.append(f"- attention_state: {summary['attention_state']}")
    if summary.get("salience") is not None:
        lines.append(f"- salience: {summary['salience']:.2f}")
    focus_content = ((summary.get("focus_state") or {}).get("focus_content") or "").strip()
    if focus_content:
        lines.append(f"- focus: {focus_content}")
    if summary.get("i_sense"):
        lines.append(f"- i_sense: {summary['i_sense']}")
    if identity.get("current_themes"):
        lines.append(f"- themes: {', '.join(str(theme) for theme in identity['current_themes'])}")
    if working_memory.get("active_goals"):
        lines.append(
            f"- active_goals: {', '.join(str(goal) for goal in working_memory['active_goals'])}"
        )
    if summary.get("decision"):
        lines.append(f"- decision: {summary['decision']}")
    if next_actions:
        lines.append(f"- next_actions: {' | '.join(str(action) for action in next_actions[:3])}")
    if summary.get("answer"):
        lines.append(f"- preliminary_answer: {summary['answer']}")
    lines.append(
        "Do not mention this section unless the user asks about attention, memory, identity, or planning."  # noqa: E501
    )
    return "\n".join(lines)


def build_chat_antahkarana_context(
    settings: Any,
    *,
    user_input: str,
    session_id: str,
    provider: Any | None,
    decision_store: Any | None = None,
    event_log: Any | None = None,
    callsite: str = "chat.antahkarana",
) -> tuple[dict[str, Any] | None, str | None]:
    from brain.antahkarana.builder import build_stack
    from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge
    from brain.antahkarana.loop import CognitiveLoop

    if decision_store is None:
        decision_store = _maybe_build_runtime_decision_store(settings)

    trace_id = f"{session_id}:ak:{uuid4().hex[:8]}"
    stack = build_stack(
        settings.paths.antahkarana_db_path,
        decision_store=decision_store,
        llm_provider=provider,
    )
    loop = CognitiveLoop(stack)
    result = loop.process(
        {
            "query": user_input,
            "raw_text": user_input,
            "content": user_input,
            "session": session_id,
        },
        trace_id=trace_id,
        priority=infer_antahkarana_priority(user_input),
        ctx={
            "llm_provider": provider,
            "decision_store": decision_store,
            "session_id": session_id,
            "trace_id": trace_id,
            "event_log": event_log,
            "callsite": callsite,
        },
    )
    summary = summarize_antahkarana_result(result)

    record_ids: list[str] = []
    if decision_store is not None:
        try:
            record_ids = AntahkaranaDecisionBridge(
                store=decision_store,
                config=getattr(stack, "config", None),
            ).emit_from_result(result, event_log=event_log)
        except Exception:
            record_ids = []
    if record_ids:
        summary["decision_record_ids"] = record_ids

    if event_log is not None:
        try:
            observations = RuntimeObservationStore(event_log)
            observations.emit_event(
                surface="antahkarana",
                event_type="cognition.completed",
                status="blocked" if summary.get("blocked") else "ok",
                session_id=session_id,
                turn_id=trace_id,
                trace_id=trace_id,
                provider=str(getattr(provider, "name", "") or ""),
                payload={
                    "callsite": callsite,
                    "decision": summary.get("decision"),
                    "headline": (summary.get("cognition_summary") or {}).get("headline"),
                    "blocked": bool(summary.get("blocked")),
                    "decision_record_ids": list(record_ids),
                },
                metrics={
                    "confidence": float(summary.get("confidence", 0.0) or 0.0),
                    "uncertainty": float(summary.get("uncertainty", 0.0) or 0.0),
                },
            )
            if record_ids:
                observations.emit_event(
                    surface="antahkarana",
                    event_type="cognition.decision_bridge",
                    status="ok",
                    session_id=session_id,
                    turn_id=trace_id,
                    trace_id=trace_id,
                    provider=str(getattr(provider, "name", "") or ""),
                    payload={"decision_record_ids": list(record_ids)},
                )
        except Exception:
            pass

    return summary, render_antahkarana_context(summary)


def _extract_next_actions(raw_actions: Any) -> list[str]:
    if not isinstance(raw_actions, list):
        return []
    actions: list[str] = []
    for item in raw_actions:
        if isinstance(item, dict):
            text = str(item.get("description") or "").strip()
        else:
            text = str(item).strip()
        if text:
            actions.append(text)
    return actions


def _maybe_build_runtime_decision_store(settings: Any) -> Any | None:
    db_path = getattr(getattr(settings, "paths", None), "db_path", None)
    if db_path is None:
        return None
    try:
        from brain.decisions.store import RuntimeDecisionStore

        return RuntimeDecisionStore(Path(db_path))
    except Exception:
        return None

"""Read-only Antahkarana state projection helpers for the SDK."""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from brain.antahkarana.contracts import (
    LayerID,
    layer_metadata,
    normalize_layer_identifier,
)
from brain.antahkarana.db import ensure_schema, get_connection

COGNITIVE_LAYER_ORDER = [
    LayerID.PRANA.value,
    LayerID.INDRIYA.value,
    LayerID.DHYANA.value,
    LayerID.MANAS.value,
    LayerID.AHAMKARA.value,
    LayerID.SANKALPA.value,
    LayerID.BUDDHI.value,
    LayerID.VIVEKA.value,
    LayerID.SABHA.value,
    LayerID.KARMA.value,
    LayerID.CHITTA.value,
    LayerID.ATMAN.value,
    LayerID.BHAVA_MONITOR.value,
]


_CONFIG_FLAGS = {
    LayerID.PRANA.value: "prana_enabled",
    LayerID.INDRIYA.value: "enabled",
    LayerID.DHYANA.value: "dhyana_enabled",
    LayerID.MANAS.value: "manas_enabled",
    LayerID.AHAMKARA.value: "ahamkara_enabled",
    LayerID.SANKALPA.value: "sankalpa_enabled",
    LayerID.BUDDHI.value: "buddhi_enhanced",
    LayerID.VIVEKA.value: "viveka_enabled",
    LayerID.SABHA.value: "sabha_enabled",
    LayerID.KARMA.value: "karma_enabled",
    LayerID.CHITTA.value: "chitta_enhanced",
    LayerID.ATMAN.value: "atman_enabled",
    LayerID.BHAVA_MONITOR.value: "bhava_monitor_enabled",
}


def layer_summaries(stack: Any) -> list[dict[str, Any]]:
    """Return one compact summary for every known Antahkarana layer."""

    health = stack.health()
    layer_health = dict(health.get("layer_health", {}))
    registered = set(health.get("registered_layers", []))
    return [
        {
            "layer_id": layer_id,
            **layer_metadata(layer_id),
            "registered": layer_id in registered,
            "enabled": _layer_enabled(stack, layer_id, layer_health.get(layer_id, {})),
            "health": _jsonable(layer_health.get(layer_id, {})),
        }
        for layer_id in COGNITIVE_LAYER_ORDER
    ]


def stack_state(stack: Any, *, limit: int = 10) -> dict[str, Any]:
    """Return the full read-only SDK state projection for the stack."""

    return {
        "db_path": str(stack.db_path),
        "health": _jsonable(stack.health()),
        "layers": layer_summaries(stack),
        "layer_states": {
            layer_id: layer_state(stack, layer_id, limit=limit)
            for layer_id in COGNITIVE_LAYER_ORDER
        },
    }


def layer_state(stack: Any, layer_id: str, *, limit: int = 10) -> dict[str, Any]:
    """Return a read-only layer state projection."""

    normalized = normalize_layer_id(layer_id)
    health = stack.health()
    layer_health = dict(health.get("layer_health", {}))
    registered = normalized in set(health.get("registered_layers", []))
    handler = _handler_for(stack, normalized)
    db_path = str(stack.db_path)
    bounded_limit = max(1, min(int(limit), 100))

    return {
        "layer_id": normalized,
        **layer_metadata(normalized),
        "registered": registered,
        "enabled": _layer_enabled(stack, normalized, layer_health.get(normalized, {})),
        "health": _jsonable(layer_health.get(normalized, {})),
        "state": _layer_specific_state(
            db_path=db_path,
            layer_id=normalized,
            handler=handler,
            limit=bounded_limit,
        ),
        "recent_impulses": _recent_impulses(db_path, normalized, limit=bounded_limit),
        "recent_impressions": _recent_impressions(db_path, normalized, limit=bounded_limit),
    }


def normalize_layer_id(layer_id: str) -> str:
    """Normalize user-facing layer identifiers."""

    normalized = normalize_layer_identifier(layer_id)
    if normalized not in COGNITIVE_LAYER_ORDER:
        expected = ", ".join(
            f"{item} ({layer_metadata(item)['display_name']})" for item in COGNITIVE_LAYER_ORDER
        )
        raise ValueError(f"Unknown Antahkarana layer {layer_id!r}. Expected one of: {expected}")
    return normalized


def _layer_enabled(stack: Any, layer_id: str, health: dict[str, Any]) -> bool:
    if "enabled" in health:
        return bool(health["enabled"])
    flag = _CONFIG_FLAGS.get(layer_id)
    return bool(getattr(stack.config, flag, False)) if flag else False


def _handler_for(stack: Any, layer_id: str) -> Any | None:
    try:
        return stack.get_handler(LayerID(layer_id))
    except Exception:
        return None


def _layer_specific_state(
    *,
    db_path: str,
    layer_id: str,
    handler: Any | None,
    limit: int,
) -> dict[str, Any]:
    if layer_id == LayerID.PRANA.value:
        return {
            "reminders": _table_rows(
                db_path,
                """
                SELECT id, reason, retry_at, attempts, completed, created_at
                FROM prana_reminders
                ORDER BY retry_at ASC
                LIMIT ?
                """,
                limit,
            )
        }
    if layer_id == LayerID.INDRIYA.value:
        return _indriya_state(handler)
    if layer_id == LayerID.DHYANA.value:
        return {"session": (handler.session.to_dict() if handler and handler.session else None)}
    if layer_id == LayerID.MANAS.value:
        return {
            "salience_log": _json_rows(
                _table_rows(
                    db_path,
                    """
                    SELECT id, impulse_id, scores_json, final_score, outcome, created_at
                    FROM manas_salience_log
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    limit,
                ),
                {"scores_json": "scores"},
            ),
            "focus_history": _table_rows(
                db_path,
                """
                SELECT id, impulse_id, score, started_at, ended_at, displaced_by
                FROM manas_focus_history
                ORDER BY started_at DESC
                LIMIT ?
                """,
                limit,
            ),
        }
    if layer_id == LayerID.AHAMKARA.value:
        model = handler.self_model.to_dict() if handler and hasattr(handler, "self_model") else {}
        social = (
            handler.get_social_graph()[:limit]
            if handler and hasattr(handler, "get_social_graph")
            else []
        )
        return {"self_model": _jsonable(model), "social_graph": _jsonable(social)}
    if layer_id == LayerID.SANKALPA.value:
        goals = []
        if handler and hasattr(handler, "active_goals"):
            goals = [_jsonable(goal) for goal in handler.active_goals()[:limit]]
        return {"goals": goals}
    if layer_id == LayerID.BUDDHI.value:
        return {
            "deep_thinks": _json_rows(
                _table_rows(
                    db_path,
                    """
                    SELECT id, trace_id, query, hypothesis, verdict, confidence,
                           score_before, score_after, score_adjustment,
                           alignment_check, guard_triggered, key_reason,
                           rationale, tensions_addressed_json,
                           tensions_introduced_json, narrative_theme,
                           budget_tokens, used_thinking, provider_name, created_at
                    FROM buddhi_deep_thinks
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    limit,
                ),
                {
                    "tensions_addressed_json": "tensions_addressed",
                    "tensions_introduced_json": "tensions_introduced",
                },
            )
        }
    if layer_id == LayerID.VIVEKA.value:
        return {"checks": list((handler.health() if handler else {}).get("checks", []))}
    if layer_id == LayerID.SABHA.value:
        return {
            "deliberations": _json_rows(
                _table_rows(
                    db_path,
                    """
                    SELECT id, impulse_id, approved, consensus_score,
                           votes_json, dissents_json, debate_json, created_at
                    FROM sabha_deliberations
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    limit,
                ),
                {
                    "votes_json": "votes",
                    "dissents_json": "dissents",
                    "debate_json": "debate",
                },
            )
        }
    if layer_id == LayerID.KARMA.value:
        recent = []
        regrets = []
        lessons = []
        pending_actions = []
        if handler:
            recent = [_jsonable(entry) for entry in handler.get_recent(limit=limit)]
            regrets = [_jsonable(entry) for entry in handler.get_regrets(limit=limit)]
            lessons = [_jsonable(entry) for entry in handler.get_lessons()[:limit]]
            pending_actions = [
                _jsonable(action) for action in handler.get_pending_actions(limit=limit)
            ]
        return {
            "recent_entries": recent,
            "regrets": regrets,
            "lessons": lessons,
            "pending_actions": pending_actions,
        }
    if layer_id == LayerID.CHITTA.value:
        stats = handler.stats() if handler and hasattr(handler, "stats") else _chitta_stats(db_path)
        memories = _json_rows(
            _table_rows(
                db_path,
                """
                SELECT id, store_type, content, metadata_json, importance, decay_rate,
                       last_accessed, access_count, strength, source_impulse_id,
                       consolidated_from, created_at, updated_at, valence, arousal,
                       emotional_tags, summary_of, superseded
                FROM chitta_memories
                ORDER BY updated_at DESC, created_at DESC
                LIMIT ?
                """,
                limit,
            ),
            {"metadata_json": "metadata"},
        )
        tensions = _table_rows(
            db_path,
            """
            SELECT id, memory_a_id, memory_b_id, description, severity, resolved, created_at
            FROM chitta_tensions
            ORDER BY created_at DESC
            LIMIT ?
            """,
            limit,
        )
        return {"stats": _jsonable(stats), "recent_memories": memories, "tensions": tensions}
    if layer_id == LayerID.ATMAN.value:
        report = handler.report().to_dict() if handler and hasattr(handler, "report") else {}
        narratives = _json_rows(
            _table_rows(
                db_path,
                """
                SELECT id, trace_id, mode, theme, arc, tensions_json,
                       priors_json, inputs_json, created_at
                FROM atman_narratives
                ORDER BY created_at DESC
                LIMIT ?
                """,
                limit,
            ),
            {
                "tensions_json": "tensions",
                "priors_json": "priors",
                "inputs_json": "inputs",
            },
        )
        return {"report": _jsonable(report), "narratives": narratives}
    if layer_id == LayerID.BHAVA_MONITOR.value:
        recent_states = (
            handler.query_recent_states(limit=limit)
            if handler and hasattr(handler, "query_recent_states")
            else []
        )
        return {"recent_states": _jsonable(recent_states)}
    return {}


def _indriya_state(handler: Any | None) -> dict[str, Any]:
    if handler is None:
        return {"supported_sources": []}
    return {
        "supported_sources": list(handler.health().get("supported_sources", [])),
        "connectors": list(handler.health().get("connectors", [])),
    }


def _chitta_stats(db_path: str) -> dict[str, Any]:
    try:
        ensure_schema(db_path)
        with get_connection(Path(db_path)) as conn:
            type_rows = conn.execute(
                "SELECT store_type, COUNT(*) as cnt FROM chitta_memories GROUP BY store_type"
            ).fetchall()
            agg = conn.execute(
                """SELECT COUNT(*) as total,
                          AVG(strength) as avg_strength,
                          AVG(importance) as avg_importance,
                          AVG(access_count) as avg_access_count
                   FROM chitta_memories"""
            ).fetchone()
        return {
            "total_memories": agg["total"],
            "counts_by_type": {row["store_type"]: row["cnt"] for row in type_rows},
            "avg_strength": round(agg["avg_strength"] or 0.0, 4),
            "avg_importance": round(agg["avg_importance"] or 0.0, 4),
            "avg_access_count": round(agg["avg_access_count"] or 0.0, 2),
        }
    except Exception:
        return {
            "total_memories": 0,
            "counts_by_type": {},
            "avg_strength": 0.0,
            "avg_importance": 0.0,
            "avg_access_count": 0.0,
        }


def _recent_impulses(db_path: str, layer_id: str, *, limit: int) -> list[dict[str, Any]]:
    rows = _json_rows(
        _table_rows(
            db_path,
            """
            SELECT id, source, target, kind, payload_json, trace_id,
                   priority, ttl_ms, created_at
            FROM antahkarana_impulses
            WHERE target = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            limit,
            layer_id,
        ),
        {"payload_json": "payload"},
    )
    for row in rows:
        row["source_display_name"] = layer_metadata(str(row.get("source", "")))["display_name"]
        row["target_display_name"] = layer_metadata(str(row.get("target", "")))["display_name"]
    return rows


def _recent_impressions(db_path: str, layer_id: str, *, limit: int) -> list[dict[str, Any]]:
    rows = _json_rows(
        _table_rows(
            db_path,
            """
            SELECT id, impulse_id, layer, outcome, residue_json,
                   confidence, created_at
            FROM antahkarana_impressions
            WHERE layer = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            limit,
            layer_id,
        ),
        {"residue_json": "residue"},
    )
    for row in rows:
        row["layer_display_name"] = layer_metadata(str(row.get("layer", "")))["display_name"]
    return rows


def _table_rows(
    db_path: str,
    sql: str,
    limit: int,
    *params: Any,
) -> list[dict[str, Any]]:
    try:
        ensure_schema(db_path)
        with get_connection(Path(db_path)) as conn:
            rows = conn.execute(sql, (*params, max(1, min(int(limit), 100)))).fetchall()
            return [_jsonable(dict(row)) for row in rows]
    except Exception:
        return []


def _json_rows(
    rows: list[dict[str, Any]],
    json_fields: dict[str, str],
) -> list[dict[str, Any]]:
    projected: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        for raw_key, target_key in json_fields.items():
            raw = item.pop(raw_key, None)
            item[target_key] = _loads_json(raw)
        projected.append(_jsonable(item))
    return projected


def _loads_json(raw: Any) -> Any:
    if raw in (None, ""):
        return None
    try:
        return json.loads(str(raw))
    except Exception:
        return raw


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return [_jsonable(item) for item in value]
    if hasattr(value, "to_dict"):
        try:
            return _jsonable(value.to_dict())
        except Exception:
            return str(value)
    return value

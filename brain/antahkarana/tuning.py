"""Safe tunable Antahkarana configuration surface."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from brain.antahkarana.config import AntahkaranaConfig

DEFAULT_TUNING_PATH = Path(__file__).with_name("tuning.yaml")

SALIENCE_WEIGHT_KEYS = (
    "recency",
    "relevance",
    "novelty",
    "urgency",
    "open_loop",
    "goal_align",
)

NUMERIC_BOUNDS: dict[str, tuple[float, float]] = {
    "salience_threshold": (0.05, 0.75),
    "preemption_threshold": (0.50, 0.98),
    "confidence_threshold": (0.05, 0.85),
    "max_oscillations": (0, 8),
    "overload_threshold": (1, 500),
    "default_decay_rate": (0.0, 0.25),
    "min_strength_threshold": (0.0, 0.8),
}


def load_antahkarana_tuning(path: Path | str | None = None) -> dict[str, Any]:
    """Load the repo-level Antahkarana tuning overlay."""
    tuning_path = Path(path) if path is not None else DEFAULT_TUNING_PATH
    if not tuning_path.exists():
        return {}
    payload = yaml.safe_load(tuning_path.read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict):
        return {}
    return coerce_antahkarana_tuning(payload)


def apply_antahkarana_tuning(
    config: AntahkaranaConfig,
    tuning: dict[str, Any] | None,
) -> AntahkaranaConfig:
    """Return a copy of ``config`` with bounded tuning values applied."""
    tuned = deepcopy(config)
    payload = coerce_antahkarana_tuning(tuning or {})
    for field_name in NUMERIC_BOUNDS:
        if field_name not in payload:
            continue
        current = getattr(tuned, field_name)
        value = payload[field_name]
        if isinstance(current, int):
            setattr(tuned, field_name, int(value))
        else:
            setattr(tuned, field_name, float(value))
    if "salience_weights" in payload:
        tuned.salience_weights = dict(payload["salience_weights"])
    return tuned


def config_to_antahkarana_tuning(config: AntahkaranaConfig) -> dict[str, Any]:
    """Project a config into the stable tuning file shape."""
    payload: dict[str, Any] = {
        field_name: getattr(config, field_name) for field_name in NUMERIC_BOUNDS
    }
    payload["salience_weights"] = normalize_salience_weights(config.salience_weights)
    return payload


def coerce_antahkarana_tuning(payload: dict[str, Any]) -> dict[str, Any]:
    """Filter unknown keys and clamp values to the safe lane-owned bounds."""
    coerced: dict[str, Any] = {}
    for key, bounds in NUMERIC_BOUNDS.items():
        if key not in payload:
            continue
        value = _bounded_number(payload[key], bounds=bounds)
        if value is None:
            continue
        coerced[key] = int(value) if key in {"max_oscillations", "overload_threshold"} else value

    weights = payload.get("salience_weights")
    if isinstance(weights, dict):
        coerced["salience_weights"] = normalize_salience_weights(weights)
    return coerced


def normalize_salience_weights(weights: dict[str, Any]) -> dict[str, float]:
    """Return a complete salience-weight map normalized to sum to one."""
    values: dict[str, float] = {}
    for key in SALIENCE_WEIGHT_KEYS:
        raw = weights.get(key, 0.0)
        if isinstance(raw, bool):
            raw = 0.0
        try:
            values[key] = max(0.0, min(1.0, float(raw)))
        except (TypeError, ValueError):
            values[key] = 0.0
    total = sum(values.values())
    if total <= 0:
        values = dict(AntahkaranaConfig().salience_weights)
        total = sum(values.values())
    return {key: round(value / total, 4) for key, value in values.items()}


def _bounded_number(value: Any, *, bounds: tuple[float, float]) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    low, high = bounds
    return round(max(low, min(high, number)), 4)

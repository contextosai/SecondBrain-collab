"""Safe tunable AutoData configuration surface.

This is the *only* file in the AutoData stack that the ``autodata`` autotune
lane is allowed to mutate. All bounds are clamped here so a runaway lane
can't write nonsense thresholds. Mirrors :mod:`brain.antahkarana.tuning`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .contracts import AutoDataConfig

DEFAULT_TUNING_PATH = Path(__file__).with_name("tuning.yaml")

# Each threshold is clamped to [low, high]. The bounds are intentionally
# wider than the paper defaults so the meta-optimizer has room to explore.
ACCEPTANCE_BOUNDS: dict[str, tuple[float, float]] = {
    "weak_avg_max": (0.05, 0.95),
    "weak_max_cap": (0.05, 0.99),
    "strong_avg_min": (0.05, 0.99),
    "strong_avg_max": (0.10, 0.99),
    "gap_min": (0.0, 0.80),
}

# Three canned prompt patches the meta-optimizer can toggle. The text lives
# here so changes are reviewable in source control rather than buried in
# tuning YAML output.
PROMPT_PATCH_TEXT: dict[str, str] = {
    "paper_specific_insight": (
        "\n\nADDITIONAL CHECK: if the question contains specific numeric "
        "experimental results from the source (e.g. accuracy figures), "
        "generalize it to the underlying concept instead — questions tied to "
        "specific numbers don't transfer."
    ),
    "source_unique_knowledge": (
        "\n\nADDITIONAL CHECK: if a strong solver could answer this purely "
        "from training-data background knowledge, the question is too "
        "generic. Reject and produce one that requires a source-unique insight."
    ),
    "criterion_non_redundancy": (
        "\n\nADDITIONAL CHECK: rubric criteria must each test a DIFFERENT "
        "facet of the answer; if two criteria collapse onto the same fact, "
        "merge them or replace one."
    ),
}


# ──────────────────────────────────────────────────────────────────────────────
# Load / apply / project


def load_autodata_tuning(path: Path | str | None = None) -> dict[str, Any]:
    """Load the AutoData tuning overlay from disk."""

    tuning_path = Path(path) if path is not None else DEFAULT_TUNING_PATH
    if not tuning_path.exists():
        return {}
    payload = yaml.safe_load(tuning_path.read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict):
        return {}
    return coerce_autodata_tuning(payload)


def apply_autodata_tuning(
    config: AutoDataConfig,
    tuning: dict[str, Any] | None,
) -> AutoDataConfig:
    """Return a copy of ``config`` with bounded tuning values applied."""

    payload = coerce_autodata_tuning(tuning or {})
    accept_overrides: dict[str, float] = {}
    for field_name, bounds in ACCEPTANCE_BOUNDS.items():
        value = (payload.get("acceptance") or {}).get(field_name)
        if value is None:
            continue
        accept_overrides[field_name] = _clamp(value, bounds=bounds)

    new_acceptance = (
        config.acceptance.model_copy(update=accept_overrides)
        if accept_overrides
        else config.acceptance
    )
    return config.model_copy(update={"acceptance": new_acceptance})


def config_to_autodata_tuning(config: AutoDataConfig) -> dict[str, Any]:
    """Project a config into the stable tuning file shape."""

    return {
        "acceptance": {
            field_name: getattr(config.acceptance, field_name) for field_name in ACCEPTANCE_BOUNDS
        },
        "prompt_patches": {key: False for key in PROMPT_PATCH_TEXT},
    }


def coerce_autodata_tuning(payload: dict[str, Any]) -> dict[str, Any]:
    """Filter unknown keys and clamp values to lane-owned bounds."""

    coerced: dict[str, Any] = {}

    raw_accept = payload.get("acceptance") or {}
    if isinstance(raw_accept, dict):
        clean: dict[str, float] = {}
        for key, bounds in ACCEPTANCE_BOUNDS.items():
            if key not in raw_accept:
                continue
            number = _coerce_number(raw_accept[key])
            if number is None:
                continue
            clean[key] = _clamp(number, bounds=bounds)
        if clean:
            coerced["acceptance"] = clean

    raw_patches = payload.get("prompt_patches") or {}
    if isinstance(raw_patches, dict):
        clean_patches: dict[str, bool] = {}
        for key in PROMPT_PATCH_TEXT:
            if key not in raw_patches:
                continue
            value = raw_patches[key]
            if isinstance(value, bool):
                clean_patches[key] = value
            elif isinstance(value, (int, float)):
                clean_patches[key] = bool(value)
            elif isinstance(value, str):
                clean_patches[key] = value.strip().lower() in {"1", "true", "yes", "on"}
        if clean_patches:
            coerced["prompt_patches"] = clean_patches

    return coerced


def render_challenger_prompt(base_prompt: str, tuning: dict[str, Any] | None) -> str:
    """Append toggled prompt patches to the base challenger prompt."""

    if not tuning:
        return base_prompt
    patches = (tuning or {}).get("prompt_patches") or {}
    if not isinstance(patches, dict):
        return base_prompt
    out = base_prompt
    for key, enabled in patches.items():
        if enabled and key in PROMPT_PATCH_TEXT:
            text = PROMPT_PATCH_TEXT[key]
            if text not in out:  # idempotent
                out = out + text
    return out


def write_autodata_tuning(payload: dict[str, Any], path: Path | str | None = None) -> Path:
    """Write a tuning payload back to disk in canonical form."""

    tuning_path = Path(path) if path is not None else DEFAULT_TUNING_PATH
    canonical = coerce_autodata_tuning(payload)
    # Always emit the full surface so diffs are reviewable.
    full = config_to_autodata_tuning(AutoDataConfig())
    if "acceptance" in canonical:
        full["acceptance"].update(canonical["acceptance"])
    if "prompt_patches" in canonical:
        full["prompt_patches"].update(canonical["prompt_patches"])
    tuning_path.write_text(
        yaml.safe_dump(full, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return tuning_path


# ──────────────────────────────────────────────────────────────────────────────
# Helpers


def _coerce_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp(value: float, *, bounds: tuple[float, float]) -> float:
    low, high = bounds
    return round(max(low, min(high, value)), 4)


__all__ = [
    "ACCEPTANCE_BOUNDS",
    "DEFAULT_TUNING_PATH",
    "PROMPT_PATCH_TEXT",
    "apply_autodata_tuning",
    "coerce_autodata_tuning",
    "config_to_autodata_tuning",
    "load_autodata_tuning",
    "render_challenger_prompt",
    "write_autodata_tuning",
]

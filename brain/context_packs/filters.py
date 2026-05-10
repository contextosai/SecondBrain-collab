"""Composable context-pack filter pipeline.

Filters implement the ContextFilter protocol and are registered by name.
The pipeline runner applies a list of FilterSpec entries (from a DecisionSpec)
in sequence, transforming pack data dicts before injection.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Protocol, runtime_checkable

from brain.decisions.spec import FilterSpec


# ── Protocol ─────────────────────────────────────────────────────────────────


@runtime_checkable
class ContextFilter(Protocol):
    """A single composable filter that transforms pack data."""

    name: str

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]: ...


# ── Filter Implementations ───────────────────────────────────────────────────


class RemovePiiFilter:
    """Strip PII patterns from all string values."""

    name = "remove_pii"

    _PATTERNS = [
        re.compile(r"\b[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b"),
        re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"),
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ]

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        return self._redact(copy.deepcopy(data))

    def _redact(self, obj: Any) -> Any:
        if isinstance(obj, str):
            for pat in self._PATTERNS:
                obj = pat.sub("[REDACTED]", obj)
            return obj
        if isinstance(obj, dict):
            return {k: self._redact(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._redact(v) for v in obj]
        return obj


class PurposeLimitFilter:
    """Drop fields whose purpose_tags don't include the current purpose."""

    name = "purpose_limit"

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        purpose = params.get("purpose", "")
        if not purpose:
            return data
        result = copy.deepcopy(data)
        prefs = result.get("preferences")
        if isinstance(prefs, dict):
            to_remove = []
            for key, val in prefs.items():
                if isinstance(val, dict) and "purpose_tags" in val:
                    tags = val["purpose_tags"]
                    if isinstance(tags, list) and purpose not in tags:
                        to_remove.append(key)
            for key in to_remove:
                del prefs[key]
        return result


class DropHighSensitivityFilter:
    """Remove packs or fields with sensitivity above threshold."""

    name = "drop_high_sensitivity"

    _LEVELS = {"low": 0, "medium": 1, "high": 2}

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        max_level = params.get("max_sensitivity", "medium")
        max_val = self._LEVELS.get(max_level, 1)
        policy = data.get("policy", {})
        if isinstance(policy, dict):
            current = self._LEVELS.get(policy.get("sensitivity", "low"), 0)
            if current > max_val:
                return {}
        return copy.deepcopy(data)


class TruncateTopKFilter:
    """Keep only top-K items in list fields, scored by confidence."""

    name = "truncate_topk"

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        k = int(params.get("k", 10))
        result = copy.deepcopy(data)
        prefs = result.get("preferences")
        if isinstance(prefs, dict):
            scored = []
            for key, val in prefs.items():
                if isinstance(val, dict):
                    score = 0.5
                    conf = val.get("confidence")
                    if isinstance(conf, dict):
                        score = conf.get("score", 0.5)
                    scored.append((key, score))
            scored.sort(key=lambda x: x[1], reverse=True)
            keep = {item[0] for item in scored[:k]}
            result["preferences"] = {key: val for key, val in prefs.items() if key in keep}
        return result


class MinConfidenceGateFilter:
    """Drop preference fields below a minimum confidence score."""

    name = "min_confidence_gate"

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        min_score = float(params.get("min_score", 0.5))
        result = copy.deepcopy(data)
        prefs = result.get("preferences")
        if isinstance(prefs, dict):
            to_remove = []
            for key, val in prefs.items():
                if isinstance(val, dict):
                    conf = val.get("confidence")
                    if isinstance(conf, dict):
                        score = conf.get("score", 1.0)
                        if score < min_score:
                            to_remove.append(key)
            for key in to_remove:
                del prefs[key]
        return result


class MaskIdsFilter:
    """Replace user/entity IDs with opaque tokens."""

    name = "mask_ids"

    _ID_PATTERN = re.compile(
        r"\b(usr_|user_|pref_|camp_|dr_|ev://|pack://|vec://|cons://)[A-Za-z0-9_/@.]+\b"
    )

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        return self._mask(copy.deepcopy(data))

    def _mask(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self._ID_PATTERN.sub("[MASKED_ID]", obj)
        if isinstance(obj, dict):
            return {k: self._mask(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._mask(v) for v in obj]
        return obj


class BucketizeGeoFilter:
    """Generalize granular location strings to region level."""

    name = "bucketize_geo"

    def apply(self, data: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(data)
        self._bucketize(result)
        return result

    def _bucketize(self, obj: Any) -> None:
        if isinstance(obj, dict):
            for key in list(obj.keys()):
                if key in ("geo_raw", "origin_city", "destination_city", "location"):
                    val = obj[key]
                    if isinstance(val, str) and val:
                        obj[key] = val.split(",")[0].strip() if "," in val else val
                else:
                    self._bucketize(obj[key])
        elif isinstance(obj, list):
            for item in obj:
                self._bucketize(item)


# ── Registry + Pipeline ──────────────────────────────────────────────────────

_FILTER_INSTANCES: list[ContextFilter] = [
    RemovePiiFilter(),
    PurposeLimitFilter(),
    DropHighSensitivityFilter(),
    TruncateTopKFilter(),
    MinConfidenceGateFilter(),
    MaskIdsFilter(),
    BucketizeGeoFilter(),
]

FILTER_REGISTRY: dict[str, ContextFilter] = {f.name: f for f in _FILTER_INSTANCES}


def apply_filters(
    data: dict[str, Any],
    filter_specs: list[FilterSpec],
) -> dict[str, Any]:
    """Apply a sequence of filters to pack data, returning the transformed data."""
    result = data
    for spec in filter_specs:
        filt = FILTER_REGISTRY.get(spec.name.value if hasattr(spec.name, "value") else spec.name)
        if filt is not None:
            result = filt.apply(result, spec.params)
    return result

"""Diagnostics helpers for context-pack compilation."""

from __future__ import annotations

import hashlib
import json
from typing import Any

try:
    import yaml as _yaml
except ImportError:  # pragma: no cover - PyYAML is a project dependency
    _yaml = None  # type: ignore[assignment]

from brain.contracts import (
    BudgetReport,
    CompiledPrompt,
    CompilerManifests,
    ContextBlock,
    ContextLedger,
    RuntimeControls,
)
from brain.contracts.paths import registry_contract_path

_CAPABILITY_REGISTRY_FILE = "indriya_capabilities.yaml"
_REGISTRY_RULES_CACHE: list[dict[str, Any]] | None = None
_RECALL_CAPABILITIES = {"vault_search", "graph_query", "decision_lookup"}
_VERIFY_TOKENS = ("verify", "validate", "check", "test", "health", "eval")
_THINK_SUPPORT_TOKENS = ("inspect", "extract", "analyze", "summarize", "compare", "report")
_READ_SENSITIVE_TOKENS = ("memory", "email", "mail", "calendar", "people", "contact")
_APPROVAL_MODE_BY_RISK = {
    "read_safe": "read_only",
    "read_sensitive": "read_only",
    "write_reversible": "local_write",
    "write_external": "network",
    "write_irreversible": "destructive",
}


def metadata_for_capability(
    capability: str,
    *,
    is_read_only: bool,
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    metadata = _infer_capability_metadata(capability, is_read_only=is_read_only)
    override = dict(override or {})
    metadata.update(override)
    risk_level = str(metadata.get("risk_level") or "").strip()
    if "approval_mode" not in override:
        metadata["approval_mode"] = _approval_mode_for_risk(risk_level)
    else:
        metadata.setdefault("approval_mode", _approval_mode_for_risk(risk_level))
    metadata.setdefault("capability_class", _infer_capability_class(capability, is_read_only))
    metadata.setdefault("risk_level", _infer_risk_level(capability, is_read_only))
    metadata.setdefault("transport", "local")
    metadata.setdefault("locality", "local_first")
    metadata.setdefault("preferred_for", [])
    metadata["preferred_for"] = _normalize_string_list(metadata.get("preferred_for"))
    metadata["read_only"] = bool(metadata.get("read_only", is_read_only))
    return metadata


def pack_context_blocks(
    blocks: list[ContextBlock],
    *,
    token_budget_total: int,
    bucket_token_budgets: dict[str, int],
) -> tuple[list[ContextBlock], list[str], list[str]]:
    if not blocks:
        return [], [], []

    total_cap = max(0, int(token_budget_total or 0))
    bucket_caps = {
        str(bucket): max(0, int(limit))
        for bucket, limit in bucket_token_budgets.items()
        if str(bucket).strip()
    }
    if total_cap <= 0:
        return [], [block.block_id for block in blocks], sorted({block.bucket for block in blocks})

    used_total = 0
    by_bucket: dict[str, int] = {}
    kept_ids: set[str] = set()
    dropped_ids: list[str] = []
    truncated_buckets: set[str] = set()

    for block in sorted(blocks, key=lambda row: row.priority, reverse=True):
        cost = _estimate_tokens(block.content)
        bucket_used = by_bucket.get(block.bucket, 0)
        bucket_cap = bucket_caps.get(block.bucket)
        if bucket_cap is not None and bucket_used + cost > bucket_cap:
            dropped_ids.append(block.block_id)
            truncated_buckets.add(block.bucket)
            continue
        if used_total + cost > total_cap:
            dropped_ids.append(block.block_id)
            truncated_buckets.add(block.bucket)
            continue
        by_bucket[block.bucket] = bucket_used + cost
        used_total += cost
        kept_ids.add(block.block_id)

    kept = [block for block in blocks if block.block_id in kept_ids]
    return kept, dropped_ids, sorted(truncated_buckets)


def build_budget_report(
    *,
    total: int,
    compiled_prompt: CompiledPrompt,
    bucket_budgets: dict[str, int],
    dropped_block_ids: list[str],
    truncated_buckets: list[str],
) -> BudgetReport:
    by_bucket: dict[str, int] = {}
    by_bucket["system"] = _estimate_tokens(compiled_prompt.system)
    by_bucket["developer"] = _estimate_tokens(compiled_prompt.developer)
    by_bucket["task"] = _estimate_tokens(compiled_prompt.task)
    for block in compiled_prompt.context_blocks:
        by_bucket[block.bucket] = by_bucket.get(block.bucket, 0) + _estimate_tokens(block.content)

    used = sum(by_bucket.values())
    warnings: list[str] = []
    if used > total:
        warnings.append("compiled_context_exceeds_total_token_budget")
    if dropped_block_ids:
        warnings.append("context_blocks_dropped_to_fit_budget")
    return BudgetReport(
        total=total,
        used=used,
        by_bucket_used=by_bucket,
        by_bucket_budget={str(k): int(v) for k, v in bucket_budgets.items()},
        dropped_block_ids=dropped_block_ids,
        truncated_buckets=truncated_buckets,
        warnings=warnings,
    )


def build_context_ledger(
    *,
    pack_id: str,
    intent: str,
    request_id: str,
    session_id: str | None,
    compiled_prompt: CompiledPrompt,
    manifests: CompilerManifests,
    controls: RuntimeControls,
    budget_report: BudgetReport,
) -> ContextLedger:
    policy_rule_ids = [rule_id for entry in manifests.policy_manifest for rule_id in entry.rule_ids]
    tool_capabilities = [
        capability for entry in manifests.tool_manifest for capability in entry.capabilities
    ]
    evidence_ids = [entry.evidence_id for entry in manifests.evidence_manifest]
    memory_block_ids = [
        block.block_id for block in compiled_prompt.context_blocks if block.bucket == "memory"
    ]
    payload = {
        "pack_id": pack_id,
        "intent": intent,
        "request_id": request_id,
        "compiled_prompt": compiled_prompt.model_dump(mode="json"),
        "manifests": manifests.model_dump(mode="json"),
        "runtime_controls": controls.model_dump(mode="json"),
        "budget_report": budget_report.model_dump(mode="json"),
    }
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return ContextLedger(
        pack_id=pack_id,
        intent=intent,
        request_id=request_id,
        session_id=session_id,
        policy_rule_ids=policy_rule_ids,
        tool_capabilities=tool_capabilities,
        evidence_ids=evidence_ids,
        memory_block_ids=memory_block_ids,
        dropped_block_ids=list(budget_report.dropped_block_ids),
        budget_used_by_bucket=dict(budget_report.by_bucket_used),
        budget_warnings=list(budget_report.warnings),
        context_snapshot_hash=f"sha256:{digest}",
    )


def _registry_rules() -> list[dict[str, Any]]:
    global _REGISTRY_RULES_CACHE
    if _REGISTRY_RULES_CACHE is not None:
        return _REGISTRY_RULES_CACHE
    if _yaml is None:
        _REGISTRY_RULES_CACHE = []
        return _REGISTRY_RULES_CACHE
    try:
        raw = (
            _yaml.safe_load(
                registry_contract_path(_CAPABILITY_REGISTRY_FILE).read_text(encoding="utf-8")
            )
            or {}
        )
    except Exception:
        _REGISTRY_RULES_CACHE = []
        return _REGISTRY_RULES_CACHE
    rules: list[dict[str, Any]] = []
    for item in raw.get("capabilities") or []:
        if isinstance(item, dict) and isinstance(item.get("match"), dict):
            rules.append(item)
    _REGISTRY_RULES_CACHE = rules
    return _REGISTRY_RULES_CACHE


def _registered_capability_metadata(capability: str) -> dict[str, Any]:
    for rule in _registry_rules():
        match = rule.get("match") or {}
        tool_name = str(match.get("tool_name") or "").strip()
        tool_prefix = str(match.get("tool_prefix") or "").strip()
        if tool_name and capability != tool_name:
            continue
        if tool_prefix and not capability.startswith(tool_prefix):
            continue
        metadata = {key: value for key, value in rule.items() if key != "match"}
        metadata.setdefault("source", "registry")
        return metadata
    return {}


def _infer_capability_metadata(capability: str, *, is_read_only: bool) -> dict[str, Any]:
    metadata = _registered_capability_metadata(capability)
    if not metadata:
        metadata = {
            "capability_class": _infer_capability_class(capability, is_read_only),
            "risk_level": _infer_risk_level(capability, is_read_only),
            "transport": "local",
            "locality": "local_first",
            "preferred_for": _infer_preferred_for(capability),
            "source": "inferred",
        }
    metadata = dict(metadata)
    risk_level = str(metadata.get("risk_level") or "").strip()
    metadata["approval_mode"] = _approval_mode_for_risk(risk_level)
    return metadata


def _infer_capability_class(capability: str, is_read_only: bool) -> str:
    lowered = capability.lower()
    if capability in _RECALL_CAPABILITIES or any(
        token in lowered for token in ("memory", "context", "search", "lookup")
    ):
        return "recall"
    if any(token in lowered for token in _VERIFY_TOKENS):
        return "verify"
    if any(token in lowered for token in _THINK_SUPPORT_TOKENS):
        return "think_support"
    if not is_read_only:
        return "act"
    return "observe"


def _infer_risk_level(capability: str, is_read_only: bool) -> str:
    lowered = capability.lower()
    if is_read_only:
        if any(token in lowered for token in _READ_SENSITIVE_TOKENS):
            return "read_sensitive"
        return "read_safe"
    if any(token in lowered for token in ("delete", "destroy", "remove")):
        return "write_irreversible"
    if any(token in lowered for token in ("http", "webhook", "external", "browser")):
        return "write_external"
    return "write_reversible"


def _infer_preferred_for(capability: str) -> list[str]:
    lowered = capability.lower()
    if "memory" in lowered:
        return ["memory"]
    if "search" in lowered or "retrieval" in lowered:
        return ["retrieval"]
    if "graph" in lowered:
        return ["knowledge"]
    if "file" in lowered:
        return ["filesystem"]
    if "http" in lowered:
        return ["api"]
    return []


def _approval_mode_for_risk(risk_level: str) -> str:
    return _APPROVAL_MODE_BY_RISK.get(risk_level, "read_only")


def _normalize_string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item).strip()]
    return []


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)

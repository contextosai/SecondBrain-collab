"""Context Pack compiler to produce governed runtime envelopes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Literal

from brain.contracts import CompilerManifests, CompilerOutputEnvelope
from brain.contracts import CompiledPrompt, ContextBlock
from brain.contracts import (
    EvidenceManifestEntry,
    PolicyManifestEntry,
    RuntimeControls,
    ToolManifestEntry,
)
from brain.policies import GuardrailPolicy, PolicyBundle, PolicyBundleEvaluator
from brain.prompts import PromptStore as _PromptStore

from .compiler_diagnostics import (
    build_budget_report,
    build_context_ledger,
    metadata_for_capability,
    pack_context_blocks,
)
from .schema_v2 import ContextPackV2

_PROMPT_STORE = _PromptStore(allow_overrides=False)


@dataclass(frozen=True)
class CompilerRequest:
    request_id: str
    channel: Literal["chat", "email", "voice"] = "chat"
    raw_user_message: str = ""
    session_id: str | None = None
    recent_events: list[str] = field(default_factory=list)
    token_budget_total: int = 8000
    bucket_token_budgets: dict[str, int] = field(default_factory=dict)


class ContextPackCompiler:
    """Compile a context pack into runtime prompt + manifests controls."""

    def __init__(
        self,
        *,
        policy: GuardrailPolicy,
        capabilities: list[str],
        capability_constraints: dict[str, dict[str, Any]] | None = None,
        capability_metadata: dict[str, dict[str, Any]] | None = None,
        bundle_evaluator: PolicyBundleEvaluator | None = None,
    ):
        self.policy = policy
        self.capabilities = sorted(set(capabilities))
        self.capability_constraints = capability_constraints or {}
        self.capability_metadata = {
            capability: dict(metadata)
            for capability, metadata in (capability_metadata or {}).items()
            if isinstance(metadata, dict)
        }
        self.bundle_evaluator = bundle_evaluator

    def compile(self, pack: ContextPackV2, request: CompilerRequest) -> CompilerOutputEnvelope:
        bundle_eval = self._evaluate_bundle(pack=pack, request=request)
        policy_manifest, approval_gates, prohibitions = self._policy_manifest(bundle_eval)
        tool_manifest = self._tool_manifest(prohibitions)
        evidence_manifest = self._evidence_manifest(pack)

        blocks = self._context_blocks(
            pack=pack,
            request=request,
            policy_manifest=policy_manifest,
            tool_manifest=tool_manifest,
            evidence_manifest=evidence_manifest,
        )
        blocks, dropped_block_ids, truncated_buckets = pack_context_blocks(
            blocks,
            token_budget_total=request.token_budget_total,
            bucket_token_budgets=request.bucket_token_budgets,
        )

        _envelope = _PROMPT_STORE.resolve("grounded.compiler.envelope")
        _envelope_msgs = _envelope.messages or []
        compiled_prompt = CompiledPrompt(
            system=_envelope_msgs[0].content.strip() if len(_envelope_msgs) > 0 else "",
            developer=_envelope_msgs[1].content.strip() if len(_envelope_msgs) > 1 else "",
            task=request.raw_user_message or f"Handle intent: {pack.intent}",
            context_blocks=blocks,
        )

        controls = RuntimeControls(
            must_refuse=[
                f"Requests containing blocked term: {t}" for t in self.policy.blocked_terms
            ],
            must_escalate=[
                "write_action_without_confirmation",
                "missing_required_evidence",
            ],
            approval_gates_active=approval_gates,
            redaction_rules_active=["email", "phone", "ssn", "api_keys"],
        )

        budget_report = build_budget_report(
            total=request.token_budget_total,
            compiled_prompt=compiled_prompt,
            bucket_budgets=request.bucket_token_budgets,
            dropped_block_ids=dropped_block_ids,
            truncated_buckets=truncated_buckets,
        )

        manifests = CompilerManifests(
            policy_manifest=policy_manifest,
            evidence_manifest=evidence_manifest,
            tool_manifest=tool_manifest,
        )
        context_ledger = build_context_ledger(
            pack_id=pack.pack_id,
            intent=pack.intent,
            request_id=request.request_id,
            session_id=request.session_id,
            compiled_prompt=compiled_prompt,
            manifests=manifests,
            controls=controls,
            budget_report=budget_report,
        )

        return CompilerOutputEnvelope(
            compiled_prompt=compiled_prompt,
            manifests=manifests,
            runtime_controls=controls,
            budget_report=budget_report,
            context_ledger=context_ledger,
        )

    def _evaluate_bundle(self, *, pack: ContextPackV2, request: CompilerRequest) -> Any | None:
        if self.bundle_evaluator is None:
            return None
        return self.bundle_evaluator.evaluate(
            intent=pack.intent,
            task="context_pack.compile",
            context={
                "intent": pack.intent,
                "web_mode": pack.web_mode,
                "request": {
                    "request_id": request.request_id,
                    "channel": request.channel,
                    "raw_user_message": request.raw_user_message,
                },
                "pack": {
                    "constraints": pack.constraints,
                    "open_loops": pack.open_loops,
                },
            },
        )

    @staticmethod
    def _policy_manifest(
        bundle_eval: Any | None,
    ) -> tuple[list[PolicyManifestEntry], list[str], set[str]]:
        if bundle_eval is None:
            return [], [], set()
        entries: list[PolicyManifestEntry] = []
        if bundle_eval.active_rule_ids:
            entries.append(
                PolicyManifestEntry(
                    bundle_id="active_set", rule_ids=list(bundle_eval.active_rule_ids)
                )
            )
        approval_gates = sorted(set(bundle_eval.approval_gates))
        prohibitions = set(bundle_eval.prohibitions)
        return entries, approval_gates, prohibitions

    def _tool_manifest(self, prohibitions: set[str]) -> list[ToolManifestEntry]:
        allowed: list[str] = []
        constraints: dict[str, Any] = {}
        metadata: dict[str, dict[str, Any]] = {}
        for capability in self.capabilities:
            if capability not in self.policy.allowed_capabilities:
                continue
            if capability in prohibitions or f"local.{capability}" in prohibitions:
                continue
            allowed.append(capability)
            if capability in self.capability_constraints:
                constraints[capability] = self.capability_constraints[capability]
            metadata[capability] = metadata_for_capability(
                capability,
                is_read_only=capability in self.policy.read_only_capabilities,
                override=self.capability_metadata.get(capability),
            )

        if not allowed:
            return []

        return [
            ToolManifestEntry(
                adapter_id="local",
                capabilities=allowed,
                constraints=constraints,
                capability_metadata=metadata,
            )
        ]

    @staticmethod
    def _evidence_manifest(pack: ContextPackV2) -> list[EvidenceManifestEntry]:
        out: list[EvidenceManifestEntry] = []
        evidence_rows = pack.evidence or pack.relevant_facts
        for idx, fact in enumerate(evidence_rows, 1):
            src = f"{fact.path}::{fact.anchor}"
            digest = hashlib.sha1(f"{src}:{fact.text}".encode("utf-8")).hexdigest()
            out.append(
                EvidenceManifestEntry(
                    evidence_id=f"ev_{idx:03d}",
                    source_id=src,
                    hash=digest,
                )
            )
        return out

    def _context_blocks(
        self,
        *,
        pack: ContextPackV2,
        request: CompilerRequest,
        policy_manifest: list[PolicyManifestEntry],
        tool_manifest: list[ToolManifestEntry],
        evidence_manifest: list[EvidenceManifestEntry],
    ) -> list[ContextBlock]:
        blocks: list[ContextBlock] = []

        blocks.append(
            ContextBlock(
                block_id="business_context",
                bucket="business",
                content=(
                    f"Intent: {pack.intent}. Strategy: {pack.pack_strategy}. "
                    f"Constraints: {', '.join(pack.constraints) or 'none'}. "
                    f"Preferences: {', '.join(pack.preferences) or 'none'}."
                ),
                priority=100,
            )
        )

        for idx, fact in enumerate(pack.durable_facts[:8], 1):
            blocks.append(
                ContextBlock(
                    block_id=f"durable_fact_{idx}",
                    bucket="memory",
                    content=fact.text,
                    provenance_refs=fact.evidence_refs,
                    priority=95 - idx,
                )
            )

        if policy_manifest:
            blocks.append(
                ContextBlock(
                    block_id="policy_manifest",
                    bucket="policy",
                    content=(
                        "Active policy rules: "
                        + ", ".join(rule for m in policy_manifest for rule in m.rule_ids)
                    ),
                    priority=90,
                )
            )

        if tool_manifest:
            tools = ", ".join(tool_manifest[0].capabilities)
            blocks.append(
                ContextBlock(
                    block_id="tool_surface",
                    bucket="tool",
                    content=f"Allowed tools: {tools}",
                    priority=85,
                )
            )

        if pack.prior_decisions:
            blocks.append(
                ContextBlock(
                    block_id="prior_decisions",
                    bucket="memory",
                    content="\n".join(
                        f"- {row.title}: {row.rationale or 'no rationale captured'}"
                        for row in pack.prior_decisions[:6]
                    ),
                    priority=84,
                )
            )

        if pack.open_loops:
            blocks.append(
                ContextBlock(
                    block_id="open_loops",
                    bucket="session",
                    content="\n".join(f"- {row}" for row in pack.open_loops[:8]),
                    priority=83,
                )
            )

        if pack.episode_state:
            blocks.append(
                ContextBlock(
                    block_id="episode_state",
                    bucket="session",
                    content="\n".join(f"- {row.summary}" for row in pack.episode_state[:5]),
                    priority=82,
                )
            )

        if pack.conflicts:
            blocks.append(
                ContextBlock(
                    block_id="conflicts",
                    bucket="memory",
                    content="\n".join(f"- {row.text}" for row in pack.conflicts[:5]),
                    priority=81,
                )
            )

        evidence_rows = pack.evidence or pack.relevant_facts
        for idx, fact in enumerate(evidence_rows[:8], 1):
            evidence_id = (
                evidence_manifest[idx - 1].evidence_id if idx - 1 < len(evidence_manifest) else ""
            )
            blocks.append(
                ContextBlock(
                    block_id=f"evidence_{idx}",
                    bucket="evidence",
                    content=fact.text,
                    provenance_refs=[evidence_id] if evidence_id else [],
                    priority=80 - idx,
                )
            )

        if pack.prior_decisions:
            blocks.append(
                ContextBlock(
                    block_id="memory_decisions",
                    bucket="memory",
                    content="Prior decisions: "
                    + "; ".join(d.title for d in pack.prior_decisions[:6]),
                    priority=70,
                )
            )

        if pack.open_loops:
            blocks.append(
                ContextBlock(
                    block_id="session_open_loops",
                    bucket="session",
                    content="Open loops: " + "; ".join(pack.open_loops[:6]),
                    priority=65,
                )
            )

        if request.recent_events:
            blocks.append(
                ContextBlock(
                    block_id="recent_events",
                    bucket="session",
                    content="Recent events: " + "; ".join(request.recent_events[:8]),
                    priority=60,
                )
            )

        return blocks


def _normalize_scope_values(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple, set)):
        return tuple(str(item) for item in value if str(item).strip())
    return ()


def _extract_bundle_scope(definition: dict[str, Any]) -> dict[str, Any]:
    scope: dict[str, Any] = {}
    source = definition.get("policy_dsl_v2") or definition
    for candidate in (
        definition.get("scope"),
        definition.get("activation"),
        source.get("scope") if isinstance(source, dict) else None,
        source.get("activation") if isinstance(source, dict) else None,
    ):
        if isinstance(candidate, dict):
            scope.update(candidate)
    return scope


def _bundle_matches_scope(
    definition: dict[str, Any],
    *,
    risk_level: str | None = None,
    intents: Iterable[str] | None = None,
) -> bool:
    scope = _extract_bundle_scope(definition)
    if not scope:
        return True

    risk_values = _normalize_scope_values(
        scope.get("risk_tiers") or scope.get("risk_levels") or scope.get("risk")
    )
    if risk_level and risk_values:
        allowed = {item.lower() for item in risk_values}
        if risk_level.lower() not in allowed:
            return False

    intent_values = _normalize_scope_values(
        scope.get("intents") or scope.get("intent_labels") or scope.get("allowed_intents")
    )
    if intent_values and intents:
        allowed_intents = {item.lower() for item in intent_values}
        candidate_intents = {str(item).lower() for item in intents if str(item).strip()}
        if not allowed_intents.intersection(candidate_intents):
            return False

    return True


def load_active_policy_bundles(
    db_path: Path,
    *,
    limit: int = 50,
    risk_level: str | None = None,
    intents: Iterable[str] | None = None,
) -> list[PolicyBundle]:
    """Load active policy bundles from sqlite control-plane table."""
    bundles: list[PolicyBundle] = []
    try:
        from brain.state.db import get_connection

        with get_connection(db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT bundle_id, priority, definition_json
                FROM policy_bundles
                WHERE status = 'active'
                ORDER BY priority DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.OperationalError:
        return []

    for row in rows:
        try:
            definition = json.loads(str(row["definition_json"]))
            if not isinstance(definition, dict):
                continue
            if not _bundle_matches_scope(definition, risk_level=risk_level, intents=intents):
                continue
            payload: dict[str, Any] = dict(definition)
            payload.setdefault("bundle_id", str(row["bundle_id"]))
            payload.setdefault("priority", int(row["priority"]))
            bundles.append(PolicyBundle.from_dict(payload))
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    return bundles


def build_compiler_from_registry(
    *,
    policy: GuardrailPolicy,
    registry: Any,
    bundle_evaluator: PolicyBundleEvaluator | None = None,
) -> ContextPackCompiler:
    """Construct compiler from an AdapterRegistry-like object."""
    caps = sorted(getattr(registry, "capabilities", {}).keys())
    constraints: dict[str, dict[str, Any]] = {}
    get_contract = getattr(registry, "get_contract", None)
    if callable(get_contract):
        for cap in caps:
            contract = get_contract(cap)
            constraints[cap] = dict(getattr(contract, "arg_constraints", {}) or {})

    return ContextPackCompiler(
        policy=policy,
        capabilities=caps,
        capability_constraints=constraints,
        bundle_evaluator=bundle_evaluator,
    )

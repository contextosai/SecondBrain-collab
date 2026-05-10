"""ContextInjector — produces a deterministic InjectionPlan from DecisionSpec + ContextEnvelope.

Pipeline:
  1. Resolve pack refs from envelope via pack_store
  2. Apply filters from DecisionSpec.filters[]
  3. Render injection templates via PackRenderer
  4. Map tool args from pack fields
  5. Build retrieval specs
  6. Estimate token/byte budgets
  7. Return InjectionPlan
"""

from __future__ import annotations

import json
import logging
from typing import Any

from brain.contracts.envelopes import ContextEnvelope
from brain.decisions.spec import DecisionSpec, RenderMode

from .filters import apply_filters
from .injection import (
    InjectionBudgetEstimate,
    InjectionPlan,
    PromptBlock,
    ResolvedToolArgs,
    RetrievalPlan,
    RetrievalPlanKG,
    RetrievalPlanVector,
)
from .renderer import PackRenderer

logger = logging.getLogger(__name__)


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


class ContextInjector:
    """Build a deterministic InjectionPlan from a DecisionSpec + ContextEnvelope.

    The pack_store maps pack ref URIs to their resolved dict data.
    """

    def __init__(self, renderer: PackRenderer | None = None):
        self._renderer = renderer or PackRenderer()

    def build_plan(
        self,
        spec: DecisionSpec,
        envelope: ContextEnvelope,
        pack_store: dict[str, dict[str, Any]],
    ) -> InjectionPlan:
        """Produce a deterministic injection plan.

        Args:
            spec: The DecisionSpec driving injection.
            envelope: ContextEnvelope with pack refs.
            pack_store: Maps pack ref URIs -> resolved pack data dicts.

        Returns:
            InjectionPlan ready for orchestrator consumption.
        """
        resolved_packs = self._resolve_packs(envelope, pack_store)
        filtered_packs = self._apply_filters(resolved_packs, spec)

        system_blocks = self._render_target(spec.injection.system_prompt, filtered_packs)
        dev_blocks = self._render_target(spec.injection.developer_prompt, filtered_packs)
        tool_args = self._resolve_tool_args(spec, filtered_packs)
        retrieval = self._build_retrieval(spec, filtered_packs)
        budgets = self._estimate_budgets(system_blocks, dev_blocks, tool_args)

        return InjectionPlan(
            decision_id=spec.decision_id,
            system_prompt_blocks=system_blocks,
            developer_prompt_blocks=dev_blocks,
            tool_args=tool_args,
            retrieval=retrieval,
            budgets=budgets,
        )

    def _resolve_packs(
        self,
        envelope: ContextEnvelope,
        pack_store: dict[str, dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Resolve pack refs from envelope into data dicts keyed by pack_type."""
        resolved: dict[str, dict[str, Any]] = {}
        for pack_ref in envelope.packs:
            data = pack_store.get(pack_ref.ref)
            if data is not None:
                resolved[pack_ref.pack_type] = data
            else:
                logger.warning(
                    "Pack ref not found in store: %s (%s)",
                    pack_ref.ref,
                    pack_ref.pack_type,
                )
        return resolved

    def _apply_filters(
        self,
        packs: dict[str, dict[str, Any]],
        spec: DecisionSpec,
    ) -> dict[str, dict[str, Any]]:
        """Apply DecisionSpec.filters to each resolved pack."""
        if not spec.filters:
            return packs

        filtered: dict[str, dict[str, Any]] = {}
        for pack_type, data in packs.items():
            result = apply_filters(data, spec.filters)
            if result:
                filtered[pack_type] = result
        return filtered

    def _render_target(
        self,
        target: Any,
        packs: dict[str, dict[str, Any]],
    ) -> list[PromptBlock]:
        """Render injection templates for a prompt target (system or developer)."""
        blocks: list[PromptBlock] = []
        for template in target.templates:
            pack_data = packs.get(template.from_pack, {})
            if not pack_data:
                continue

            render_mode = (
                template.render_as.value
                if hasattr(template.render_as, "value")
                else template.render_as
            )
            if render_mode == RenderMode.OMITTED.value:
                continue

            text = self._renderer.render_template(pack_data, template.selector, render_mode)
            if text:
                block_name = f"{template.from_pack}:{template.selector or 'root'}"
                blocks.append(
                    PromptBlock(
                        name=block_name,
                        text=text,
                        priority=template.priority,
                    )
                )

        blocks.sort(key=lambda b: b.priority, reverse=True)
        return blocks

    def _resolve_tool_args(
        self,
        spec: DecisionSpec,
        packs: dict[str, dict[str, Any]],
    ) -> list[ResolvedToolArgs]:
        """Map pack fields to tool arguments per DecisionSpec mappings."""
        from .renderer import select

        result: list[ResolvedToolArgs] = []
        tool_groups: dict[str, dict[str, Any]] = {}

        for mapping in spec.injection.tool_args.mappings:
            pack_data = packs.get(mapping.from_pack, {})
            if not pack_data:
                continue
            value = select(pack_data, mapping.selector)
            if value is not None:
                tool_groups.setdefault(
                    mapping.to_arg.split(".")[0] if "." in mapping.to_arg else "__default__", {}
                )
                # Group by tool_name if defined on the parent ToolArgsInjection
                # The mapping itself targets a specific tool
                if mapping.to_arg:
                    tool_groups.setdefault(mapping.from_pack, {})[mapping.to_arg] = value

        # Flatten: build one ResolvedToolArgs per tool_name from spec mappings
        seen_tools: dict[str, dict[str, Any]] = {}
        for mapping in spec.injection.tool_args.mappings:
            pack_data = packs.get(mapping.from_pack, {})
            if not pack_data:
                continue
            value = select(pack_data, mapping.selector)
            if value is None:
                continue

            tool_key = mapping.from_pack
            seen_tools.setdefault(tool_key, {})[mapping.to_arg] = value

        for tool_name, args in seen_tools.items():
            result.append(ResolvedToolArgs(tool_name=tool_name, args=args))
        return result

    def _build_retrieval(
        self,
        spec: DecisionSpec,
        packs: dict[str, dict[str, Any]],
    ) -> RetrievalPlan:
        """Build retrieval plan from DecisionSpec.injection.retrieval."""
        from .renderer import select

        vectors: list[RetrievalPlanVector] = []
        for vf in spec.injection.retrieval.vector_filters:
            embedding_ref = ""
            for pack_data in packs.values():
                refs = pack_data.get("embedding_refs", [])
                if isinstance(refs, list):
                    for ref in refs:
                        if isinstance(ref, dict) and ref.get("space") == vf.embedding_space.value:
                            embedding_ref = ref.get("ref", "")
                            break
                if embedding_ref:
                    break

            vectors.append(
                RetrievalPlanVector(
                    embedding_ref=embedding_ref,
                    top_k=vf.top_k,
                    metadata_constraints=vf.metadata_constraints,
                )
            )

        kgs: list[RetrievalPlanKG] = []
        for kf in spec.injection.retrieval.kg_filters:
            resolved_params: dict[str, Any] = {}
            for param_ref in kf.params_from_packs:
                if ":" in param_ref:
                    pack_name, sel = param_ref.split(":", 1)
                    pack_data = packs.get(pack_name, {})
                    val = select(pack_data, sel)
                    if val is not None:
                        resolved_params[sel] = val
            kgs.append(RetrievalPlanKG(query=kf.query_template, params=resolved_params))

        return RetrievalPlan(vector=vectors, kg=kgs)

    def _estimate_budgets(
        self,
        system_blocks: list[PromptBlock],
        dev_blocks: list[PromptBlock],
        tool_args: list[ResolvedToolArgs],
    ) -> InjectionBudgetEstimate:
        prompt_tokens = sum(_estimate_tokens(b.text) for b in system_blocks + dev_blocks)
        tool_bytes = sum(len(json.dumps(t.args, default=str).encode()) for t in tool_args)
        return InjectionBudgetEstimate(
            prompt_tokens_est=prompt_tokens,
            tool_json_bytes_est=tool_bytes,
        )

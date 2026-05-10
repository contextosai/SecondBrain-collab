"""Bridge from ContextOS injection pipeline to kernel CompiledContextItem.

Converts InjectionPlan (context_packs) into list[CompiledContextItem] (kernel)
so the kernel can consume context produced by the compile-inject pipeline.
"""

from __future__ import annotations

from brain.kernel.contracts import CompiledContextItem
from brain.context_packs.injection import InjectionPlan, PromptBlock


def _block_to_item(block: PromptBlock, bucket: str = "system") -> CompiledContextItem:
    """Convert a PromptBlock to a CompiledContextItem for kernel consumption."""
    token_est = max(1, len(block.text) // 4) if block.text else 0
    return CompiledContextItem(
        pack_type=f"{bucket}:{block.name}",
        content={"name": block.name, "bucket": bucket},
        content_text=block.text,
        priority=block.priority,
        token_estimate=token_est,
        provenance_ref="",
        freshness_s=0,
        redaction_applied=[],
    )


def injection_plan_to_compiled_items(plan: InjectionPlan) -> list[CompiledContextItem]:
    """Convert an InjectionPlan to a list of CompiledContextItem for the kernel.

    System and developer prompt blocks become CompiledContextItem instances
    that the kernel can use for context injection.
    """
    items: list[CompiledContextItem] = []
    for block in plan.system_prompt_blocks:
        items.append(_block_to_item(block, bucket="system"))
    for block in plan.developer_prompt_blocks:
        items.append(_block_to_item(block, bucket="developer"))
    return items

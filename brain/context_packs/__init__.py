"""Context Pack generation for grounded responses."""

from .builder import legacy_context_pack_from_v2
from .compiler import (
    CompilerRequest,
    ContextPackCompiler,
    build_compiler_from_registry,
    load_active_policy_bundles,
)
from .contextos_contract import contextos_pack_from_runtime, contextos_pack_hash
from .contextos_schema import ContextOSContextPackV2
from .filters import FILTER_REGISTRY, apply_filters
from .injection import InjectionPlan, PromptBlock
from .injector import ContextInjector
from .kernel_bridge import injection_plan_to_compiled_items
from .renderer import PackRenderer
from .schema import ContextPack, RelevantFact
from .schema_v2 import ContextPackV2
from .service import ContextPackService
from .typed_packs import ContextPackBase, PreferencePack, Purpose

__all__ = [
    "ContextPack",
    "RelevantFact",
    "legacy_context_pack_from_v2",
    "ContextPackV2",
    "ContextPackService",
    "CompilerRequest",
    "ContextPackCompiler",
    "ContextOSContextPackV2",
    "contextos_pack_from_runtime",
    "contextos_pack_hash",
    "build_compiler_from_registry",
    "load_active_policy_bundles",
    "ContextPackBase",
    "PreferencePack",
    "Purpose",
    "InjectionPlan",
    "PromptBlock",
    "PackRenderer",
    "apply_filters",
    "FILTER_REGISTRY",
    "ContextInjector",
    "injection_plan_to_compiled_items",
]

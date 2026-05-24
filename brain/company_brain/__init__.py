"""Company Brain — workspace-scoped substrate on top of SecondBrain.

This package owns:

* deterministic compile output (:mod:`.compiler` + :mod:`.models`),
* per-workspace storage layout (:mod:`.workspace`),
* policy primitives (:mod:`.policies`),
* the substrate adapter (:mod:`.adapters`),
* the compile→substrate mirror (:mod:`.compile_bridge`),
* baseline file storage (:mod:`.store`),
* MCP tool registration (:mod:`.mcp_tools`).

Storage itself is provided by the shared SecondBrain primitives
(``brain.memory.store.MemoryStore`` + ``brain.decisions.catalog.DecisionCatalog``),
rooted at a workspace-scoped directory under
``<state_dir>/company_brain/<workspace_id>/``.
"""

from .adapters import (
    CompanyBrainAdapter,
    EntityMatch,
    GroundedAnswer,
    IngestResult,
    SearchHit,
)
from .compile_bridge import MirrorResult, mirror_report_to_workspace
from .compiler import (
    build_company_brain_capability_bundle,
    compile_company_brain,
    diff_company_brain_reports,
    render_company_brain_diff_markdown,
    render_company_brain_markdown,
    render_company_brain_skill_files,
    write_company_brain_skill_files,
)
from .models import (
    CompanyBrainBaselineInfo,
    CompanyBrainDiffChange,
    CompanyBrainDiffReport,
    CompanyBrainDiffSummary,
    CompanyBrainEntry,
    CompanyBrainReport,
    CompanyBrainSkillDraft,
    CompanyBrainSkillFile,
    CompanyBrainSkillWriteResult,
    CompanyBrainSummary,
)
from .policies import (
    SensitivityAssessment,
    SensitivityLevel,
    SourceAuthority,
    authority_for,
    authority_weight,
    classify_sensitivity,
)
from .store import (
    company_brain_baseline_dir,
    list_company_brain_baselines,
    load_company_brain_baseline,
    save_company_brain_baseline,
)
from .workspace import (
    CompanyBrainWorkspaceConfig,
    CompanyBrainWorkspaceRegistry,
    ensure_workspace_storage,
    workspace_knowledge_db,
    workspace_memory_db,
    workspace_metadata,
    workspace_storage_dir,
    workspace_vector_root,
)

__all__ = [
    "CompanyBrainAdapter",
    "CompanyBrainBaselineInfo",
    "CompanyBrainDiffChange",
    "CompanyBrainDiffReport",
    "CompanyBrainDiffSummary",
    "CompanyBrainEntry",
    "CompanyBrainReport",
    "CompanyBrainSkillDraft",
    "CompanyBrainSkillFile",
    "CompanyBrainSkillWriteResult",
    "CompanyBrainSummary",
    "CompanyBrainWorkspaceConfig",
    "CompanyBrainWorkspaceRegistry",
    "EntityMatch",
    "GroundedAnswer",
    "IngestResult",
    "MirrorResult",
    "SearchHit",
    "SensitivityAssessment",
    "SensitivityLevel",
    "SourceAuthority",
    "authority_for",
    "authority_weight",
    "build_company_brain_capability_bundle",
    "classify_sensitivity",
    "compile_company_brain",
    "company_brain_baseline_dir",
    "diff_company_brain_reports",
    "ensure_workspace_storage",
    "list_company_brain_baselines",
    "load_company_brain_baseline",
    "mirror_report_to_workspace",
    "render_company_brain_diff_markdown",
    "render_company_brain_markdown",
    "render_company_brain_skill_files",
    "save_company_brain_baseline",
    "workspace_knowledge_db",
    "workspace_memory_db",
    "workspace_metadata",
    "workspace_storage_dir",
    "workspace_vector_root",
    "write_company_brain_skill_files",
]

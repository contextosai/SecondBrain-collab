"""Mirror compile reports into the shared SecondBrain substrate.

The legacy :func:`compile_company_brain` writes its operating map and skill
drafts to the standalone :mod:`brain.company_brain.datastore`. This module
adds a non-destructive mirror that ALSO writes the same entries into the
shared substrate via :class:`brain.company_brain.adapters.CompanyBrainAdapter`:

* ``process`` / ``policy`` / open-loop entries → :class:`LongTermMemory`
  tagged with ``workspace_id`` + source authority + sensitivity (so
  ``sb company-brain answer`` and the FastAPI / MCP search surfaces can find
  them).
* ``decision`` entries → :class:`DecisionCatalog` records under the canonical
  ``company.*`` namespace (so existing ``sb decisions`` tooling sees them).

The mirror is intentionally additive: the legacy datastore is untouched,
existing tests keep passing, and callers opt in via the new
``--mirror-to-workspace`` flag.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterable

from .adapters import CompanyBrainAdapter, IngestResult
from .models import CompanyBrainEntry, CompanyBrainReport

logger = logging.getLogger(__name__)


# Map CompanyBrainEntry.kind → canonical source kind understood by the policies module.
_KIND_TO_SOURCE: dict[str, str] = {
    "process": "doc",
    "policy": "policy",
    "decision": "decision",
    "open_loop": "issue",
}

# Map CompanyBrainEntry.kind → canonical company.* decision key for the catalog.
_KIND_TO_DECISION_KEY: dict[str, str] = {
    "decision": "company.knowledge.promotion",
    "process": "company.knowledge.promotion",
    "policy": "company.retrieval.policy",
    "open_loop": "company.knowledge.promotion",
}


@dataclass(frozen=True)
class MirrorResult:
    """Outcome of mirroring a compile report into the substrate."""

    workspace_id: str
    entries_ingested: int
    decisions_recorded: int
    dedup_hits: int
    skipped: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "workspace_id": self.workspace_id,
            "entries_ingested": self.entries_ingested,
            "decisions_recorded": self.decisions_recorded,
            "dedup_hits": self.dedup_hits,
            "skipped": list(self.skipped),
        }


def mirror_report_to_workspace(
    report: CompanyBrainReport,
    adapter: CompanyBrainAdapter,
    *,
    record_decisions: bool = True,
) -> MirrorResult:
    """Mirror every entry in ``report`` into the workspace substrate.

    Each entry becomes a :class:`SourceEvidenceUnit` plus an idempotent
    :class:`LongTermMemory` row (dedup is content-hash based, so re-running
    ``sb company-brain compile --mirror-to-workspace`` is a no-op on stable
    inputs). Decisions additionally land in :class:`DecisionCatalog` under
    the canonical ``company.*`` namespace.

    Returns a :class:`MirrorResult` summarising the run.
    """
    entries_ingested = 0
    decisions_recorded = 0
    dedup_hits = 0
    skipped: list[str] = []

    for entry in report.operating_map:
        try:
            result = _mirror_entry(entry, adapter)
        except Exception as exc:  # never let one bad entry break the run
            logger.warning("mirror_entry failed for %s: %s", entry.entry_id, exc)
            skipped.append(entry.entry_id)
            continue
        entries_ingested += 1
        if result.dedup_hit:
            dedup_hits += 1
        if record_decisions and entry.kind == "decision":
            try:
                adapter.record_decision(
                    decision_key=_KIND_TO_DECISION_KEY.get(
                        entry.kind, "company.knowledge.promotion"
                    ),
                    title=entry.title,
                    rationale=entry.summary or entry.body or None,
                    impacted_entities=list(entry.tags),
                    source_path=entry.source_path,
                    line_no=entry.line,
                )
                decisions_recorded += 1
            except Exception as exc:  # decisions are best-effort
                logger.warning("decision-mirror failed for %s: %s", entry.entry_id, exc)

    return MirrorResult(
        workspace_id=adapter.workspace.workspace_id,
        entries_ingested=entries_ingested,
        decisions_recorded=decisions_recorded,
        dedup_hits=dedup_hits,
        skipped=tuple(skipped),
    )


def _mirror_entry(entry: CompanyBrainEntry, adapter: CompanyBrainAdapter) -> IngestResult:
    source_kind = _KIND_TO_SOURCE.get(entry.kind, "doc")
    content = _entry_text(entry)
    anchor = entry.anchor or f"{entry.source_path}:{entry.line}"
    return adapter.ingest_source(
        source_ref=entry.source_path or entry.entry_id,
        source_kind=source_kind,
        content=content,
        anchor=anchor,
        entities=_entities(entry),
        extra_metadata={
            "company_brain_entry_id": entry.entry_id,
            "company_brain_kind": entry.kind,
            "company_brain_line": entry.line,
            "company_brain_owner": entry.owner,
        },
        promote_to_memory=True,
    )


def _entry_text(entry: CompanyBrainEntry) -> str:
    """Concatenate the canonical fields used for retrieval into one blob."""
    parts: list[str] = []
    if entry.title.strip():
        parts.append(f"# {entry.title.strip()}")
    if entry.summary.strip():
        parts.append(entry.summary.strip())
    if entry.body.strip() and entry.body.strip() != entry.summary.strip():
        parts.append(entry.body.strip())
    return "\n\n".join(parts)


def _entities(entry: CompanyBrainEntry) -> Iterable[str]:
    # Tags + signals double as a lightweight entity hint for the memory store.
    out: list[str] = []
    for value in [*entry.tags, *entry.signals]:
        if isinstance(value, str) and value.strip():
            out.append(value.strip())
    if entry.owner:
        out.append(entry.owner)
    return out


__all__ = [
    "MirrorResult",
    "mirror_report_to_workspace",
]

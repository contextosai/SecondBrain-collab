"""Search and context-pack assembly for the standalone Company Brain DB."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from brain.context_packs.schema_v2 import (
    ConflictItemV2,
    ContextPackV2,
    DecisionRef,
    DurableFactV2,
    RelevantFactV2,
)
from brain.contracts.envelopes import now_iso
from brain.memory.scoring import adaptive_lexical_score, combine_scores

from .datastore import CompanyBrainDataStore
from .models import (
    CompanyBrainEvidenceReceipt,
    CompanyBrainKnowledgeAtom,
    CompanyBrainSearchHit,
    CompanyBrainSearchResult,
)
from .review import review_company_brain_hits

_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_/-]{1,64}")
_CONTEXT_PROVENANCE = "company_brain.standalone_datastore"


def search_company_brain(
    store: CompanyBrainDataStore,
    query: str,
    *,
    workspace_id: str | None = None,
    kind: str | None = None,
    limit: int = 10,
) -> CompanyBrainSearchResult:
    """Search normalized Company Brain atoms stored in the standalone DB."""
    normalized_query = query.strip()
    bounded_limit = max(1, min(int(limit), 50))
    if not store.status().initialized:
        return CompanyBrainSearchResult(
            query=normalized_query,
            workspace_id=workspace_id,
            kind=kind,
            limit=bounded_limit,
        )

    terms = _query_terms(normalized_query)
    fts_hits = {
        hit.atom.atom_id: hit
        for hit in store.search_knowledge_atoms_fts(
            normalized_query,
            workspace_id=workspace_id,
            kind=kind,
            limit=1000,
        )
    }
    atoms = (
        [hit.atom for hit in fts_hits.values()]
        if fts_hits
        else store.list_knowledge_atoms(
            workspace_id=workspace_id,
            kind=kind,
            limit=1000,
        )
    )
    hits: list[CompanyBrainSearchHit] = []
    for atom in atoms:
        fts_hit = fts_hits.get(atom.atom_id)
        score, matched_terms = _score_atom(
            atom,
            normalized_query,
            terms,
            fts_score=fts_hit.score if fts_hit else None,
        )
        if terms and not matched_terms and fts_hit is None:
            continue
        source_document = (
            store.get_source_document(atom.source_document_id) if atom.source_document_id else None
        )
        evidence_receipts = [
            receipt
            for receipt_id in _dedupe([*atom.evidence_receipt_ids, *atom.receipt_ids])
            if (receipt := store.get_evidence_receipt(receipt_id)) is not None
        ]
        hits.append(
            CompanyBrainSearchHit(
                atom=atom,
                score=round(score, 4),
                matched_terms=matched_terms,
                source_document=source_document,
                evidence_receipts=evidence_receipts,
            )
        )

    hits.sort(key=lambda hit: (-hit.score, hit.atom.updated_at, hit.atom.atom_id))
    selected = hits[:bounded_limit]
    return CompanyBrainSearchResult(
        query=normalized_query,
        workspace_id=workspace_id,
        kind=kind,
        limit=bounded_limit,
        hit_count=len(selected),
        hits=selected,
    )


def build_company_brain_context_pack(
    store: CompanyBrainDataStore,
    task: str,
    *,
    workspace_id: str | None = None,
    kind: str | None = None,
    limit: int = 8,
    token_budget: int = 2000,
) -> ContextPackV2:
    """Compile task-scoped context from the standalone Company Brain DB."""
    result = search_company_brain(
        store,
        task,
        workspace_id=workspace_id,
        kind=kind,
        limit=limit,
    )
    relevant_facts: list[RelevantFactV2] = []
    durable_facts: list[DurableFactV2] = []
    evidence: list[RelevantFactV2] = []
    prior_decisions: list[DecisionRef] = []
    open_loops: list[str] = []
    review = review_company_brain_hits(task, result.hits)

    for hit in result.hits:
        atom = hit.atom
        text = _atom_text(atom)
        path = _atom_path(atom, hit.evidence_receipts)
        relevant_facts.append(
            RelevantFactV2(
                path=path,
                anchor=atom.atom_id,
                text=text,
                score=hit.score,
                provenance=_CONTEXT_PROVENANCE,
            )
        )
        durable_facts.append(
            DurableFactV2(
                memory_id=atom.atom_id,
                category=atom.kind,
                text=text,
                score=hit.score,
                evidence_refs=[receipt.receipt_id for receipt in hit.evidence_receipts],
                provenance=_CONTEXT_PROVENANCE,
            )
        )
        if atom.kind == "decision":
            prior_decisions.append(
                DecisionRef(
                    decision_id=atom.atom_id,
                    title=atom.title,
                    rationale=atom.statement or atom.content or None,
                    source_path=path,
                )
            )
        elif atom.kind == "open_loop":
            open_loops.append(text)
        for receipt in hit.evidence_receipts:
            evidence.append(
                RelevantFactV2(
                    path=_receipt_path(receipt),
                    anchor=receipt.receipt_id,
                    text=receipt.excerpt or receipt.text_span or receipt.evidence_hash,
                    score=receipt.confidence,
                    provenance="company_brain.evidence_receipt",
                )
            )

    pack = ContextPackV2(
        pack_id=_stable_id("company-brain-context", task, workspace_id or "", kind or ""),
        created_at=now_iso(),
        intent=task,
        constraints=[
            "Use Company Brain evidence from the standalone datastore.",
            "Treat unsupported claims as inference, not fact.",
        ],
        durable_facts=durable_facts,
        relevant_facts=relevant_facts,
        prior_decisions=prior_decisions,
        open_loops=open_loops,
        evidence=evidence,
        conflicts=[
            ConflictItemV2(
                artifact_id=f"{item['item_a']}:{item['item_b']}",
                text=item["description"],
                score=1.0,
            )
            for item in review.contradictions
        ],
        pack_strategy="company_brain_standalone",
        allowed_actions=[],
        success_criteria=[
            "Answer with source-backed Company Brain facts.",
            "Preserve source paths, anchors, and evidence receipts.",
        ],
        policy_controls={
            "standalone_datastore": True,
            "db_path": str(store.db_path),
            "workspace_id": workspace_id,
            "kind": kind,
            "max_hits": limit,
            "evidence_review": review.model_dump(mode="json"),
        },
        web_mode="off",
    )
    pack.enforce_budget(max(200, int(token_budget)))
    return pack


def render_company_brain_search_markdown(result: CompanyBrainSearchResult) -> str:
    """Render a compact Markdown search report."""
    lines = [
        f"# Company Brain Search: {result.query or '*'}",
        "",
        f"- Hits: {result.hit_count}",
    ]
    if result.workspace_id:
        lines.append(f"- Workspace: `{result.workspace_id}`")
    if result.kind:
        lines.append(f"- Kind: `{result.kind}`")
    lines.append("")
    for idx, hit in enumerate(result.hits, start=1):
        atom = hit.atom
        lines.extend(
            [
                f"## {idx}. {atom.title or atom.atom_id}",
                "",
                f"- Kind: `{atom.kind}`",
                f"- Score: `{hit.score:.4f}`",
                f"- Source: `{_atom_path(atom, hit.evidence_receipts)}`",
                f"- Matched: {', '.join(hit.matched_terms) if hit.matched_terms else '*'}",
                "",
                atom.statement or atom.content,
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def render_company_brain_context_markdown(pack: ContextPackV2) -> str:
    """Render a Company Brain context pack as agent-readable Markdown."""
    lines = [
        f"# Company Brain Context: {pack.intent}",
        "",
        f"- Pack: `{pack.pack_id}`",
        f"- Strategy: `{pack.pack_strategy}`",
        f"- Facts: {len(pack.relevant_facts)}",
        f"- Evidence: {len(pack.evidence)}",
        "",
        "## Relevant Facts",
        "",
    ]
    for fact in pack.relevant_facts:
        lines.extend(
            [
                f"- `{fact.path}` score={fact.score:.4f}",
                f"  {fact.text}",
            ]
        )
    if pack.prior_decisions:
        lines.extend(["", "## Decisions", ""])
        for decision in pack.prior_decisions:
            lines.append(f"- `{decision.decision_id}` {decision.title}")
    if pack.open_loops:
        lines.extend(["", "## Open Loops", ""])
        for item in pack.open_loops:
            lines.append(f"- {item}")
    if pack.evidence:
        lines.extend(["", "## Evidence", ""])
        for item in pack.evidence:
            lines.append(f"- `{item.path}` {item.text}")
    return "\n".join(lines).rstrip() + "\n"


def _query_terms(query: str) -> list[str]:
    return _dedupe(token.lower() for token in _TOKEN_RE.findall(query) if len(token) > 2)


def _score_atom(
    atom: CompanyBrainKnowledgeAtom,
    query: str,
    terms: list[str],
    *,
    fts_score: float | None = None,
) -> tuple[float, list[str]]:
    fields = {
        "title": atom.title.lower(),
        "statement": atom.statement.lower(),
        "content": atom.content.lower(),
        "tags": " ".join(atom.tags).lower(),
        "entities": " ".join(atom.entities).lower(),
        "metadata": " ".join(str(value) for value in atom.metadata.values()).lower(),
    }
    raw_lexical = 0.0
    entity_boost = 0.0
    matched: set[str] = set()
    phrase = query.lower().strip()
    if phrase:
        if phrase in fields["title"]:
            raw_lexical += 8.0
            matched.add(phrase)
        elif phrase in fields["statement"] or phrase in fields["content"]:
            raw_lexical += 4.0
            matched.add(phrase)
        elif phrase in fields["metadata"]:
            raw_lexical += 1.5
            matched.add(phrase)
    for term in terms:
        if term in fields["title"]:
            raw_lexical += 3.0
            matched.add(term)
        if term in fields["statement"] or term in fields["content"]:
            raw_lexical += 1.5
            matched.add(term)
        if term in fields["tags"] or term in fields["entities"]:
            raw_lexical += 1.0
            entity_boost += 0.2
            matched.add(term)
        if term in fields["metadata"]:
            raw_lexical += 0.5
            matched.add(term)
    if not terms:
        raw_lexical = 1.0
        matched.add("*")
    elif fts_score is not None and not matched:
        matched.update(terms)
    confidence_signal = max(
        0.0,
        min(1.0, (atom.confidence_score + atom.freshness_score) / 2.0),
    )
    lexical_score = (
        max(0.0, min(1.0, fts_score))
        if fts_score is not None
        else adaptive_lexical_score(raw_lexical, query)
    )
    score = combine_scores(
        semantic=confidence_signal,
        lexical=lexical_score,
        entity_boost=min(1.0, entity_boost),
    )
    return score, sorted(matched)


def _atom_text(atom: CompanyBrainKnowledgeAtom) -> str:
    prefix = f"[{atom.kind}] " if atom.kind else ""
    title = atom.title.strip()
    body = (atom.statement or atom.content).strip()
    return f"{prefix}{title}: {body}" if title and body else f"{prefix}{title or body}"


def _atom_path(
    atom: CompanyBrainKnowledgeAtom,
    evidence_receipts: list[CompanyBrainEvidenceReceipt],
) -> str:
    if evidence_receipts:
        return _receipt_path(evidence_receipts[0])
    source_path = str(atom.metadata.get("source_path") or "")
    line = atom.metadata.get("line")
    return f"{source_path}:{line}" if source_path and line else source_path or atom.atom_id


def _receipt_path(receipt: CompanyBrainEvidenceReceipt) -> str:
    if receipt.line_start is not None:
        return f"{receipt.source_path}:{receipt.line_start}"
    return receipt.source_path or receipt.source_uri or receipt.receipt_id


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _stable_id(*parts: object) -> str:
    raw = "\x1f".join(str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

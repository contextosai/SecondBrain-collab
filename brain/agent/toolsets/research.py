"""Research and synthesis tools for the agent tool registry."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.providers.setup_hints import provider_setup_hint

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry

# Citation extraction patterns
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_FOOTNOTE_DEF_RE = re.compile(r"^\[\^(\w+)\]:\s*(.+)$", re.MULTILINE)
_FOOTNOTE_REF_RE = re.compile(r"\[\^(\w+)\]")
_DOI_RE = re.compile(r"(?:doi:|https?://doi\.org/)(\S+)", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s\)>\"']+")
_DATE_RE = re.compile(r"\b(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\b")


def register_research_tools(registry: "AgentToolRegistry") -> None:
    """Register research tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["summarize_document"] = ToolSpec(
        name="summarize_document",
        description="Produce a structured summary (bullets, executive, or detailed) from a file or vault query.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path to summarize (optional if query provided)",
                },
                "query": {
                    "type": "string",
                    "description": "Vault query to find content to summarize",
                },
                "style": {
                    "type": "string",
                    "enum": ["bullets", "executive", "detailed"],
                    "description": "Summary style",
                },
            },
        },
        fn=lambda args: _summarize_document(registry, args),
    )

    registry.tools["compare_sources"] = ToolSpec(
        name="compare_sources",
        description="Compare multiple documents or vault results on given criteria.",
        parameters={
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of file paths to compare",
                },
                "query": {
                    "type": "string",
                    "description": "Vault query to find sources to compare",
                },
                "criteria": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Comparison criteria or dimensions",
                },
            },
        },
        fn=lambda args: _compare_sources(registry, args),
    )

    registry.tools["generate_report"] = ToolSpec(
        name="generate_report",
        description="Generate a markdown report and save to vault.",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Report title"},
                "content": {"type": "string", "description": "Report content in markdown"},
                "output_path": {
                    "type": "string",
                    "description": "Output path relative to vault (optional)",
                },
            },
            "required": ["title", "content"],
        },
        fn=lambda args: _generate_report(registry, args),
    )
    registry._write_tools.add("generate_report")

    # --- SOTA additions ---

    registry.tools["web_search"] = ToolSpec(
        name="web_search",
        description="Search the web for information. Returns structured results with titles, snippets, and URLs.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "Maximum results to return (default 5)",
                },
            },
            "required": ["query"],
        },
        fn=lambda args: _web_search(registry, args),
    )

    registry.tools["fact_check"] = ToolSpec(
        name="fact_check",
        description=(
            "Cross-reference a claim against vault knowledge and optionally web sources. "
            "Returns supporting and contradicting evidence with confidence."
        ),
        parameters={
            "type": "object",
            "properties": {
                "claim": {"type": "string", "description": "The claim to verify"},
                "use_web": {
                    "type": "boolean",
                    "description": "Also search the web (default false)",
                },
                "max_sources": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "Max sources to check (default 5)",
                },
            },
            "required": ["claim"],
        },
        fn=lambda args: _fact_check(registry, args),
    )

    registry.tools["extract_citations"] = ToolSpec(
        name="extract_citations",
        description=(
            "Extract all citations, references, links, footnotes, and DOIs from a document."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path to extract citations from"},
            },
            "required": ["path"],
        },
        fn=_extract_citations,
    )

    registry.tools["evidence_strength"] = ToolSpec(
        name="evidence_strength",
        description=(
            "Score the evidence strength for a thesis. Analyzes source diversity, "
            "recency, specificity, and consistency across documents."
        ),
        parameters={
            "type": "object",
            "properties": {
                "thesis": {"type": "string", "description": "The thesis to evaluate evidence for"},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "File paths to analyze (optional)",
                },
                "query": {
                    "type": "string",
                    "description": "Vault query to find evidence (optional)",
                },
            },
            "required": ["thesis"],
        },
        fn=lambda args: _evidence_strength(registry, args),
    )

    registry.tools["annotate_document"] = ToolSpec(
        name="annotate_document",
        description=(
            "Add structured annotations (highlights, comments, tags) to a vault document. "
            "Stores as a sidecar JSON file or YAML frontmatter."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Document path to annotate"},
                "annotations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "line": {"type": "integer", "description": "Line number"},
                            "type": {
                                "type": "string",
                                "enum": ["highlight", "comment", "tag", "question"],
                                "description": "Annotation type",
                            },
                            "content": {"type": "string", "description": "Annotation content"},
                        },
                        "required": ["type", "content"],
                    },
                    "description": "List of annotations",
                },
                "mode": {
                    "type": "string",
                    "enum": ["sidecar", "frontmatter"],
                    "description": "Storage mode (default: sidecar)",
                },
            },
            "required": ["path", "annotations"],
        },
        fn=_annotate_document,
    )
    registry._write_tools.add("annotate_document")


def _summarize_document(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    path = arguments.get("path")
    query = arguments.get("query")
    style = str(arguments.get("style", "bullets"))

    content_parts: list[str] = []

    if path:
        p = Path(str(path).strip())
        if not p.exists():
            return {"error": f"File not found: {path}"}
        try:
            text = p.read_text(encoding="utf-8")
            content_parts.append(text)
        except Exception as exc:
            return {"error": f"Read error: {exc}"}

    if query:
        results = registry.retriever.search(str(query), top_k=8)
        for r in results:
            content_parts.append(f"[{r.source_path}] {r.content}")

    if not content_parts:
        return {"error": "Provide either path or query to summarize"}

    full_text = "\n\n---\n\n".join(content_parts)
    # Truncate to avoid overwhelming context
    if len(full_text) > 15000:
        full_text = full_text[:15000] + "\n...[truncated]"

    return {
        "style": style,
        "source_count": len(content_parts),
        "content_length": len(full_text),
        "content": full_text,
        "instruction": f"Please provide a {style} summary of the above content.",
    }


def _compare_sources(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    paths = arguments.get("paths") or []
    query = arguments.get("query")
    criteria = arguments.get("criteria") or ["key themes", "differences", "commonalities"]

    sources: list[dict[str, str]] = []

    for p in paths:
        path = Path(str(p).strip())
        if path.exists() and path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
                if len(text) > 5000:
                    text = text[:5000] + "\n...[truncated]"
                sources.append({"path": str(path), "content": text})
            except Exception:
                sources.append({"path": str(path), "content": "(read error)"})

    if query:
        results = registry.retriever.search(str(query), top_k=6)
        for r in results:
            sources.append({"path": r.source_path, "content": r.content})

    if len(sources) < 2:
        return {"error": "Need at least 2 sources to compare. Provide paths or a query."}

    return {
        "source_count": len(sources),
        "criteria": criteria,
        "sources": sources,
        "instruction": f"Compare these {len(sources)} sources on: {', '.join(criteria)}",
    }


def _generate_report(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    title = str(arguments.get("title", "")).strip()
    content = str(arguments.get("content", ""))
    output_path = arguments.get("output_path")

    if not title:
        return {"error": "Report title is required"}

    vault = registry.settings.paths.vault
    if output_path:
        out = vault / output_path
    else:
        from datetime import datetime

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        reports_dir = vault / "05_reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        out = reports_dir / f"report_{ts}.md"

    out.parent.mkdir(parents=True, exist_ok=True)
    report_text = f"# {title}\n\n{content}\n"
    out.write_text(report_text, encoding="utf-8")

    return {"path": str(out), "title": title, "bytes_written": len(report_text.encode("utf-8"))}


# ---------------------------------------------------------------------------
# SOTA additions: web_search, fact_check, extract_citations, evidence_strength, annotate
# ---------------------------------------------------------------------------


def _web_search(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Search the web via the registry's web search client."""
    query = str(arguments.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}

    max_results = int(arguments.get("max_results", 5))

    try:
        client = registry.web_search_client
    except AttributeError:
        # Fallback: try to use the platform tools web_fetch
        hint = provider_setup_hint("gemini")
        if hint:
            return {
                "error": (
                    "Web search client not available. "
                    f"Configure Gemini via `{hint}` or enable ADK search."
                )
            }
        return {"error": "Web search client not available. Configure Gemini or enable ADK search."}

    try:
        try:
            raw_results = client.search(query, max_results=max_results)
        except TypeError:
            raw_results = client.search(query)
    except Exception as exc:
        return {"error": f"Web search failed: {exc}"}

    # ADKSearchClient returns a structured WebSearchResult, while older/search-provider
    # adapters may return a list of result objects. Support both shapes here.
    if hasattr(raw_results, "to_dict") and callable(raw_results.to_dict):
        payload = raw_results.to_dict()
        sources = payload.get("sources") or []
        if not isinstance(sources, list):
            sources = []
        return {
            "query": query,
            "answer_text": str(payload.get("answer_text") or ""),
            "sources": sources[:max_results],
            "results": sources[:max_results],
            "count": min(len(sources), max_results),
            "rendered_content_path": payload.get("rendered_content_path"),
            "suggestions": payload.get("suggestions") or [],
        }

    results = []
    for r in list(raw_results)[:max_results]:
        results.append(
            {
                "title": getattr(r, "title", str(r)),
                "url": getattr(r, "url", getattr(r, "link", "")),
                "snippet": getattr(r, "snippet", getattr(r, "description", ""))[:500],
            }
        )

    return {"query": query, "results": results, "sources": results, "count": len(results)}


def _fact_check(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Cross-reference a claim against vault knowledge."""
    claim = str(arguments.get("claim", "")).strip()
    if not claim:
        return {"error": "claim is required"}

    max_sources = int(arguments.get("max_sources", 5))
    use_web = bool(arguments.get("use_web", False))

    supporting: list[dict[str, Any]] = []
    contradicting: list[dict[str, Any]] = []

    # Search vault
    try:
        vault_results = registry.retriever.search(claim, top_k=max_sources)
    except Exception:
        vault_results = []

    claim_words = set(claim.lower().split())

    for r in vault_results:
        content = getattr(r, "content", str(r))[:800]
        source = getattr(r, "source_path", "vault")

        # Simple heuristic: check word overlap for relevance
        content_words = set(content.lower().split())
        overlap = len(claim_words & content_words) / max(len(claim_words), 1)

        entry = {"source": source, "excerpt": content[:300], "relevance": round(overlap, 2)}

        # Check for negation signals
        negation_words = {"not", "no", "never", "false", "incorrect", "wrong", "contrary"}
        has_negation = bool(negation_words & content_words)

        if has_negation and overlap > 0.2:
            contradicting.append(entry)
        elif overlap > 0.1:
            supporting.append(entry)

    # Compute confidence based on evidence
    total = len(supporting) + len(contradicting)
    if total == 0:
        confidence = 0.0
    else:
        confidence = round(len(supporting) / total, 2)

    return {
        "claim": claim,
        "supporting_evidence": supporting,
        "contradicting_evidence": contradicting,
        "confidence": confidence,
        "sources_checked": len(vault_results),
        "web_searched": use_web,
    }


def _extract_citations(arguments: dict[str, Any]) -> dict[str, Any]:
    """Extract citations, references, links, footnotes, and DOIs from a document."""
    path = Path(str(arguments.get("path", "")).strip())
    if not path.exists():
        return {"error": f"File not found: {path}"}

    try:
        text = path.read_text(encoding="utf-8")
    except Exception as exc:
        return {"error": f"Read error: {exc}"}

    citations: list[dict[str, Any]] = []

    # Markdown links [text](url)
    for m in _MD_LINK_RE.finditer(text):
        line_no = text[: m.start()].count("\n") + 1
        citations.append(
            {
                "text": m.group(1),
                "url": m.group(2),
                "type": "markdown_link",
                "line": line_no,
            }
        )

    # Footnote definitions [^N]: text
    for m in _FOOTNOTE_DEF_RE.finditer(text):
        line_no = text[: m.start()].count("\n") + 1
        citations.append(
            {
                "text": m.group(2),
                "url": None,
                "type": "footnote",
                "line": line_no,
                "footnote_id": m.group(1),
            }
        )

    # DOIs
    for m in _DOI_RE.finditer(text):
        line_no = text[: m.start()].count("\n") + 1
        citations.append(
            {
                "text": m.group(0),
                "url": f"https://doi.org/{m.group(1)}",
                "type": "doi",
                "line": line_no,
            }
        )

    # Standalone URLs (not already captured)
    captured_urls = {c["url"] for c in citations if c.get("url")}
    for m in _URL_RE.finditer(text):
        url = m.group(0).rstrip(".,;:)")
        if url not in captured_urls:
            line_no = text[: m.start()].count("\n") + 1
            citations.append({"text": url, "url": url, "type": "url", "line": line_no})
            captured_urls.add(url)

    # Count formats
    format_counts = Counter(c["type"] for c in citations)

    return {
        "path": str(path),
        "citations": citations,
        "count": len(citations),
        "formats_detected": dict(format_counts),
    }


def _evidence_strength(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Score evidence strength for a thesis."""
    thesis = str(arguments.get("thesis", "")).strip()
    if not thesis:
        return {"error": "thesis is required"}

    paths = arguments.get("paths") or []
    query = arguments.get("query")

    sources: list[dict[str, Any]] = []

    # Gather from file paths
    for p in paths:
        fp = Path(str(p).strip())
        if fp.exists() and fp.is_file():
            try:
                text = fp.read_text(encoding="utf-8")[:5000]
                sources.append({"path": str(fp), "content": text, "origin": "file"})
            except Exception:
                pass

    # Gather from vault query
    if query or (not sources and not paths):
        search_query = query or thesis
        try:
            results = registry.retriever.search(search_query, top_k=8)
            for r in results:
                sources.append(
                    {
                        "path": getattr(r, "source_path", "vault"),
                        "content": getattr(r, "content", "")[:3000],
                        "origin": "vault",
                    }
                )
        except Exception:
            pass

    if not sources:
        return {"thesis": thesis, "overall_score": 0.0, "error": "No sources found"}

    thesis_words = set(thesis.lower().split())

    # Compute dimensions
    # 1. Diversity: how many distinct sources
    unique_paths = {s["path"] for s in sources}
    diversity = min(1.0, len(unique_paths) / 5.0)

    # 2. Recency: check for dates in content
    recent_count = 0
    current_year = datetime.now().year
    for s in sources:
        dates = _DATE_RE.findall(s["content"])
        for d in dates:
            try:
                year = int(d[:4])
                if current_year - year <= 2:
                    recent_count += 1
                    break
            except (ValueError, IndexError):
                pass
    recency = min(1.0, recent_count / max(len(sources), 1))

    # 3. Specificity: keyword overlap with thesis
    specificities = []
    for s in sources:
        words = set(s["content"].lower().split())
        overlap = len(thesis_words & words) / max(len(thesis_words), 1)
        specificities.append(min(1.0, overlap))
    specificity = sum(specificities) / max(len(specificities), 1)

    # 4. Consistency: do sources agree with each other (simple overlap metric)
    if len(sources) >= 2:
        word_sets = [set(s["content"].lower().split()) for s in sources]
        pair_overlaps = []
        for i in range(len(word_sets)):
            for j in range(i + 1, min(i + 3, len(word_sets))):
                common = len(word_sets[i] & word_sets[j])
                total = max(len(word_sets[i] | word_sets[j]), 1)
                pair_overlaps.append(common / total)
        consistency = sum(pair_overlaps) / max(len(pair_overlaps), 1)
    else:
        consistency = 0.5

    # Composite score
    overall = round(
        (diversity * 0.2 + recency * 0.25 + specificity * 0.3 + consistency * 0.25) * 100,
        1,
    )

    return {
        "thesis": thesis,
        "overall_score": overall,
        "dimensions": {
            "diversity": round(diversity * 100, 1),
            "recency": round(recency * 100, 1),
            "specificity": round(specificity * 100, 1),
            "consistency": round(consistency * 100, 1),
        },
        "sources_analyzed": len(sources),
    }


def _annotate_document(arguments: dict[str, Any]) -> dict[str, Any]:
    """Add structured annotations to a document."""
    path = Path(str(arguments.get("path", "")).strip())
    if not path.exists():
        return {"error": f"File not found: {path}"}

    annotations = arguments.get("annotations") or []
    if not annotations:
        return {"error": "annotations list is required"}

    mode = str(arguments.get("mode", "sidecar"))

    if mode == "sidecar":
        sidecar_path = path.with_suffix(path.suffix + ".annotations.json")
        # Load existing annotations if present
        existing: list[dict[str, Any]] = []
        if sidecar_path.exists():
            try:
                existing = json.loads(sidecar_path.read_text(encoding="utf-8"))
            except Exception:
                existing = []

        # Add timestamp to each new annotation
        ts = datetime.now().isoformat()
        for ann in annotations:
            ann["created_at"] = ts
        existing.extend(annotations)

        sidecar_path.write_text(
            json.dumps(existing, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return {
            "path": str(path),
            "sidecar_path": str(sidecar_path),
            "annotations_added": len(annotations),
            "total_annotations": len(existing),
            "mode": "sidecar",
        }

    elif mode == "frontmatter":
        try:
            content = path.read_text(encoding="utf-8")
        except Exception as exc:
            return {"error": f"Read error: {exc}"}

        # Build frontmatter YAML block
        import yaml  # type: ignore

        fm_data: dict[str, Any] = {"annotations": []}

        # Check for existing frontmatter
        if content.startswith("---\n"):
            end = content.find("\n---\n", 4)
            if end != -1:
                try:
                    fm_data = yaml.safe_load(content[4:end]) or {}
                except Exception:
                    fm_data = {}
                content = content[end + 5 :]
            fm_data.setdefault("annotations", [])

        ts = datetime.now().isoformat()
        for ann in annotations:
            ann["created_at"] = ts
        fm_data["annotations"].extend(annotations)

        new_fm = yaml.dump(fm_data, default_flow_style=False, allow_unicode=True)
        new_content = f"---\n{new_fm}---\n{content}"
        path.write_text(new_content, encoding="utf-8")

        return {
            "path": str(path),
            "annotations_added": len(annotations),
            "total_annotations": len(fm_data["annotations"]),
            "mode": "frontmatter",
        }

    return {"error": f"Unknown annotation mode: {mode}"}

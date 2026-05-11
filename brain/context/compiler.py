"""Offline compiler for Context Pyramid layers."""

from __future__ import annotations

import ast
import hashlib
import itertools
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml as _yaml
except ImportError:
    _yaml = None  # type: ignore[assignment]

from brain.context.models import ContextItem, ContextLayer
from brain.db.topology import StateDatabase, resolve_db_path
from brain.decisions import DecisionCatalog
from brain.ingest import ArtifactStore, DistilledArtifactType, OpenLoopStatus
from brain.ingest.chunker import Chunk
from brain.knowledge import FactRepository, KnowledgeAssimilationStore, WorkflowRepository
from brain.memory import MemoryStore
from brain.state import VectorStore
from brain.state.db import get_connection

_MAX_ITEM_BODY_CHARS = 12000
_MAX_USAGE_TOOL_ITEMS = 40
_MAX_USAGE_PAIR_ITEMS = 120
_MAX_ANNOTATION_ITEMS = 200
_MAX_CODE_FILES = 240
_MAX_CODE_ITEMS = 220
_MAX_CODE_SYMBOLS_PER_FILE = 3
_MAX_INSTITUTIONAL_ITEMS = 180
_MAX_INSTITUTIONAL_SECTIONS_PER_FILE = 4
_MAX_MEMORY_ITEMS = 120
_MAX_PROMOTED_FACTS = 120
_MAX_WORKFLOW_ITEMS = 80
_MAX_ASSIMILATION_ITEMS = 80
_MAX_OPEN_LOOP_ITEMS = 80
_MAX_DECISION_ITEMS = 80
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_MARKDOWN_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_INTERESTING_CODE_PATTERNS = (
    "BaseModel",
    "Field(",
    "@app.command",
    "typer.Option",
    "typer.Argument",
    "ToolSpec",
    "ContextItem",
    "ContextPack",
    "MemoryStore",
    "VectorStore",
    "sqlite3",
    "CREATE TABLE",
    "SELECT ",
    "INSERT INTO",
    "UPDATE ",
)
_KEYWORD_STOPWORDS = {
    "and",
    "are",
    "but",
    "class",
    "data",
    "default",
    "def",
    "docs",
    "false",
    "file",
    "from",
    "function",
    "have",
    "help",
    "into",
    "item",
    "items",
    "json",
    "layer",
    "line",
    "lines",
    "list",
    "none",
    "note",
    "null",
    "path",
    "repo",
    "return",
    "section",
    "should",
    "source",
    "status",
    "text",
    "that",
    "the",
    "this",
    "title",
    "true",
    "type",
    "used",
    "uses",
    "using",
    "with",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", value).strip("_").lower() or "item"


def _safe_read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def _trim_text(text: str, *, limit: int = _MAX_ITEM_BODY_CHARS) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 3)].rstrip() + "..."


def _extract_keywords(*parts: str, limit: int = 8) -> list[str]:
    counts: Counter[str] = Counter()
    for part in parts:
        for token in _TOKEN_RE.findall(part.lower()):
            if token in _KEYWORD_STOPWORDS:
                continue
            counts[token] += 1
    return [token for token, _ in counts.most_common(limit)]


def _format_excerpt(
    lines: list[str],
    *,
    start_line: int,
    end_line: int,
    max_lines: int = 18,
) -> str:
    start_index = max(0, start_line - 1)
    stop_index = min(len(lines), max(start_index + 1, end_line))
    window = lines[start_index:stop_index][:max_lines]
    return "\n".join(
        f"{start_index + offset + 1}: {line}" for offset, line in enumerate(window)
    ).strip()


def _pattern_excerpt_blocks(text: str, patterns: list[str], *, max_blocks: int = 3) -> list[str]:
    lines = text.splitlines()
    blocks: list[str] = []
    seen_ranges: set[tuple[int, int]] = set()
    for index, line in enumerate(lines):
        if not any(pattern in line for pattern in patterns):
            continue
        start = max(0, index - 2)
        end = min(len(lines), index + 3)
        key = (start, end)
        if key in seen_ranges:
            continue
        seen_ranges.add(key)
        blocks.append(_format_excerpt(lines, start_line=start + 1, end_line=end, max_lines=8))
        if len(blocks) >= max_blocks:
            break
    return blocks


def _markdown_title(path: Path, text: str) -> str:
    for line in text.splitlines():
        match = _MARKDOWN_HEADING_RE.match(line.strip())
        if match:
            return match.group(2).strip()
    return path.stem


def _markdown_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    heading = "Overview"
    buffer: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        match = _MARKDOWN_HEADING_RE.match(line.strip())
        if match:
            body = "\n".join(buffer).strip()
            if body:
                sections.append((heading, body))
            heading = match.group(2).strip()
            buffer = []
            continue
        buffer.append(line)
    body = "\n".join(buffer).strip()
    if body:
        sections.append((heading, body))
    return sections


def _ast_name(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        return type(node).__name__


def _yaml_card_to_text(path: Path) -> str:
    """Convert a YAML annotation card to structured plain text for indexing."""
    if _yaml is None:
        return _safe_read_text(path).strip()
    try:
        data = _yaml.safe_load(_safe_read_text(path)) or {}
    except Exception:
        return _safe_read_text(path).strip()

    parts: list[str] = []
    if title := data.get("title") or data.get("id"):
        parts.append(f"# {title}")
    if layer := data.get("layer"):
        parts.append(f"Layer: {layer}")
    if desc := data.get("description"):
        parts.append(f"Description: {desc}")
    if grain := data.get("grain"):
        parts.append(f"Grain: {grain}")
    if source := data.get("source"):
        parts.append(f"Source: {source}")
    if caveats := data.get("caveats"):
        parts.append(f"Caveats: {caveats}")
    if keywords := data.get("keywords"):
        kw = keywords if isinstance(keywords, list) else [str(keywords)]
        parts.append(f"Keywords: {', '.join(kw)}")
    return "\n".join(parts).strip()


def _yaml_card_title(path: Path) -> str:
    """Extract a human-readable title from a YAML annotation card."""
    if _yaml is None:
        return path.stem
    try:
        data = _yaml.safe_load(_safe_read_text(path)) or {}
        return str(data.get("title") or data.get("id") or path.stem)
    except Exception:
        return path.stem


class ContextCompiler:
    """Compile context items across six layers into SQLite + vector index."""

    def __init__(
        self,
        *,
        db_path: Path,
        vector_store: VectorStore | None = None,
        repo_root: Path | None = None,
        cards_dir: Path | None = None,
        knowledge_dir: Path | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        self.runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self.memory_db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.repo_root = (repo_root or Path.cwd()).resolve()
        self.cards_dir = (cards_dir or (self.repo_root / "ops" / "cards")).resolve()
        self.knowledge_dir = (knowledge_dir or (self.repo_root / "ops" / "knowledge")).resolve()
        self.vector_store = vector_store
        self.fact_repo = FactRepository(self.db_path)
        self.workflow_repo = WorkflowRepository(self.db_path)
        self.artifact_store = ArtifactStore(self.db_path)
        self.decision_catalog = DecisionCatalog(self.db_path)

    def compile(self) -> dict[str, Any]:
        items = self.compile_items()
        by_layer = Counter(item.layer.value for item in items)
        return {
            "status": "ok",
            "count": len(items),
            "layers": dict(sorted(by_layer.items())),
            "cards_dir": str(self.cards_dir),
            "knowledge_dir": str(self.knowledge_dir),
        }

    def compile_items(self) -> list[ContextItem]:
        """Compile across six layers and return the actual ContextItem list.

        Used by Memory API v1 ``/v1/memory/pack`` and ``secondbrain_pack`` to
        return citation-bearing items rather than just a summary count.
        Persists items + embeds the same way ``compile()`` does.
        """
        items: list[ContextItem] = []
        items.extend(self._compile_usage())
        items.extend(self._compile_annotation())
        items.extend(self._compile_code_enrichment())
        items.extend(self._compile_institutional())
        items.extend(self._compile_decisions())
        items.extend(self._compile_promoted_knowledge())
        items.extend(self._compile_assimilation())
        items.extend(self._compile_open_loops())
        items.extend(self._compile_memory())

        self._persist_items(items)
        if self.vector_store is not None:
            self._embed_items(items)
        return items

    def _compile_usage(self) -> list[ContextItem]:
        with get_connection(self.runtime_db_path) as conn:
            rows = conn.execute(
                """
                SELECT session_id, tool_name
                FROM tool_calls
                WHERE session_id IS NOT NULL AND tool_name IS NOT NULL
                ORDER BY created_at DESC, id DESC
                LIMIT 5000
                """
            ).fetchall()

        by_session: dict[str, set[str]] = defaultdict(set)
        tool_sessions: Counter[str] = Counter()
        for row in rows:
            sid = str(row[0] or "").strip()
            tool = str(row[1] or "").strip()
            if sid and tool:
                if tool not in by_session[sid]:
                    tool_sessions[tool] += 1
                by_session[sid].add(tool)

        pairs: Counter[tuple[str, str]] = Counter()
        for tools in by_session.values():
            for a, b in itertools.combinations(sorted(tools), 2):
                pairs[(a, b)] += 1

        now = _utc_now()
        items: list[ContextItem] = []
        for tool, count in sorted(tool_sessions.items(), key=lambda item: (-item[1], item[0]))[
            :_MAX_USAGE_TOOL_ITEMS
        ]:
            companions = sorted(
                (
                    (other, pair_count)
                    for (left, right), pair_count in pairs.items()
                    for other in ([right] if left == tool else [left] if right == tool else [])
                ),
                key=lambda item: (-item[1], item[0]),
            )[:4]
            body_lines = [
                f"Tool: {tool}",
                f"Recent sessions: {count}",
            ]
            if companions:
                body_lines.append(
                    "Common companions: "
                    + ", ".join(f"{name} ({pair_count})" for name, pair_count in companions)
                )
            body_lines.append(
                "Planning hint: prefer this tool when the query matches its capability and validate assumptions with companions when available."  # noqa: E501
            )
            body = "\n".join(body_lines)
            item_id = f"usage:tool:{_slug(tool)}"
            items.append(
                ContextItem(
                    id=item_id,
                    type="usage_tool_profile",
                    title=tool,
                    body=body,
                    metadata={
                        "tool_name": tool,
                        "session_count": count,
                        "companion_tools": [name for name, _ in companions],
                        "keywords": _extract_keywords(
                            tool, " ".join(name for name, _ in companions)
                        ),
                        "permissions": ["internal"],
                    },
                    layer=ContextLayer.USAGE,
                    source_uri="sqlite://tool_calls",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        for (a, b), count in sorted(pairs.items(), key=lambda item: (-item[1], item[0]))[
            :_MAX_USAGE_PAIR_ITEMS
        ]:
            confidence = count / max(1, min(tool_sessions[a], tool_sessions[b]))
            body = f"Tools `{a}` and `{b}` were used together {count} times in recent sessions."
            body += f"\nPair confidence: {confidence:.2f}"
            body += "\nPlanning hint: this pairing is a proven path when the task needs both inspection and validation."  # noqa: E501
            item_id = f"usage:{_slug(a)}:{_slug(b)}"
            items.append(
                ContextItem(
                    id=item_id,
                    type="usage_pattern",
                    title=f"{a} + {b}",
                    body=body,
                    metadata={
                        "pair": [a, b],
                        "count": count,
                        "pair_confidence": round(confidence, 4),
                        "keywords": _extract_keywords(a, b),
                        "permissions": ["internal"],
                    },
                    layer=ContextLayer.USAGE,
                    source_uri="sqlite://tool_calls",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        return items

    def _compile_annotation(self) -> list[ContextItem]:
        if not self.cards_dir.exists():
            return []
        now = _utc_now()
        items: list[ContextItem] = []
        _text_suffixes = {".md", ".txt"}
        _yaml_suffixes = {".yaml", ".yml"}
        files = sorted(
            [
                path
                for path in self.cards_dir.rglob("*")
                if path.suffix.lower() in _text_suffixes | _yaml_suffixes
            ],
            key=lambda path: str(path),
        )
        for path in files[:200]:
            if path.suffix.lower() in _yaml_suffixes:
                text = _yaml_card_to_text(path)
                title = _yaml_card_title(path)
            else:
                text = _safe_read_text(path).strip()
                title = _markdown_title(path, text)
            if not text:
                continue
            rel = path.relative_to(self.repo_root).as_posix()
            item_id = f"annotation:{_slug(rel)}"
            keywords = _extract_keywords(title, rel, text)
            body_lines = [f"Path: {rel}", f"Title: {title}"]
            if keywords:
                body_lines.append(f"Keywords: {', '.join(keywords)}")
            body_lines.append("")
            body_lines.append(text)
            body = _trim_text("\n".join(body_lines))
            items.append(
                ContextItem(
                    id=item_id,
                    type="annotation_card",
                    title=title,
                    body=body,
                    metadata={
                        "path": rel,
                        "freshness": "static",
                        "keywords": keywords,
                        "permissions": ["repo"],
                    },
                    layer=ContextLayer.ANNOTATION,
                    source_uri=rel,
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
            if len(items) >= _MAX_ANNOTATION_ITEMS:
                break
        return items

    def _compile_code_enrichment(self) -> list[ContextItem]:
        now = _utc_now()
        items: list[ContextItem] = []
        candidates: list[tuple[int, str, Path, str, list[str]]] = []
        for path in sorted(self.repo_root.rglob("*"), key=lambda item: str(item)):
            if not path.is_file() or path.suffix.lower() not in {
                ".py",
                ".sql",
                ".yaml",
                ".yml",
                ".json",
            }:
                continue
            rel = path.relative_to(self.repo_root).as_posix()
            if (
                any(
                    rel.startswith(prefix)
                    for prefix in (
                        ".git/",
                        "vault/",
                        ".venv/",
                        "venv/",
                        "node_modules/",
                        "__pycache__/",
                    )
                )
                or "/__pycache__/" in rel
            ):
                continue
            text = _safe_read_text(path)
            if not text.strip():
                continue
            hits = [pattern for pattern in _INTERESTING_CODE_PATTERNS if pattern in text]
            score = len(hits) * 2
            if path.suffix.lower() == ".py":
                if re.search(r"^\s*class\s+\w+", text, flags=re.MULTILINE):
                    score += 1
                if re.search(r"^\s*(async\s+def|def)\s+\w+", text, flags=re.MULTILINE):
                    score += 1
                if '"""' in text or "'''" in text:
                    score += 1
            elif path.suffix.lower() == ".sql":
                score += sum(
                    token in text for token in ("SELECT ", "CREATE TABLE", "JOIN ", "GROUP BY")
                )
            if score <= 0:
                continue
            candidates.append((score, rel, path, text, sorted(hits)))

        for _, rel, path, text, hits in sorted(candidates, key=lambda row: (-row[0], row[1]))[
            :_MAX_CODE_FILES
        ]:
            if path.suffix.lower() == ".py":
                items.extend(self._compile_python_code_items(rel, text, hits, now))
            else:
                keywords = _extract_keywords(rel, text)
                excerpt_blocks = _pattern_excerpt_blocks(text, hits or ["SELECT ", "CREATE TABLE"])
                body_lines = [
                    f"Path: {rel}",
                    f"Language: {path.suffix.lower().lstrip('.')}",
                ]
                if hits:
                    body_lines.append(f"Signals: {', '.join(hits)}")
                if keywords:
                    body_lines.append(f"Keywords: {', '.join(keywords)}")
                body_lines.append("")
                if excerpt_blocks:
                    body_lines.append("Evidence:")
                    for block in excerpt_blocks:
                        body_lines.append(block)
                        body_lines.append("")
                else:
                    body_lines.append(_trim_text(text, limit=2000))
                body = _trim_text("\n".join(body_lines))
                items.append(
                    ContextItem(
                        id=f"code:{_slug(rel)}",
                        type="code_enrichment",
                        title=rel,
                        body=body,
                        metadata={
                            "path": rel,
                            "signals": hits,
                            "keywords": keywords,
                            "permissions": ["repo"],
                        },
                        layer=ContextLayer.CODE_ENRICHMENT,
                        source_uri=rel,
                        hash=_sha(body),
                        created_at=now,
                        updated_at=now,
                    )
                )
            if len(items) >= _MAX_CODE_ITEMS:
                break
        return items[:_MAX_CODE_ITEMS]

    def _compile_python_code_items(
        self,
        rel: str,
        text: str,
        hits: list[str],
        now: str,
    ) -> list[ContextItem]:
        try:
            tree = ast.parse(text)
        except SyntaxError:
            excerpt = _format_excerpt(text.splitlines(), start_line=1, end_line=20, max_lines=20)
            body = _trim_text(
                "\n".join(
                    [
                        f"Path: {rel}",
                        "Language: python",
                        f"Signals: {', '.join(hits)}" if hits else "Signals: python",
                        "",
                        "Excerpt:",
                        excerpt,
                    ]
                )
            )
            return [
                ContextItem(
                    id=f"code:{_slug(rel)}",
                    type="code_enrichment",
                    title=rel,
                    body=body,
                    metadata={"path": rel, "signals": hits, "permissions": ["repo"]},
                    layer=ContextLayer.CODE_ENRICHMENT,
                    source_uri=rel,
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            ]

        lines = text.splitlines()
        imports: list[str] = []
        symbols: list[ast.AST] = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                imports.extend(
                    f"{module}.{alias.name}".strip(".") for alias in node.names if alias.name != "*"
                )
            elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(node)

        module_doc = ast.get_docstring(tree) or ""
        symbol_names = [getattr(node, "name", "") for node in symbols if getattr(node, "name", "")]
        module_keywords = _extract_keywords(
            rel, module_doc, " ".join(imports), " ".join(symbol_names)
        )
        module_lines = [
            f"Path: {rel}",
            "Language: python",
        ]
        if hits:
            module_lines.append(f"Signals: {', '.join(hits)}")
        if imports:
            module_lines.append(f"Imports: {', '.join(imports[:10])}")
        if symbol_names:
            module_lines.append(f"Top-level symbols: {', '.join(symbol_names[:12])}")
        if module_keywords:
            module_lines.append(f"Keywords: {', '.join(module_keywords)}")
        if module_doc:
            module_lines.append(f"Module purpose: {module_doc.splitlines()[0].strip()}")
        module_lines.extend(
            ["", "Excerpt:", _format_excerpt(lines, start_line=1, end_line=24, max_lines=24)]
        )
        out = [
            ContextItem(
                id=f"code:{_slug(rel)}:module",
                type="code_enrichment",
                title=rel,
                body=_trim_text("\n".join(module_lines)),
                metadata={
                    "path": rel,
                    "signals": hits,
                    "imports": imports[:12],
                    "symbols": symbol_names[:20],
                    "keywords": module_keywords,
                    "permissions": ["repo"],
                },
                layer=ContextLayer.CODE_ENRICHMENT,
                source_uri=rel,
                hash=_sha("\n".join(module_lines)),
                created_at=now,
                updated_at=now,
            )
        ]

        for node in symbols[:_MAX_CODE_SYMBOLS_PER_FILE]:
            symbol_name = getattr(node, "name", "symbol")
            kind = (
                "class"
                if isinstance(node, ast.ClassDef)
                else "async_function"
                if isinstance(node, ast.AsyncFunctionDef)
                else "function"
            )
            docstring = ast.get_docstring(node) or ""
            start = max(1, int(getattr(node, "lineno", 1)))
            end = max(start, int(getattr(node, "end_lineno", start)))
            excerpt = _format_excerpt(lines, start_line=start, end_line=end, max_lines=18)
            symbol_lines = [
                f"Path: {rel}",
                f"Kind: {kind}",
                f"Symbol: {symbol_name}",
                f"Lines: {start}-{end}",
            ]
            if isinstance(node, ast.ClassDef):
                bases = [_ast_name(base) for base in node.bases]
                if bases:
                    symbol_lines.append(f"Inherits: {', '.join(bases[:6])}")
                methods = [
                    child.name
                    for child in node.body
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
                if methods:
                    symbol_lines.append(f"Key methods: {', '.join(methods[:8])}")
            decorators = [_ast_name(item) for item in getattr(node, "decorator_list", [])]
            if decorators:
                symbol_lines.append(f"Decorators: {', '.join(decorators[:6])}")
            if docstring:
                symbol_lines.append(f"Purpose: {docstring.splitlines()[0].strip()}")
            symbol_keywords = _extract_keywords(rel, symbol_name, docstring, excerpt)
            if symbol_keywords:
                symbol_lines.append(f"Keywords: {', '.join(symbol_keywords)}")
            symbol_lines.extend(["", "Excerpt:", excerpt])
            body = _trim_text("\n".join(symbol_lines))
            out.append(
                ContextItem(
                    id=f"code:{_slug(rel)}:{_slug(symbol_name)}",
                    type="code_symbol",
                    title=f"{rel}:{symbol_name}",
                    body=body,
                    metadata={
                        "path": rel,
                        "symbol": symbol_name,
                        "kind": kind,
                        "line_start": start,
                        "line_end": end,
                        "keywords": symbol_keywords,
                        "permissions": ["repo"],
                    },
                    layer=ContextLayer.CODE_ENRICHMENT,
                    source_uri=rel,
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        return out

    def _compile_institutional(self) -> list[ContextItem]:
        roots = [self.knowledge_dir]
        docs_root = self.repo_root / "docs"
        if docs_root.exists():
            roots.append(docs_root)

        now = _utc_now()
        items: list[ContextItem] = []
        for root in roots:
            if not root.exists():
                continue
            files = sorted(
                [path for path in root.rglob("*.md") if path.is_file()], key=lambda p: str(p)
            )
            for path in files[:150]:
                text = _safe_read_text(path).strip()
                if not text:
                    continue
                rel = (
                    path.relative_to(self.repo_root).as_posix()
                    if path.is_relative_to(self.repo_root)
                    else str(path)
                )
                doc_title = _markdown_title(path, text)
                sections = _markdown_sections(text) or [(doc_title, text)]
                for index, (heading, section_text) in enumerate(
                    sections[:_MAX_INSTITUTIONAL_SECTIONS_PER_FILE]
                ):
                    keywords = _extract_keywords(doc_title, heading, section_text, rel)
                    title = (
                        doc_title
                        if heading in {"Overview", doc_title}
                        else f"{doc_title} - {heading}"
                    )
                    body_lines = [
                        f"Path: {rel}",
                        f"Document: {doc_title}",
                        f"Section: {heading}",
                    ]
                    if keywords:
                        body_lines.append(f"Keywords: {', '.join(keywords)}")
                    body_lines.extend(["", section_text])
                    body = _trim_text("\n".join(body_lines))
                    item_id = f"institutional:{_slug(rel)}:{index:02d}:{_slug(heading)}"
                    items.append(
                        ContextItem(
                            id=item_id,
                            type="institutional_doc",
                            title=title,
                            body=body,
                            metadata={
                                "path": rel,
                                "section": heading,
                                "keywords": keywords,
                                "freshness": "committed",
                                "permissions": ["repo"],
                            },
                            layer=ContextLayer.INSTITUTIONAL,
                            source_uri=rel,
                            hash=_sha(body),
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    if len(items) >= _MAX_INSTITUTIONAL_ITEMS:
                        return items
        return items

    def _compile_decisions(self) -> list[ContextItem]:
        rows = self.decision_catalog.list(limit=_MAX_DECISION_ITEMS)
        now = _utc_now()
        items: list[ContextItem] = []
        for row in rows:
            decision_id = str(row.get("decision_id") or "").strip()
            title = str(row.get("title") or "").strip()
            if not decision_id or not title:
                continue
            rationale = str(row.get("rationale") or "").strip()
            source_path = str(row.get("source_path") or "").strip()
            line_no = int(row.get("line_no") or 0)
            try:
                alternatives = json.loads(row.get("alternatives_json") or "[]")
            except Exception:
                alternatives = []
            try:
                impacted_entities = json.loads(row.get("impacted_entities_json") or "[]")
            except Exception:
                impacted_entities = []
            body_lines = [f"Decision: {title}"]
            if rationale:
                body_lines.append(f"Rationale: {rationale}")
            if alternatives:
                body_lines.append(
                    "Alternatives: " + ", ".join(str(value) for value in alternatives[:6])
                )
            if impacted_entities:
                body_lines.append(
                    "Impacted entities: " + ", ".join(str(value) for value in impacted_entities[:8])
                )
            if source_path:
                location = f"{source_path}:{line_no}" if line_no else source_path
                body_lines.append(f"Source: {location}")
            body = _trim_text("\n".join(body_lines))
            items.append(
                ContextItem(
                    id=f"decision:{_slug(decision_id)}",
                    type="decision_catalog",
                    title=title,
                    body=body,
                    metadata={
                        "decision_id": decision_id,
                        "source_path": source_path,
                        "line_no": line_no,
                        "keywords": _extract_keywords(
                            title, rationale, " ".join(impacted_entities)
                        ),
                        "permissions": ["repo"],
                    },
                    layer=ContextLayer.DECISION,
                    source_uri=source_path or f"decision://{decision_id}",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        return items

    def _compile_promoted_knowledge(self) -> list[ContextItem]:
        now = _utc_now()
        items: list[ContextItem] = []

        for row in self.fact_repo.search("", limit=_MAX_PROMOTED_FACTS):
            keywords = _extract_keywords(
                row.subject,
                row.predicate,
                row.object_text,
                row.canonical_text,
            )
            body_lines = [
                f"Fact: {row.canonical_text}",
                f"Subject: {row.subject}",
                f"Predicate: {row.predicate}",
                f"Object: {row.object_text}",
                f"Confidence: {row.confidence:.2f}",
            ]
            if row.namespace:
                body_lines.append(f"Namespace: {row.namespace}")
            if row.validity_start or row.validity_end:
                body_lines.append(
                    f"Validity: {row.validity_start or '-'} -> {row.validity_end or '-'}"
                )
            if row.superseded_by:
                body_lines.append(f"Superseded by: {row.superseded_by}")
            if keywords:
                body_lines.append(f"Keywords: {', '.join(keywords)}")
            body = _trim_text("\n".join(body_lines))
            items.append(
                ContextItem(
                    id=f"promoted_fact:{_slug(row.fact_id)}",
                    type="promoted_fact",
                    title=row.subject,
                    body=body,
                    metadata={
                        "fact_id": row.fact_id,
                        "namespace": row.namespace,
                        "confidence": row.confidence,
                        "superseded_by": row.superseded_by,
                        "keywords": keywords,
                        "permissions": ["memory"],
                    },
                    layer=ContextLayer.MEMORY,
                    source_uri=f"sqlite://facts/{row.fact_id}",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )

        for row in self.workflow_repo.search("", limit=_MAX_WORKFLOW_ITEMS):
            keywords = _extract_keywords(
                row.title,
                row.workflow_type or "",
                row.steps_markdown or "",
                " ".join(row.trigger_patterns),
            )
            body_lines = [
                f"Workflow: {row.title}",
                f"Type: {row.workflow_type or 'workflow'}",
                f"Confidence: {row.confidence:.2f}",
            ]
            if row.trigger_patterns:
                body_lines.append("Trigger patterns: " + ", ".join(row.trigger_patterns[:8]))
            if row.prerequisites:
                body_lines.append("Prerequisites: " + ", ".join(row.prerequisites[:8]))
            if row.expected_outputs:
                body_lines.append("Expected outputs: " + ", ".join(row.expected_outputs[:8]))
            if keywords:
                body_lines.append(f"Keywords: {', '.join(keywords)}")
            body_lines.extend(["", row.steps_markdown or row.title])
            body = _trim_text("\n".join(body_lines))
            items.append(
                ContextItem(
                    id=f"workflow:{_slug(row.workflow_id)}",
                    type="workflow_asset",
                    title=row.title,
                    body=body,
                    metadata={
                        "workflow_id": row.workflow_id,
                        "workflow_type": row.workflow_type,
                        "trigger_patterns": row.trigger_patterns,
                        "keywords": keywords,
                        "permissions": ["memory"],
                    },
                    layer=ContextLayer.MEMORY,
                    source_uri=f"sqlite://workflow_assets/{row.workflow_id}",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        return items

    def _compile_assimilation(self) -> list[ContextItem]:
        store = KnowledgeAssimilationStore(self.db_path)
        try:
            shravan_records = store.list_shravan(limit=_MAX_ASSIMILATION_ITEMS)
        except Exception:
            return []

        now = _utc_now()
        items: list[ContextItem] = []
        for shravan in shravan_records:
            manan = store.latest_manan_for_shravan(shravan.shravan_id)
            nididhyasan = (
                store.latest_nididhyasan_for_manan(manan.manan_id) if manan is not None else None
            )
            maturity = store.maturity_for_shravan(shravan.shravan_id)
            body_lines = [
                f"Knowledge stage: {maturity.overall_state if maturity else 'raw_intake'}",
                f"Memory type: {maturity.memory_type if maturity else 'Raw Intake'}",
                f"Source: {shravan.source.title}",
                f"Source type: {shravan.source.type}",
                f"Authority: {shravan.source.authority_level.value}",
                f"Trust score: {shravan.source.trust_score:.2f}",
                "",
                f"Shravan summary: {shravan.initial_summary}",
            ]
            if shravan.open_questions:
                body_lines.append("Open questions: " + "; ".join(shravan.open_questions[:4]))
            if manan is not None:
                body_lines.extend(
                    [
                        "",
                        f"Manan understanding: {manan.resolved_understanding}",
                    ]
                )
                if manan.principles:
                    body_lines.append("Principles: " + "; ".join(manan.principles[:5]))
            if nididhyasan is not None:
                body_lines.extend(
                    [
                        "",
                        f"Nididhyasan type: {nididhyasan.implementation_type.value}",
                        f"Action: {nididhyasan.action.get('title') or ''}",
                        f"Practice: {nididhyasan.practice_loop.get('review_prompt') or ''}",
                        f"Success metric: {nididhyasan.practice_loop.get('success_metric') or ''}",
                    ]
                )
            body = _trim_text("\n".join(body_lines))
            metadata = {
                "shravan_id": shravan.shravan_id,
                "capture_id": shravan.capture_id,
                "manan_id": manan.manan_id if manan else None,
                "nididhyasan_id": nididhyasan.nididhyasan_id if nididhyasan else None,
                "source_type": shravan.source.type,
                "authority": shravan.source.authority_level.value,
                "maturity": maturity.model_dump(mode="json") if maturity else {},
                "keywords": _extract_keywords(
                    shravan.source.title,
                    shravan.source.type,
                    shravan.initial_summary,
                    manan.resolved_understanding if manan else "",
                    " ".join(manan.principles if manan else []),
                ),
                "permissions": ["memory"],
            }
            item_id = f"knowledge_assimilation:{_slug(shravan.shravan_id)}"
            items.append(
                ContextItem(
                    id=item_id,
                    type="knowledge_assimilation",
                    title=shravan.source.title,
                    body=body,
                    metadata=metadata,
                    layer=ContextLayer.MEMORY,
                    source_uri=f"sqlite://knowledge_shravan_records/{shravan.shravan_id}",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        return items

    def _compile_open_loops(self) -> list[ContextItem]:
        now = _utc_now()
        items: list[ContextItem] = []
        for row in self.artifact_store.list_open_loops(
            status=OpenLoopStatus.OPEN,
            limit=_MAX_OPEN_LOOP_ITEMS,
        ):
            keywords = _extract_keywords(
                row.title,
                row.body,
                row.owner or "",
                " ".join(row.entities),
            )
            body_lines = [
                f"Open loop: {row.title}",
                f"Priority: {row.priority:.2f}",
            ]
            if row.owner:
                body_lines.append(f"Owner: {row.owner}")
            if row.due_hint:
                body_lines.append(f"Due: {row.due_hint}")
            if row.entities:
                body_lines.append(f"Entities: {', '.join(row.entities[:8])}")
            if keywords:
                body_lines.append(f"Keywords: {', '.join(keywords)}")
            body_lines.extend(["", row.body])
            body = _trim_text("\n".join(body_lines))
            items.append(
                ContextItem(
                    id=f"open_loop:{_slug(row.open_loop_id)}",
                    type="open_loop",
                    title=row.title,
                    body=body,
                    metadata={
                        "open_loop_id": row.open_loop_id,
                        "artifact_id": row.artifact_id,
                        "evidence_refs": row.evidence_refs,
                        "keywords": keywords,
                        "permissions": ["memory"],
                    },
                    layer=ContextLayer.RUNTIME,
                    source_uri=f"sqlite://open_loop_items/{row.open_loop_id}",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        conflicts = self.artifact_store.list_artifacts(
            artifact_types=[DistilledArtifactType.CONFLICT],
            limit=10,
        )
        for row in conflicts:
            body = _trim_text(
                f"Conflict: {row.title}\nConfidence: {row.confidence:.2f}\n\n{row.body}"
            )
            items.append(
                ContextItem(
                    id=f"conflict:{_slug(row.artifact_id)}",
                    type="conflict",
                    title=row.title,
                    body=body,
                    metadata={
                        "artifact_id": row.artifact_id,
                        "confidence": row.confidence,
                        "permissions": ["memory"],
                    },
                    layer=ContextLayer.RUNTIME,
                    source_uri=f"sqlite://distilled_artifacts/{row.artifact_id}",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        return items

    def _compile_memory(self) -> list[ContextItem]:
        store = MemoryStore(self.memory_db_path)
        rows = store.ltm_list(limit=_MAX_MEMORY_ITEMS, status="active")
        now = _utc_now()
        items: list[ContextItem] = []
        for row in rows:
            content = str(row.content or "").strip()
            if not content:
                continue
            item_id = f"memory:{_slug(row.memory_id)}"
            keywords = _extract_keywords(row.category, content, " ".join(row.entities))
            body_lines = [
                f"Category: {row.category}",
                f"Importance: {row.importance:.2f}",
            ]
            if row.pinned:
                body_lines.append("Pinned: yes")
            if row.entities:
                body_lines.append(f"Entities: {', '.join(row.entities[:8])}")
            if keywords:
                body_lines.append(f"Keywords: {', '.join(keywords)}")
            body_lines.extend(["", content])
            body = _trim_text("\n".join(body_lines))
            items.append(
                ContextItem(
                    id=item_id,
                    type="memory",
                    title=f"{row.category}:{row.memory_id}",
                    body=body,
                    metadata={
                        "memory_id": row.memory_id,
                        "category": row.category,
                        "importance": row.importance,
                        "pinned": row.pinned,
                        "entities": row.entities,
                        "keywords": keywords,
                        "permissions": ["memory"],
                    },
                    layer=ContextLayer.MEMORY,
                    source_uri=f"sqlite://long_term_memories/{row.memory_id}",
                    hash=_sha(body),
                    created_at=now,
                    updated_at=now,
                )
            )
        return items

    def _persist_items(self, items: list[ContextItem]) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute("DELETE FROM context_items")
            for item in items:
                conn.execute(
                    """
                    INSERT INTO context_items (
                        id, type, title, body, metadata_json, layer, source_uri, hash, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        type=excluded.type,
                        title=excluded.title,
                        body=excluded.body,
                        metadata_json=excluded.metadata_json,
                        layer=excluded.layer,
                        source_uri=excluded.source_uri,
                        hash=excluded.hash,
                        updated_at=excluded.updated_at
                    """,  # noqa: E501
                    (
                        item.id,
                        item.type,
                        item.title,
                        item.body,
                        json.dumps(item.metadata, ensure_ascii=True, sort_keys=True),
                        item.layer.value,
                        item.source_uri,
                        item.hash,
                        item.created_at,
                        item.updated_at,
                    ),
                )

    def _embed_items(self, items: list[ContextItem]) -> None:
        if not items:
            return
        chunks: list[Chunk] = []
        for index, item in enumerate(items):
            chunks.append(
                Chunk(
                    content=item.body,
                    source_path=Path(f"context_items/{item.id}.md"),
                    heading=item.title,
                    chunk_index=index,
                    doc_title=item.title,
                )
            )
        self.vector_store.add_chunks(chunks)


__all__ = ["ContextCompiler"]

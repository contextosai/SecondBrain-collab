"""Deterministic context graph builder from local vault markdown."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from pathlib import Path

import frontmatter

from brain.utils.hidden_paths import is_hidden_path

from .models import GraphEdge, GraphNode
from .store import ContextGraphStore

WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_\-/]+)")
PERSON_RE = re.compile(r"(?:^|\s)@([A-Za-z0-9_\-.]+)")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "item"


def _node_id(node_type: str, name: str) -> str:
    digest = hashlib.sha1(f"{node_type}:{name}".encode("utf-8")).hexdigest()[:12]
    return f"{node_type.lower()}_{_slug(name)}_{digest}"


def _edge_id(from_node_id: str, to_node_id: str, edge_type: str, evidence: str) -> str:
    digest = hashlib.sha1(
        f"{from_node_id}:{to_node_id}:{edge_type}:{evidence}".encode("utf-8")
    ).hexdigest()[:14]
    return f"edge_{digest}"


def _json_safe(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


class ContextGraphBuilder:
    """Build graph nodes/edges using markdown/frontmatter/link/tag heuristics."""

    def __init__(self, store: ContextGraphStore, vault_path: Path):
        self.store = store
        self.vault_path = Path(vault_path)

    def build(self) -> dict[str, int]:
        if not self.vault_path.exists():
            return {"files": 0, "nodes": 0, "edges": 0}

        files = [
            path
            for path in self.vault_path.rglob("*.md")
            if not is_hidden_path(path, self.vault_path)
        ]
        for md_file in files:
            self._process_markdown(md_file)

        counts = self.store.counts()
        return {"files": len(files), "nodes": counts["nodes"], "edges": counts["edges"]}

    def _process_markdown(self, md_file: Path) -> None:
        rel = str(md_file.relative_to(self.vault_path))
        try:
            post = frontmatter.load(md_file)
            content = post.content
            meta = dict(post.metadata)
        except Exception:
            content = md_file.read_text(encoding="utf-8", errors="ignore")
            meta = {}

        title = str(meta.get("title") or md_file.stem)
        doc_node = GraphNode(
            node_id=_node_id("Doc", rel),
            node_type="Doc",
            name=title,
            source_path=rel,
            metadata={"path": rel, "frontmatter": _json_safe(meta)},
        )
        self.store.upsert_node(doc_node)

        project_name = str(meta.get("project") or "")
        if project_name:
            project_node = GraphNode(
                node_id=_node_id("Project", project_name),
                node_type="Project",
                name=project_name,
                source_path=rel,
            )
            self.store.upsert_node(project_node)
            self.store.upsert_edge(
                GraphEdge(
                    edge_id=_edge_id(doc_node.node_id, project_node.node_id, "related_to", rel),
                    from_node_id=doc_node.node_id,
                    to_node_id=project_node.node_id,
                    edge_type="related_to",
                    evidence_path=rel,
                )
            )

        lines = content.splitlines()
        for idx, line in enumerate(lines, 1):
            line_clean = line.strip()
            if not line_clean:
                continue

            # Wiki-links become doc/concept mentions.
            for target in WIKILINK_RE.findall(line):
                target_clean = target.strip()
                target_type = (
                    "Doc" if "/" in target_clean or target_clean.endswith(".md") else "Concept"
                )
                target_node = GraphNode(
                    node_id=_node_id(target_type, target_clean),
                    node_type=target_type,
                    name=target_clean,
                )
                self.store.upsert_node(target_node)
                self.store.upsert_edge(
                    GraphEdge(
                        edge_id=_edge_id(
                            doc_node.node_id, target_node.node_id, "references", f"{rel}:{idx}"
                        ),
                        from_node_id=doc_node.node_id,
                        to_node_id=target_node.node_id,
                        edge_type="references",
                        evidence_path=rel,
                        evidence_line=idx,
                    )
                )

            # Tags become concept nodes.
            for tag in TAG_RE.findall(line_clean):
                tag_name = f"#{tag}"
                tag_node = GraphNode(
                    node_id=_node_id("Concept", tag_name),
                    node_type="Concept",
                    name=tag_name,
                )
                self.store.upsert_node(tag_node)
                self.store.upsert_edge(
                    GraphEdge(
                        edge_id=_edge_id(
                            doc_node.node_id, tag_node.node_id, "mentions", f"{rel}:{idx}:tag"
                        ),
                        from_node_id=doc_node.node_id,
                        to_node_id=tag_node.node_id,
                        edge_type="mentions",
                        evidence_path=rel,
                        evidence_line=idx,
                    )
                )

            # @name hints -> Person nodes.
            for person in PERSON_RE.findall(line_clean):
                person_node = GraphNode(
                    node_id=_node_id("Person", person),
                    node_type="Person",
                    name=person,
                )
                self.store.upsert_node(person_node)
                self.store.upsert_edge(
                    GraphEdge(
                        edge_id=_edge_id(
                            doc_node.node_id, person_node.node_id, "mentions", f"{rel}:{idx}:person"
                        ),
                        from_node_id=doc_node.node_id,
                        to_node_id=person_node.node_id,
                        edge_type="mentions",
                        evidence_path=rel,
                        evidence_line=idx,
                    )
                )

            upper = line_clean.upper()
            if "DECISION" in upper:
                decision_title = re.sub(
                    r"^\*+\s*DECISION[:\s-]*", "", line_clean, flags=re.IGNORECASE
                ).strip()
                decision_title = decision_title or f"Decision@{rel}:{idx}"
                decision_node = GraphNode(
                    node_id=_node_id("Decision", decision_title),
                    node_type="Decision",
                    name=decision_title,
                    source_path=rel,
                )
                self.store.upsert_node(decision_node)
                self.store.upsert_edge(
                    GraphEdge(
                        edge_id=_edge_id(
                            doc_node.node_id, decision_node.node_id, "decides", f"{rel}:{idx}"
                        ),
                        from_node_id=doc_node.node_id,
                        to_node_id=decision_node.node_id,
                        edge_type="decides",
                        evidence_path=rel,
                        evidence_line=idx,
                    )
                )

            if "TODO:" in upper or "OPENLOOP:" in upper:
                task_title = re.sub(
                    r".*(TODO|OPENLOOP):\s*", "", line_clean, flags=re.IGNORECASE
                ).strip()
                task_title = task_title or f"Task@{rel}:{idx}"
                task_node = GraphNode(
                    node_id=_node_id("Task", task_title),
                    node_type="Task",
                    name=task_title,
                    source_path=rel,
                )
                self.store.upsert_node(task_node)
                self.store.upsert_edge(
                    GraphEdge(
                        edge_id=_edge_id(
                            doc_node.node_id, task_node.node_id, "blocks", f"{rel}:{idx}"
                        ),
                        from_node_id=doc_node.node_id,
                        to_node_id=task_node.node_id,
                        edge_type="blocks",
                        evidence_path=rel,
                        evidence_line=idx,
                    )
                )

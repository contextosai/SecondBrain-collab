"""Decision catalog extraction and lookup."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from brain.state.db import get_connection
from brain.db.topology import StateDatabase, resolve_db_path


DECISION_LINE_RE = re.compile(
    r"^(?:[-*+]\s+)?(?:\*\*)?DECISION(?:\s*\[[^\]]+\])?(?:\*\*)?\s*:?\s*(.+)$",
    re.IGNORECASE,
)


@dataclass
class DecisionRecord:
    decision_id: str
    title: str
    rationale: str | None
    alternatives: list[str]
    impacted_entities: list[str]
    source_path: str
    line_no: int
    project: str | None = None


def _mk_decision_id(source_path: str, line_no: int, title: str) -> str:
    digest = hashlib.sha1(f"{source_path}:{line_no}:{title}".encode("utf-8")).hexdigest()[:12]
    return f"dec_{digest}"


class DecisionCatalog:
    """SQLite-backed decision catalog."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def extract_from_markdown(
        self, md_file: Path, project: str | None = None
    ) -> list[DecisionRecord]:
        text = md_file.read_text(encoding="utf-8")
        lines = text.splitlines()
        decisions: list[DecisionRecord] = []
        for idx, line in enumerate(lines, 1):
            match = DECISION_LINE_RE.search(line.strip())
            if not match:
                continue
            title = match.group(1).strip() or f"Decision@{idx}"
            context_window = "\n".join(lines[idx : min(idx + 6, len(lines))])
            rationale = self._extract_prefixed_value(context_window, "rationale")
            alternatives = self._extract_list_values(context_window, "alternative")
            impacted = re.findall(r"\[\[([^\]]+)\]\]|#([A-Za-z0-9_\-/]+)", context_window)
            impacted_entities = [a or b for a, b in impacted if (a or b)]

            record = DecisionRecord(
                decision_id=_mk_decision_id(str(md_file), idx, title),
                title=title,
                rationale=rationale,
                alternatives=alternatives,
                impacted_entities=impacted_entities,
                source_path=str(md_file),
                line_no=idx,
                project=project,
            )
            decisions.append(record)
            self._upsert(record)
        return decisions

    @staticmethod
    def _extract_prefixed_value(text: str, key: str) -> str | None:
        pattern = re.compile(rf"{re.escape(key)}\s*:\s*(.+)", re.IGNORECASE)
        for line in text.splitlines():
            m = pattern.search(line.strip())
            if m:
                return m.group(1).strip()
        return None

    @staticmethod
    def _extract_list_values(text: str, key: str) -> list[str]:
        vals: list[str] = []
        pattern = re.compile(rf"{re.escape(key)}\s*:\s*(.+)", re.IGNORECASE)
        for line in text.splitlines():
            m = pattern.search(line.strip())
            if m:
                vals.append(m.group(1).strip())
            elif line.strip().startswith("- "):
                vals.append(line.strip()[2:].strip())
        return vals

    def _upsert(self, record: DecisionRecord) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO decision_catalog (
                    decision_id, title, rationale, alternatives_json, impacted_entities_json,
                    source_path, line_no, project, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(decision_id) DO UPDATE SET
                    title=excluded.title,
                    rationale=excluded.rationale,
                    alternatives_json=excluded.alternatives_json,
                    impacted_entities_json=excluded.impacted_entities_json,
                    source_path=excluded.source_path,
                    line_no=excluded.line_no,
                    project=excluded.project
                """,
                (
                    record.decision_id,
                    record.title,
                    record.rationale,
                    json.dumps(record.alternatives, ensure_ascii=True),
                    json.dumps(record.impacted_entities, ensure_ascii=True),
                    record.source_path,
                    record.line_no,
                    record.project,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def list(self, project: str | None = None, limit: int = 100) -> list[dict]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if project:
                rows = conn.execute(
                    """
                    SELECT * FROM decision_catalog
                    WHERE project = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (project, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM decision_catalog
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(row) for row in rows]

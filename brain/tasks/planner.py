"""Deterministic task graph planner."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, resolve_db_path
from brain.institutional import InstitutionalMemoryStore
from brain.state.db import get_connection

from .catalog import template_constraints
from .intent_risk import IntentRiskClassifier
from .model import TaskGraph, TaskStep


def _mk_task_graph_id(goal: str) -> str:
    digest = hashlib.sha1(
        f"{goal}:{datetime.now(timezone.utc).isoformat()}".encode("utf-8")
    ).hexdigest()[:12]
    return f"tg_{digest}"


_ARTIFACT_OUTPUT_KEYS = {
    "artifact",
    "artifacts",
    "artifact_path",
    "artifact_paths",
    "deck_path",
    "document_path",
    "file",
    "files",
    "output_file",
    "output_files",
    "output_path",
    "output_paths",
    "path",
    "paths",
    "rendered_path",
    "screenshot",
    "screenshots",
    "ui_artifact",
}


def _default_verification_plan(goal: str, steps: list[TaskStep]) -> dict:
    """Attach a verification placeholder to every task graph.

    Deterministic task graphs often do not know their final artifact until run
    time. Keeping an explicit empty plan lets later execution or operators add
    concrete checks while `sb verify` can distinguish "unverified" from "not
    modeled".
    """

    checks = _verification_checks_for_steps(steps)
    plan = {
        "schema_version": "verification_plan.v1",
        "goal": goal,
        "checks": checks,
        "status": "ready" if checks else "unverified_until_checks_added",
        "supported_check_types": [
            "command",
            "grep",
            "file_exists",
            "json_schema",
            "artifact_validation",
        ],
        "success_criteria": [
            "Plan maps to existing architecture",
            "Mutating steps have approval or checkpoint coverage",
            "Concrete output checks are added before claiming completion",
        ],
        "unverified_reason": (
            "No deterministic output artifact is known at planning time. Add command, grep, "
            "file_exists, json_schema, or artifact_validation checks before final approval."
        ),
        "step_refs": [step.step_id for step in steps],
    }
    if checks:
        plan["unverified_reason"] = ""
        plan["generated_from"] = "task_step_outputs"
    return plan


def _verification_checks_for_steps(steps: list[TaskStep]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for step in steps:
        for path in _artifact_paths_from_output(step.output):
            if path in seen:
                continue
            seen.add(path)
            checks.append(_artifact_check_for_path(path, step.step_id))
    return checks


def _verification_checks_for_declared_outputs(metadata: dict) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in ("declared_outputs", "expected_outputs", "output_artifacts", "artifacts"):
        for path in _artifact_paths_from_value(metadata.get(key)):
            if path in seen:
                continue
            seen.add(path)
            checks.append(_artifact_check_for_path(path, "declared"))
    return checks


def _artifact_paths_from_output(output: dict | None) -> list[str]:
    if not isinstance(output, dict):
        return []
    paths: list[str] = []
    for key, value in output.items():
        if key in _ARTIFACT_OUTPUT_KEYS or key.endswith("_path") or key.endswith("_paths"):
            paths.extend(_artifact_paths_from_value(value))
    return _dedupe_strings(paths)


def _artifact_paths_from_value(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if _looks_like_artifact_path(value) else []
    if isinstance(value, Path):
        return [str(value)]
    if isinstance(value, dict):
        nested: list[str] = []
        for key in ("path", "file", "artifact_path", "output_path", "url"):
            nested.extend(_artifact_paths_from_value(value.get(key)))
        return nested
    if isinstance(value, (list, tuple, set)):
        paths: list[str] = []
        for item in value:
            paths.extend(_artifact_paths_from_value(item))
        return paths
    return []


def _looks_like_artifact_path(value: str) -> bool:
    text = value.strip()
    if not text or "\n" in text:
        return False
    if text.startswith(("http://", "https://")):
        return False
    return bool(Path(text).suffix)


def _artifact_check_for_path(path: str, step_id: str) -> dict[str, Any]:
    suffix = Path(path).suffix.lower()
    artifact_kind = _artifact_kind_for_suffix(suffix)
    check: dict[str, Any] = {
        "type": "artifact_validation",
        "name": f"{step_id}:artifact:{Path(path).name or path}",
        "path": path,
        "artifact_kind": artifact_kind,
        "min_size_bytes": _min_size_for_artifact_kind(artifact_kind),
        "required": True,
        "source_step_id": step_id,
    }
    if suffix:
        check["suffix"] = suffix
    if artifact_kind in {"screenshot", "image"}:
        check["min_width"] = 1
        check["min_height"] = 1
        check["min_pixels"] = 1
        expected_image_type = _expected_image_type_for_suffix(suffix)
        if expected_image_type:
            check["expected_image_type"] = expected_image_type
    elif artifact_kind == "rendered_ui":
        check["require_body"] = True
        check["min_visible_text_chars"] = 1
    elif artifact_kind == "json_data":
        check["min_size_bytes"] = 2
    return check


def _artifact_kind_for_suffix(suffix: str) -> str:
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        return "screenshot"
    if suffix in {".html", ".htm"}:
        return "rendered_ui"
    if suffix == ".json":
        return "json_data"
    if suffix in {".pptx", ".key"}:
        return "deck"
    if suffix in {".pdf", ".docx", ".md", ".markdown", ".txt"}:
        return "document"
    return "generic"


def _expected_image_type_for_suffix(suffix: str) -> str | None:
    if suffix in {".jpg", ".jpeg"}:
        return "jpeg"
    if suffix in {".png", ".gif", ".webp"}:
        return suffix.removeprefix(".")
    return None


def _min_size_for_artifact_kind(artifact_kind: str) -> int:
    if artifact_kind in {"deck", "document", "rendered_ui", "json_data"}:
        return 8
    return 1


def _dedupe_checks(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for check in checks:
        key = (str(check.get("type") or ""), str(check.get("path") or ""))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(check)
    return deduped


class TaskPlanner:
    """Plan dependency-aware task graphs using local heuristics."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        run_migrations(self.db_path)
        self.classifier = IntentRiskClassifier()

    def plan(self, goal: str) -> TaskGraph:
        lower = goal.lower()
        assessment = self.classifier.classify(goal)
        risk = assessment.risk_level
        steps = self._build_steps_for_template(assessment.template_id)
        if any(k in lower for k in ("ingest", "index", "update", "write")):
            steps.append(
                TaskStep(
                    step_id="s4",
                    title="Optional local ingest/index update",
                    description="Run ingest only with explicit confirmation.",
                    dependencies=["s3"],
                    tool_requirements=["ingest"],
                    write_action=True,
                    risk_level="medium",
                )
            )
            risk = "medium" if risk == "low" else risk
        constraints = template_constraints(assessment.template_id, risk)

        graph = TaskGraph(
            task_graph_id=_mk_task_graph_id(goal),
            goal=goal,
            risk_level=risk,
            metadata={
                "intent": assessment.intent,
                "template_id": assessment.template_id,
                "intent_confidence": assessment.confidence,
                "risk_signals": list(assessment.signals),
                "template_constraints": constraints,
                "verification_plan": _default_verification_plan(goal, steps),
            },
            steps=steps,
        )
        self._attach_institutional_precedents(graph)
        self._persist(graph)
        self._persist_plan_artifact(graph)
        return graph

    def _attach_institutional_precedents(self, graph: TaskGraph) -> None:
        tool_ids = [tool_id for step in graph.steps for tool_id in step.tool_requirements]
        context = InstitutionalMemoryStore(self.db_path).planning_context_for_tools(
            tool_ids,
            protocol_id="constitutional_society_v1",
        )
        if not context:
            return
        step_annotations: dict[str, dict[str, list[str]]] = {}
        graph_refs: list[str] = []
        graph_notes: list[str] = []
        for step in graph.steps:
            refs: list[str] = []
            notes: list[str] = []
            for tool_id in step.tool_requirements:
                payload = context.get(tool_id)
                if not payload:
                    continue
                refs.extend([str(ref) for ref in payload.get("record_refs", []) if str(ref)])
                notes.extend([str(note) for note in payload.get("notes", []) if str(note)])
            if not refs and not notes:
                continue
            step.verification_refs = _dedupe_strings(refs)
            step.uncertainty = _dedupe_strings(notes)
            graph_refs.extend(step.verification_refs)
            graph_notes.extend(step.uncertainty)
            step_annotations[step.step_id] = {
                "verification_refs": list(step.verification_refs),
                "uncertainty": list(step.uncertainty),
            }
        if step_annotations:
            graph.verification_refs = _dedupe_strings(graph_refs)
            graph.uncertainty = _dedupe_strings(graph_notes)
            graph.metadata["institutional_precedents"] = context
            graph.metadata["institutional_step_annotations"] = step_annotations
            graph.metadata["institutional_precedent_refs"] = list(graph.verification_refs)

    def _build_steps_for_template(self, template_id: str) -> list[TaskStep]:
        if template_id == "tpl_decision_review":
            step2_title = "Review policy and decision history"
            step2_description = "Pull relevant governance decisions from catalog."
            step3_title = "Draft decision summary"
            step3_description = "Assemble a recommendation grounded in local policy evidence."
        elif template_id == "tpl_research_local":
            step2_title = "Collect prior findings and decisions"
            step2_description = "Pull relevant findings from decision catalog for synthesis."
            step3_title = "Draft research synthesis"
            step3_description = "Assemble a concise research brief grounded in local evidence."
        elif template_id == "tpl_summary_local":
            step2_title = "Collect key decisions and open loops"
            step2_description = "Pull relevant decisions and unresolved threads from catalog."
            step3_title = "Draft summary artifact"
            step3_description = "Assemble a concise summary grounded in local evidence."
        elif template_id == "tpl_drafting_local":
            step2_title = "Review decision constraints"
            step2_description = "Pull relevant constraints and decisions from catalog."
            step3_title = "Draft content artifact"
            step3_description = "Assemble a draft grounded in local context and constraints."
        elif template_id == "tpl_maintenance_local":
            step2_title = "Review prior maintenance decisions"
            step2_description = "Pull related maintenance decisions from catalog."
            step3_title = "Prepare maintenance execution artifact"
            step3_description = "Assemble maintenance notes grounded in local evidence."
        else:
            step2_title = "Review prior decisions"
            step2_description = "Pull relevant decisions from catalog."
            step3_title = "Draft output artifact"
            step3_description = "Assemble a concise result grounded in local evidence."

        return [
            TaskStep(
                step_id="s1",
                title="Gather local context",
                description="Search vault and open loops for relevant context.",
                tool_requirements=["vault_search"],
                risk_level="low",
            ),
            TaskStep(
                step_id="s2",
                title=step2_title,
                description=step2_description,
                dependencies=["s1"],
                tool_requirements=["decision_lookup"],
                risk_level="low",
            ),
            TaskStep(
                step_id="s3",
                title=step3_title,
                description=step3_description,
                dependencies=["s1", "s2"],
                tool_requirements=["filesystem_read"],
                risk_level="low",
            ),
        ]

    def _persist(self, graph: TaskGraph) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO task_graphs (task_graph_id, goal, risk_level, status, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    graph.task_graph_id,
                    graph.goal,
                    graph.risk_level,
                    graph.status,
                    json.dumps(graph.metadata, ensure_ascii=True),
                    graph.created_at,
                ),
            )
            conn.execute("DELETE FROM task_steps WHERE task_graph_id = ?", (graph.task_graph_id,))
            for step in graph.steps:
                conn.execute(
                    """
                    INSERT INTO task_steps (
                        task_graph_id, step_id, title, description, dependencies_json,
                        tool_requirements_json, write_action, status, output_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        graph.task_graph_id,
                        step.step_id,
                        step.title,
                        step.description,
                        json.dumps(step.dependencies, ensure_ascii=True),
                        json.dumps(step.tool_requirements, ensure_ascii=True),
                        1 if step.write_action else 0,
                        step.status,
                        json.dumps(step.output, ensure_ascii=True) if step.output else None,
                    ),
                )

    def _persist_plan_artifact(self, graph: TaskGraph, permission_mode: str = "ask") -> None:
        plan_json = graph.model_dump_json()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO plan_artifacts (
                    plan_id,
                    task_graph_id,
                    goal,
                    plan_json,
                    status,
                    permission_mode,
                    metadata_json,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    graph.task_graph_id,
                    graph.task_graph_id,
                    graph.goal,
                    plan_json,
                    "planned",
                    permission_mode,
                    json.dumps(self._plan_artifact_metadata(graph), ensure_ascii=True),
                    graph.created_at,
                ),
            )

    @staticmethod
    def _plan_artifact_metadata(graph: TaskGraph) -> dict:
        workspace_required = any(step.write_action for step in graph.steps)
        payload = {
            "risk_level": graph.risk_level,
            "intent": graph.metadata.get("intent"),
            "template_id": graph.metadata.get("template_id"),
            "intent_confidence": graph.metadata.get("intent_confidence"),
            "template_constraints": graph.metadata.get("template_constraints"),
            "workspace_required": workspace_required,
            "preferred_sandbox_mode": "workspace-write" if workspace_required else "read-only",
        }
        if "a2a_delegate" in graph.metadata:
            payload["a2a_delegate"] = graph.metadata.get("a2a_delegate")
        return payload

    def replace_graph(self, graph: TaskGraph, *, sync_plan_artifact: bool = True) -> None:
        """Persist graph changes and optionally sync the existing plan artifact payload."""
        self._persist(graph)
        if not sync_plan_artifact:
            return

        with get_connection(self.db_path) as conn:
            plan_json = graph.model_dump_json()
            metadata_json = json.dumps(self._plan_artifact_metadata(graph), ensure_ascii=True)
            cursor = conn.execute(
                """
                UPDATE plan_artifacts
                SET goal = ?, plan_json = ?, metadata_json = ?
                WHERE task_graph_id = ?
                """,
                (graph.goal, plan_json, metadata_json, graph.task_graph_id),
            )
            if (cursor.rowcount or 0) == 0:
                self._persist_plan_artifact(graph)

    def load(self, task_graph_id: str) -> TaskGraph | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            graph_row = conn.execute(
                "SELECT * FROM task_graphs WHERE task_graph_id = ?",
                (task_graph_id,),
            ).fetchone()
            if not graph_row:
                return None
            step_rows = conn.execute(
                """
                SELECT * FROM task_steps
                WHERE task_graph_id = ?
                ORDER BY id ASC
                """,
                (task_graph_id,),
            ).fetchall()

        steps = []
        for row in step_rows:
            deps = json.loads(row["dependencies_json"] or "[]")
            reqs = json.loads(row["tool_requirements_json"] or "[]")
            output = json.loads(row["output_json"]) if row["output_json"] else None
            steps.append(
                TaskStep(
                    step_id=row["step_id"],
                    title=row["title"],
                    description=row["description"] or "",
                    dependencies=deps,
                    tool_requirements=reqs,
                    write_action=bool(row["write_action"]),
                    status=row["status"],
                    output=output,
                )
            )
        graph = TaskGraph(
            task_graph_id=graph_row["task_graph_id"],
            goal=graph_row["goal"],
            risk_level=graph_row["risk_level"],
            status=graph_row["status"],
            created_at=graph_row["created_at"],
            metadata=json.loads(graph_row["metadata_json"] or "{}"),
            steps=steps,
        )
        self._restore_institutional_step_annotations(graph)
        self._refresh_verification_plan_from_outputs(graph)
        return graph

    @staticmethod
    def _restore_institutional_step_annotations(graph: TaskGraph) -> None:
        metadata = graph.metadata if isinstance(graph.metadata, dict) else {}
        annotations = metadata.get("institutional_step_annotations")
        if not isinstance(annotations, dict):
            return
        graph.verification_refs = _dedupe_strings(metadata.get("institutional_precedent_refs", []))
        for step in graph.steps:
            payload = annotations.get(step.step_id)
            if not isinstance(payload, dict):
                continue
            step.verification_refs = _dedupe_strings(payload.get("verification_refs", []))
            step.uncertainty = _dedupe_strings(payload.get("uncertainty", []))

    def update_step(self, task_graph_id: str, step: TaskStep) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE task_steps
                SET status = ?, output_json = ?
                WHERE task_graph_id = ? AND step_id = ?
                """,
                (
                    step.status,
                    json.dumps(step.output, ensure_ascii=True) if step.output else None,
                    task_graph_id,
                    step.step_id,
                ),
            )

    @staticmethod
    def _refresh_verification_plan_from_outputs(graph: TaskGraph) -> None:
        checks = _dedupe_checks(
            [
                *_verification_checks_for_steps(graph.steps),
                *_verification_checks_for_declared_outputs(graph.metadata),
            ]
        )
        if not checks:
            return
        current = graph.metadata.get("verification_plan")
        plan = (
            current
            if isinstance(current, dict)
            else _default_verification_plan(graph.goal, graph.steps)
        )
        existing_checks = plan.get("checks")
        if isinstance(existing_checks, list) and existing_checks:
            existing_keys = {
                (str(check.get("type") or ""), str(check.get("path") or ""))
                for check in existing_checks
                if isinstance(check, dict)
            }
            for check in checks:
                key = (str(check.get("type") or ""), str(check.get("path") or ""))
                if key not in existing_keys:
                    existing_checks.append(check)
            plan["checks"] = existing_checks
        else:
            plan["checks"] = checks
        plan["status"] = "ready"
        plan["unverified_reason"] = ""
        plan["generated_from"] = "task_step_outputs"
        graph.metadata["verification_plan"] = plan

    def update_graph_status(self, task_graph_id: str, status: str) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                "UPDATE task_graphs SET status = ? WHERE task_graph_id = ?",
                (status, task_graph_id),
            )

    def get_plan_artifact(self, task_graph_id: str) -> dict | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT plan_id, task_graph_id, goal, plan_json, status, permission_mode,
                       metadata_json, created_at, approved_at, executed_at
                FROM plan_artifacts
                WHERE task_graph_id = ?
                """,
                (task_graph_id,),
            ).fetchone()
            return dict(row) if row else None

    def approve_plan(self, task_graph_id: str, approved_at: str | None = None) -> bool:
        approved_ts = approved_at or datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE plan_artifacts
                SET status = 'approved', approved_at = ?
                WHERE task_graph_id = ? AND status IN ('planned', 'draft')
                """,
                (approved_ts, task_graph_id),
            )
            return (cursor.rowcount or 0) > 0

    def mark_executed(self, task_graph_id: str, executed_at: str | None = None) -> bool:
        executed_ts = executed_at or datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE plan_artifacts
                SET status = 'executed', executed_at = ?
                WHERE task_graph_id = ? AND status IN ('approved', 'planned')
                """,
                (executed_ts, task_graph_id),
            )
            return (cursor.rowcount or 0) > 0


def _dedupe_strings(values: list[str] | tuple[str, ...] | set[str] | object) -> list[str]:
    if not isinstance(values, (list, tuple, set)):
        return []
    deduped: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped

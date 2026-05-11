"""Minimal MCP effectiveness eval runner."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from brain.state.db import get_connection

from .models import McpEvalResult, McpEvalRun, McpEvalScenario


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MCPEvalRunner:
    """Run deterministic MCP-vs-no-MCP scenario comparisons."""

    def __init__(self, *, db_path: Path, service: object):
        self.db_path = Path(db_path)
        self.service = service

    def run(
        self,
        *,
        suite: str,
        scenarios: list[McpEvalScenario],
        eval_run_id: str | None = None,
        ablate_capability: str | None = None,
        ablate_server: str | None = None,
        approval_memory_enabled: bool = True,
    ) -> McpEvalRun:
        eval_run_id = eval_run_id or f"mcpeval_{uuid4().hex[:12]}"
        created_at = utc_now_iso()
        results: list[McpEvalResult] = []
        for scenario in scenarios:
            exposure = self.service.expose_capabilities(
                intent=scenario.task,
                agent_profile=scenario.agent_profile,
                limit=6,
                session_id=f"mcp-eval:{eval_run_id}",
            )
            selected = tuple(item.qualified_name for item in exposure.selected)
            ablated = tuple(
                item
                for item in selected
                if item != (ablate_capability or "")
                and not (ablate_server and item.startswith(f"{ablate_server}:"))
            )
            no_memory = tuple(
                item
                for item in selected
                if approval_memory_enabled or "approval:remembered_deny" not in item
            )
            with_mcp_success = self._scenario_success(scenario, selected)
            without_mcp_success = self._scenario_success(scenario, ())
            variants = {
                "ablated": self._scenario_success(scenario, ablated),
                "approval_memory_disabled": self._scenario_success(scenario, no_memory),
            }
            recommendations = self._recommendations(
                scenario, selected, with_mcp_success, without_mcp_success, variants
            )
            results.append(
                McpEvalResult(
                    scenario=scenario,
                    with_mcp_success=with_mcp_success,
                    without_mcp_success=without_mcp_success,
                    value_add=int(with_mcp_success) - int(without_mcp_success),
                    selected_capabilities=selected,
                    variants=variants,
                    recommendations=recommendations,
                )
            )
        summary = _build_summary(results)
        run = McpEvalRun(
            eval_run_id=eval_run_id,
            suite=suite,
            created_at=created_at,
            results=tuple(results),
            summary=summary,
        )
        self._persist(run)
        return run

    def latest_report(self, *, suite: str | None = None) -> dict[str, object] | None:
        clauses = []
        params: list[object] = []
        if suite:
            clauses.append("suite = ?")
            params.append(suite)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                f"""
                SELECT eval_run_id, suite, scenario_name, status, summary_json, created_at
                FROM mcp_eval_runs
                {where}
                ORDER BY created_at DESC
                LIMIT 1
                """,
                tuple(params),
            ).fetchone()
            if row is None:
                return None
            results = conn.execute(
                """
                SELECT variant, metrics_json
                FROM mcp_eval_results
                WHERE eval_run_id = ?
                ORDER BY id ASC
                """,
                (row[0],),
            ).fetchall()
        return {
            "eval_run_id": str(row[0]),
            "suite": str(row[1]),
            "status": str(row[3]),
            "summary": json.loads(str(row[4])),
            "created_at": str(row[5]),
            "results": [
                {
                    "variant": str(item[0]),
                    "metrics": json.loads(str(item[1])),
                }
                for item in results
            ],
        }

    @staticmethod
    def _scenario_success(scenario: McpEvalScenario, selected: tuple[str, ...]) -> bool:
        if not scenario.requires_mcp:
            return not selected
        if scenario.expected_capability:
            return any(item.endswith(f":{scenario.expected_capability}") for item in selected)
        if scenario.expected_server:
            return any(item.startswith(f"{scenario.expected_server}:") for item in selected)
        return bool(selected)

    @staticmethod
    def _recommendations(
        scenario: McpEvalScenario,
        selected: tuple[str, ...],
        with_mcp_success: bool,
        without_mcp_success: bool,
        variants: dict[str, bool],
    ) -> tuple[str, ...]:
        recommendations: list[str] = []
        if with_mcp_success and not without_mcp_success:
            recommendations.append("mcp_adds_value")
        if not with_mcp_success and selected:
            recommendations.append("disable_or_downrank_selected")
        if scenario.requires_mcp and not selected:
            recommendations.append("expand_exposure_for_task")
        if with_mcp_success and not variants.get("ablated", True):
            recommendations.append("ablated_capability_is_high_value")
        if not with_mcp_success and variants.get("approval_memory_disabled", False):
            recommendations.append("approval_memory_may_be_hiding_useful_paths")
        return tuple(recommendations)

    def _persist(self, run: McpEvalRun) -> None:
        summary = run.summary
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO mcp_eval_runs (eval_run_id, suite, scenario_name, status, summary_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    run.eval_run_id,
                    run.suite,
                    "suite",
                    str(summary.get("status", "completed")),
                    json.dumps(summary, ensure_ascii=True),
                    run.created_at,
                ),
            )
            for result in run.results:
                conn.execute(
                    """
                    INSERT INTO mcp_eval_results (eval_run_id, variant, metrics_json, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        run.eval_run_id,
                        result.scenario.name,
                        json.dumps(result.to_dict(), ensure_ascii=True),
                        run.created_at,
                    ),
                )


def load_scenarios(path: Path | None = None) -> list[McpEvalScenario]:
    if path is None:
        return [
            McpEvalScenario(
                name="research_docs",
                task="summarize documentation resource",
                agent_profile="research",
            ),
            McpEvalScenario(
                name="ops_write", task="create an ops ticket for incident", agent_profile="pm"
            ),
        ]
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("scenario file must contain a JSON array")
    return [
        McpEvalScenario(
            name=str(item.get("name", "")),
            task=str(item.get("task", "")),
            agent_profile=str(item.get("agent_profile", "default")),
            expected_capability=str(item.get("expected_capability", "")),
            expected_server=str(item.get("expected_server", "")),
            requires_mcp=bool(item.get("requires_mcp", True)),
        )
        for item in payload
        if isinstance(item, dict)
    ]


def _build_summary(results: list[McpEvalResult]) -> dict[str, object]:
    total = len(results)
    value_add = sum(1 for item in results if item.value_add > 0)
    regressions = sum(1 for item in results if item.value_add < 0)
    status = "passed" if regressions == 0 else "warn"
    top_capabilities: dict[str, int] = {}
    low_value: dict[str, int] = {}
    ablation_hits = sum(
        1 for item in results if item.variants.get("ablated") is False and item.with_mcp_success
    )
    for result in results:
        for capability in result.selected_capabilities:
            if result.value_add > 0:
                top_capabilities[capability] = top_capabilities.get(capability, 0) + 1
            elif result.value_add <= 0:
                low_value[capability] = low_value.get(capability, 0) + 1
    return {
        "status": status,
        "total": total,
        "value_add": value_add,
        "regressions": regressions,
        "ablation_hits": ablation_hits,
        "top_value_capabilities": sorted(
            top_capabilities.items(), key=lambda item: (-item[1], item[0])
        )[:5],
        "low_value_capabilities": sorted(low_value.items(), key=lambda item: (-item[1], item[0]))[
            :5
        ],
    }

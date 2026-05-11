"""Prompt and tool regression helpers for agent workflows."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_eval_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["eval_regression_suite"] = ToolSpec(
        name="eval_regression_suite",
        description="Score a prompt/tool replay suite against golden expectations, latency, and token costs.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "suite_name": {"type": "string"},
                "cases": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Each case may include expected_contains, expected_regex, latency_ms, input_tokens, output_tokens.",  # noqa: E501
                },
                "cost_per_1k_input_tokens": {"type": "number"},
                "cost_per_1k_output_tokens": {"type": "number"},
            },
            "required": ["suite_name", "cases"],
        },
        fn=lambda args: _eval_regression_suite(registry, args),
    )


def _eval_regression_suite(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    suite_name = str(arguments.get("suite_name", "")).strip()
    cases = arguments.get("cases") or []
    if not suite_name:
        return {"error": "suite_name is required"}
    if not isinstance(cases, list):
        return {"error": "cases must be a list"}

    failures: list[dict[str, Any]] = []
    passed = 0
    total_latency_ms = 0
    total_input_tokens = 0
    total_output_tokens = 0
    for case in cases:
        if not isinstance(case, dict):
            failures.append({"name": "unnamed", "error": "case must be an object"})
            continue
        name = str(case.get("name", "unnamed"))
        actual = str(case.get("actual", ""))
        expected_contains = case.get("expected_contains") or []
        expected_regex = case.get("expected_regex")
        latency_ms = int(case.get("latency_ms") or 0)
        total_latency_ms += latency_ms
        total_input_tokens += int(case.get("input_tokens") or 0)
        total_output_tokens += int(case.get("output_tokens") or 0)

        missing = [item for item in expected_contains if str(item) not in actual]
        regex_failed = bool(expected_regex) and re.search(str(expected_regex), actual) is None
        if missing or regex_failed:
            failures.append(
                {
                    "name": name,
                    "missing_contains": missing,
                    "regex_failed": regex_failed,
                    "latency_ms": latency_ms,
                }
            )
            continue
        passed += 1

    input_rate = float(arguments.get("cost_per_1k_input_tokens") or 0.0)
    output_rate = float(arguments.get("cost_per_1k_output_tokens") or 0.0)
    estimated_cost = (total_input_tokens / 1000.0) * input_rate + (
        total_output_tokens / 1000.0
    ) * output_rate

    report = {
        "suite_name": suite_name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_cases": len(cases),
        "passed": passed,
        "failed": len(failures),
        "pass_rate": (passed / len(cases)) if cases else 0.0,
        "total_latency_ms": total_latency_ms,
        "avg_latency_ms": (total_latency_ms / len(cases)) if cases else 0.0,
        "input_tokens": total_input_tokens,
        "output_tokens": total_output_tokens,
        "estimated_cost": round(estimated_cost, 6),
        "failures": failures,
    }
    out_dir = registry.settings.paths.state_dir.parent / "out" / "evals"
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / f"{suite_name.replace(' ', '_')}.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    report["artifacts"] = [str(report_path)]
    return report

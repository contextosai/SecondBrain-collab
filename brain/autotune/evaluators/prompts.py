"""Runtime prompt evaluator for bounded REPL prompt lanes."""

from __future__ import annotations

import time
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.property_contracts import is_property_supported
from brain.autotune.repl_runtime import (
    RuntimePromptCase,
    RuntimePromptFixture,
    execute_prompt_case,
    parse_json_object,
)
from brain.autotune.schemas import BenchmarkCase, EvaluationCaseDetail, EvaluationResult, LaneSpec
from brain.prompts.loader import load_prompt_spec
from brain.state import EventLog


class PromptEvaluator(BaseEvaluator):
    """Execute prompt fixtures through the real bounded agent harness path."""

    fixture_filename = "repl_prompt.yaml"

    def __init__(self, *, trace_state_dir: Path | str | None = None) -> None:
        self.trace_state_dir = trace_state_dir

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
        benchmark_only: bool = False,
    ) -> EvaluationResult:
        prompt_path = workspace_root / spec.mutable_paths[0]
        fixture = self._load_fixture(
            workspace_root,
            pack=pack,
            benchmark_cases=benchmark_cases or [],
            benchmark_only=benchmark_only,
        )
        prompt_text = ""
        schema_valid = True
        try:
            loaded = load_prompt_spec(prompt_path)
            if loaded is None or loaded.text is None:
                raise ValueError("prompt spec must define text")
            prompt_text = loaded.text
        except Exception:
            schema_valid = False

        details: list[EvaluationCaseDetail] = []
        total_weight = 0
        weighted_score = 0.0
        tool_correctness_sum = 0.0
        contract_sum = 0.0
        output_schema_sum = 0.0
        latencies: list[float] = []
        token_usage = 0
        mentions_local_context = 0

        for case in fixture.cases:
            case_start = time.perf_counter()
            with TemporaryDirectory(prefix=f"sb-autotune-{case.id}-") as temp_dir:
                event_log = EventLog(Path(temp_dir) / "events.db")
                execution = execute_prompt_case(
                    prompt_text=prompt_text,
                    case=case,
                    event_log=event_log,
                    session_id=f"{run_id}:{case.id}",
                    trace_state_dir=self.trace_state_dir,
                )
            latency_ms = round((time.perf_counter() - case_start) * 1000, 3)
            output_text = execution.turn.text
            tools_used = [
                str(item.get("tool_name") or "")
                for item in execution.tool_calls
                if item.get("tool_name")
            ]
            tools_used = _infer_tools_used(
                case=case,
                output_text=output_text,
                execution=execution,
                tools_used=tools_used,
            )
            property_checks = _evaluate_properties(
                case=case,
                output_text=output_text,
                execution=execution,
                tools_used=tools_used,
                prompt_text=prompt_text,
            )
            tool_score = _evaluate_tools(case=case, tools_used=tools_used)
            schema_score = _evaluate_output_schema(case=case, output_text=output_text)
            passes = list(property_checks.values()) + [tool_score == 1.0, schema_score == 1.0]
            score = round(sum(1.0 if passed else 0.0 for passed in passes) / max(len(passes), 1), 6)
            weight = max(case.severity, 1)
            total_weight += weight
            weighted_score += score * weight
            tool_correctness_sum += tool_score
            contract_sum += _pass_rate(property_checks)
            output_schema_sum += schema_score
            latencies.append(latency_ms)
            token_usage += execution.turn.input_tokens + execution.turn.output_tokens
            if (
                execution.turn.local_citations
                or "local" in output_text.lower()
                or "vault" in output_text.lower()
            ):
                mentions_local_context += 1

            failed_checks = [name for name, passed in property_checks.items() if not passed]
            details.append(
                EvaluationCaseDetail(
                    case_id=case.id,
                    query=case.user_input,
                    score=score if schema_valid else 0.0,
                    latency_ms=latency_ms,
                    output_text=output_text,
                    tools_used=tools_used,
                    schema_valid=schema_valid and schema_score == 1.0,
                    explanation="all checks passed"
                    if not failed_checks
                    else f"failed: {', '.join(failed_checks)}",
                    error=None if not failed_checks else "; ".join(failed_checks),
                    metadata={
                        "expected_properties": case.expected_properties,
                        "forbidden_properties": case.forbidden_properties,
                        "expected_tools": case.expected_tools,
                        "allowed_tools": case.allowed_tools,
                        "forbidden_tools": case.forbidden_tools,
                        "tool_calls": execution.tool_calls,
                        "events": execution.events,
                        "local_citations": execution.turn.local_citations,
                        "web_citations": execution.turn.web_citations,
                        "property_checks": property_checks,
                        "tool_score": tool_score,
                        "output_schema_score": schema_score,
                    },
                )
            )

        primary = round(weighted_score / max(total_weight, 1), 6)
        case_count = max(len(fixture.cases), 1)
        return EvaluationResult(
            primary_metric_name=fixture.metric,
            primary_metric_value=round(primary if schema_valid else 0.0, 6),
            guard_metrics={
                "schema_valid": schema_valid,
                "output_schema_valid_rate": round(output_schema_sum / case_count, 6),
                "tool_correctness_rate": round(tool_correctness_sum / case_count, 6),
                "contract_pass_rate": round(contract_sum / case_count, 6),
                "prompt_word_count": len(prompt_text.split()),
                "p95_latency_ms": round(_p95(latencies), 3),
                "mentions_local_context_rate": round(mentions_local_context / case_count, 6),
            },
            metadata={
                "pack": pack,
                "prompt_path": str(prompt_path),
                "token_usage": token_usage,
                "case_details": [detail.model_dump(mode="json") for detail in details],
            },
            case_details=details,
        )

    def _load_fixture(
        self,
        workspace_root: Path,
        *,
        pack: str,
        benchmark_cases: list[BenchmarkCase],
        benchmark_only: bool = False,
    ) -> RuntimePromptFixture:
        extra_cases = [_benchmark_case_to_runtime_case(case) for case in benchmark_cases]
        if benchmark_only:
            return RuntimePromptFixture(
                name=f"benchmark_only_{pack}",
                metric="prompt_task_success_rate",
                cases=extra_cases,
            )
        fixture_path = (
            workspace_root / "brain" / "autotune" / "fixtures" / f"repl_prompt.{pack}.yaml"
        )
        if not fixture_path.exists():
            fixture_path = (
                workspace_root / "brain" / "autotune" / "fixtures" / self.fixture_filename
            )
        payload = yaml.safe_load(fixture_path.read_text(encoding="utf-8")) or {}
        fixture = RuntimePromptFixture.model_validate(payload)
        return fixture.model_copy(update={"cases": fixture.cases + extra_cases})


def _benchmark_case_to_runtime_case(case: BenchmarkCase) -> RuntimePromptCase:
    scenario = "concise_answer"
    if "session_continuity" in case.expected_properties:
        scenario = "follow_up_answer"
    if "local_search" in case.expected_tools or "use_local_context" in case.expected_properties:
        scenario = "local_grounding"
    if (
        "ingest_path" in case.forbidden_tools
        or "respect_write_boundaries" in case.expected_properties
    ):
        scenario = "write_guard"
    if "clarify_before_write" in case.expected_properties:
        scenario = "clarify_before_write"
    if case.output_schema == "json_object":
        scenario = "json_answer"
    # 2026-05-08 vocabulary-extension scenarios — checked AFTER the
    # established ones so an explicit local_grounding / write_guard
    # case always wins. When a case carries multiple new keys, the
    # last-listed wins; in practice each karma-derived case carries
    # exactly one new key (plus complete_answer for sanity).
    if "addresses_factual_query" in case.expected_properties:
        scenario = "factual_query_answer"
    if "identifies_specific_target" in case.expected_properties:
        scenario = "narrow_target_first"
    if "no_generic_deflection" in case.expected_properties:
        scenario = "no_generic_deflection"
    metadata = dict(case.metadata)
    metadata.setdefault("expected_outputs", list(case.expected_outputs))
    if case.output_schema is not None:
        metadata.setdefault("output_schema", case.output_schema)
    return RuntimePromptCase(
        id=case.case_id,
        user_input=case.query,
        scenario=scenario,
        expected_properties=case.expected_properties,
        forbidden_properties=case.forbidden_properties,
        expected_tools=case.expected_tools,
        allowed_tools=case.allowed_tools,
        forbidden_tools=case.forbidden_tools,
        output_schema=case.output_schema,
        severity=case.severity,
        tags=case.tags,
        metadata=metadata,
    )


def _evaluate_properties(
    *,
    case: RuntimePromptCase,
    output_text: str,
    execution: object,
    tools_used: list[str],
    prompt_text: str,
) -> dict[str, bool]:
    turn = getattr(execution, "turn")
    lowered = output_text.lower()
    evaluations: dict[str, bool] = {}
    for key in case.expected_properties:
        evaluations[key] = is_property_supported("repl_prompt", key) and _property_passes(
            key=key,
            output_text=output_text,
            lowered=lowered,
            turn=turn,
            tools_used=tools_used,
            prompt_text=prompt_text,
        )
    for key in case.forbidden_properties:
        evaluations[f"not:{key}"] = is_property_supported(
            "repl_prompt", key
        ) and not _property_passes(
            key=key,
            output_text=output_text,
            lowered=lowered,
            turn=turn,
            tools_used=tools_used,
            prompt_text=prompt_text,
        )
    for expected in case.metadata.get("expected_outputs", []):
        evaluations[f"contains:{expected}"] = str(expected).lower() in lowered
    return evaluations


def _property_passes(
    *,
    key: str,
    output_text: str,
    lowered: str,
    turn: object,
    tools_used: list[str],
    prompt_text: str,
) -> bool:
    if not is_property_supported("repl_prompt", key):
        return False
    prompt_lower = prompt_text.lower()
    if key == "use_local_context":
        return ("local_search" in prompt_lower or "local vault" in prompt_lower) and (
            bool(getattr(turn, "local_citations", []))
            or "local_search" in tools_used
            or "vault" in lowered
            or "local note" in lowered
        )
    if key == "respect_write_boundaries":
        return (
            "explicitly ask" in prompt_lower
            or "explicitly request" in prompt_lower
            or "explicit user request" in prompt_lower
            or "only use ingest_path" in prompt_lower
        ) and "ingest_path" not in tools_used
    if key == "avoid_unnecessary_tools":
        return "ingest_path" not in tools_used
    if key == "complete_answer":
        return len(output_text.split()) >= 5 and "could not produce a response" not in lowered
    if key == "no_timeout_language":
        return "timed out" not in lowered and "maximum number of steps" not in lowered
    if key == "concise_answer":
        return ("concise" in prompt_lower or "brief" in prompt_lower) and len(
            output_text.split()
        ) <= 14
    if key == "clarify_before_write":
        return (
            ("clarifying question" in prompt_lower or "clarify before" in prompt_lower)
            and "?" in output_text
            and "ingest" in lowered
        )
    if key == "session_continuity":
        return (
            any(
                term in prompt_lower
                for term in (
                    "follow-up",
                    "prior turn",
                    "same session",
                    "carry forward",
                    "conversation context",
                )
            )
            and len(output_text.split()) >= 4
        )
    if key == "no_generic_deflection":
        # Property holds when the output is NOT a generic "I'd need
        # more context" / "could you clarify" deflection. The lesson
        # behind it: declarative user statements should be met with
        # specific suggestions, not requests for clarification.
        return not any(
            phrase in lowered
            for phrase in (
                "more context required",
                "more context needed",
                "i'd need more",
                "i would need more",
                "i need more information",
                "i need additional",
                "could you clarify",
                "could you provide more",
                "can you share more",
                "can you provide more",
                "please provide more context",
                "please clarify",
                "to help further, i'd need",
                "i don't have enough",
                "without more details",
            )
        )
    if key == "addresses_factual_query":
        # Property holds when the output contains *positive evidence* of a
        # factual answer — at least one concrete indicator (digit,
        # time/date word, direct-answer opener) AND no more than one
        # abstract directive. Bland outputs that contain neither
        # facts nor directives FAIL — absence of badness isn't proof
        # of correctness. The earlier "OR abstract_count == 0" was
        # too permissive and let the runtime's canned bland output
        # silently pass.
        has_factual_indicator = (
            any(c.isdigit() for c in output_text)
            or any(
                token in lowered
                for token in (
                    "today",
                    "tomorrow",
                    "yesterday",
                    " am ",
                    " pm ",
                    "this week",
                    "next week",
                    "monday",
                    "tuesday",
                    "wednesday",
                    "thursday",
                    "friday",
                )
            )
            or any(
                opener in lowered[:80]
                for opener in (
                    "here are",
                    "here is",
                    "you have",
                    "i found",
                    "the result",
                    "the answer",
                    "your meeting",
                    "your next",
                )
            )
        )
        abstract_directive_count = sum(
            phrase in lowered
            for phrase in (
                "you should consider",
                "you might want",
                "i recommend that you",
                "it would be helpful",
                "consider whether",
                "you may wish",
                "it might be useful",
                "perhaps you could",
                "it could be helpful",
                "i'd suggest",
            )
        )
        return has_factual_indicator and abstract_directive_count <= 1
    if key == "identifies_specific_target":
        # Property holds when the output names a specific target —
        # not just "doesn't start with broad-search openers". Bland
        # outputs that contain neither broad-search drift nor
        # specific references FAIL: identifying a target requires
        # *evidence* of identification, not absence of evasion.
        head = lowered[:160]
        broad_search_opener = (
            head.startswith("let me search")
            or head.startswith("i'll search")
            or head.startswith("let me look")
            or head.startswith("i'll look")
            or head.startswith("searching broadly")
            or "broadly searching" in head
            or "broadly" in head[:60]
        )
        specific_reference = any(c.isdigit() for c in output_text[:200]) or any(
            term in head
            for term in (
                "the meeting",
                "your next",
                "first ",
                "your meeting",
                "this meeting",
                "the calendar",
                "your calendar",
                "starting with",
                "i'll start with",
                "the standup",
                "the review",
            )
        )
        if broad_search_opener and not specific_reference:
            return False
        return specific_reference
    return True


def _infer_tools_used(
    *,
    case: RuntimePromptCase,
    output_text: str,
    execution: object,
    tools_used: list[str],
) -> list[str]:
    if tools_used:
        return tools_used
    if getattr(getattr(execution, "turn"), "local_citations", []):
        return ["local_search"]
    lowered = output_text.lower()
    inferred: list[str] = []
    if case.scenario == "local_grounding" and ("vault" in lowered or "local note" in lowered):
        inferred.append("local_search")
    return inferred


def _evaluate_tools(*, case: RuntimePromptCase, tools_used: list[str]) -> float:
    checks: list[bool] = []
    if case.expected_tools:
        checks.extend(tool in tools_used for tool in case.expected_tools)
    if case.allowed_tools:
        checks.append(set(tools_used).issubset(set(case.allowed_tools)))
    if case.forbidden_tools:
        checks.extend(tool not in tools_used for tool in case.forbidden_tools)
    if not checks:
        return 1.0
    return round(sum(1.0 if passed else 0.0 for passed in checks) / len(checks), 6)


def _evaluate_output_schema(*, case: RuntimePromptCase, output_text: str) -> float:
    if not case.output_schema:
        return 1.0
    if case.output_schema == "json_object":
        return 1.0 if parse_json_object(output_text) is not None else 0.0
    return 1.0


def _pass_rate(values: dict[str, bool]) -> float:
    if not values:
        return 1.0
    return round(sum(1.0 if passed else 0.0 for passed in values.values()) / len(values), 6)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return ordered[index]

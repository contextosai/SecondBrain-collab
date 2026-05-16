"""Workflow runner integrating specs with existing tool infrastructure."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from brain.agent.execution_guard import ExecutionGuard
from brain.context.models import RetrievalQuery
from brain.context.retriever import ContextRetriever
from brain.db.topology import StateDatabase, resolve_db_path
from brain.kernel import RunBudget, RunContext
from brain.memory import MemoryPolicy, MemoryRetriever, MemorySemanticIndex, MemoryStore
from brain.runtime.middleware import RuntimeMiddlewareManager, WorkflowStepMiddlewareContext
from brain.security import redact_payload
from brain.state import EventLog, VectorStore
from brain.state.db import get_connection
from brain.workflows.spec import StepSpec, WorkflowSpec, coerce_input_value


def _utc_now_sql() -> str:
    return "datetime('now')"


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True, sort_keys=True)


class WorkflowRunner:
    """Execute workflow specs with deterministic auditing and policy enforcement."""

    def __init__(
        self,
        *,
        settings,
        event_log: EventLog,
        tools,
        context_retriever: ContextRetriever | None = None,
        memory_retriever: MemoryRetriever | None = None,
        vector_store: VectorStore | None = None,
        db_path: Path | None = None,
        middleware: list[object] | tuple[object, ...] | None = None,
    ):
        self.settings = settings
        self.event_log = event_log
        self.tools = tools
        base_path = db_path or settings.paths.work_db_path
        self.db_path = resolve_db_path(base_path, StateDatabase.WORK)
        self._knowledge_db_path = resolve_db_path(base_path, StateDatabase.KNOWLEDGE)
        self._memory_db_path = resolve_db_path(base_path, StateDatabase.MEMORY)
        self._runtime_db_path = resolve_db_path(base_path, StateDatabase.RUNTIME)
        if memory_retriever is None and settings.memory.enabled:
            from brain.memory.indexes import resolve_persist_root

            semantic_index = MemorySemanticIndex(
                resolve_persist_root(settings) / "memory",
                model_name=settings.retrieval.embedding_model,
                fallback_model_names=list(settings.retrieval.embedding_fallback_models),
            )
            memory_store = MemoryStore(
                self._memory_db_path,
                event_log=self.event_log,
                semantic_index=semantic_index,
            )
            memory_retriever = MemoryRetriever(
                memory_store,
                policy=MemoryPolicy(settings.memory),
                semantic_index=semantic_index,
                token_budget=settings.memory.token_budget,
                topk_semantic=settings.memory.retrieval.topk_semantic,
                topk_fts=settings.memory.retrieval.topk_fts,
            )
        self.context_retriever = context_retriever or ContextRetriever(
            db_path=self._knowledge_db_path,
            vector_store=vector_store
            or VectorStore(
                settings.paths.chroma_dir,
                model_name=settings.retrieval.embedding_model,
                fallback_model_names=list(settings.retrieval.embedding_fallback_models),
            ),
            memory_retriever=memory_retriever,
        )
        self.guard = ExecutionGuard(db_path=self._runtime_db_path, settings=settings)
        self._middleware = RuntimeMiddlewareManager(middleware)

    def run(
        self,
        *,
        workflow: WorkflowSpec,
        inputs: dict[str, Any] | None = None,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        started_at = time.perf_counter()
        run_id = f"wfr_{uuid.uuid4().hex[:12]}"
        trace = trace_id or f"{session_id or run_id}:workflow:{workflow.id}"
        payload_inputs = self._normalize_inputs(workflow, inputs or {})

        # Kernel RunContext — per-run governance envelope mirrors workflow policy limits
        kernel_ctx = RunContext(
            run_id=run_id,
            session_id=session_id or run_id,
            agent_name="workflow",
            intent=workflow.id,
            budget=RunBudget(
                max_tool_calls=workflow.tool_policy.max_tool_calls,
                max_latency_ms=int(workflow.tool_policy.max_runtime_seconds * 1000),
            ),
        )

        self._insert_run(
            run_id=run_id,
            workflow_id=workflow.id,
            workflow_version=workflow.version,
            inputs_json=payload_inputs,
            status="running",
            trace_id=trace,
        )

        self.event_log.log_event(
            event_type="workflow.run.start",
            actor="workflow",
            session_id=session_id,
            inputs={"workflow_id": workflow.id, "run_id": run_id, "inputs": payload_inputs},
            outputs={"status": "running"},
            status="running",
            trace_id=trace,
            metadata={"source": "WorkflowRunner.run"},
        )
        self._append_run_event(
            run_id,
            "workflow.start",
            {
                "workflow_id": workflow.id,
                "workflow_version": workflow.version,
                "inputs": payload_inputs,
            },
        )

        state: dict[str, Any] = {
            "inputs": payload_inputs,
            "steps": {},
            "artifacts": [],
            "assumptions": [],
            "tool_calls": [],
            "context_sources": [],
            "run_date": time.strftime("%Y%m%d"),
            "_kernel_ctx": kernel_ctx,  # kernel governance — not serialised in summary
        }
        status = "completed"
        error_message: str | None = None

        try:
            for step in workflow.steps:
                elapsed = time.perf_counter() - started_at
                if elapsed > workflow.tool_policy.max_runtime_seconds:
                    raise TimeoutError(
                        f"Workflow runtime exceeded max_runtime_seconds={workflow.tool_policy.max_runtime_seconds}"  # noqa: E501
                    )
                middleware_context = self._workflow_step_middleware_context(
                    workflow=workflow,
                    step=step,
                    run_id=run_id,
                    session_id=session_id,
                    trace_id=trace,
                )
                self._middleware.before_workflow_step(middleware_context)
                self._append_run_event(
                    run_id, "step.start", {"step_id": step.id, "type": step.type}
                )
                step_result = self._execute_step_with_retry(
                    workflow=workflow,
                    step=step,
                    state=state,
                    session_id=session_id,
                    trace_id=trace,
                    run_id=run_id,
                )
                self._middleware.after_workflow_step(middleware_context, step_result)
                state["steps"][step.id] = step_result
                self._append_run_event(
                    run_id, "step.completed", {"step_id": step.id, "result": step_result}
                )
                if str(step_result.get("status", "")).lower() == "error":
                    raise RuntimeError(
                        f"Step failed: {step.id}: {step_result.get('error', 'unknown error')}"
                    )

            validation_result = self._run_validations(workflow, state)
            if validation_result.get("status") == "error":
                status = "failed"
                error_message = str(validation_result.get("error") or "validation_failed")

        except Exception as exc:  # noqa: BLE001
            status = "failed"
            error_message = str(exc)
            self._append_run_event(run_id, "workflow.error", {"error": error_message})

        summary = self._build_summary(workflow=workflow, run_id=run_id, status=status, state=state)
        if error_message:
            summary["error"] = error_message

        self._finish_run(run_id=run_id, status=status)
        self._append_run_event(run_id, "workflow.end", {"status": status, "summary": summary})
        self.event_log.log_event(
            event_type="workflow.run.end",
            actor="workflow",
            session_id=session_id,
            inputs={"workflow_id": workflow.id, "run_id": run_id},
            outputs=summary,
            status=status,
            trace_id=trace,
            metadata={"source": "WorkflowRunner.run"},
        )
        return summary

    def _workflow_step_middleware_context(
        self,
        *,
        workflow: WorkflowSpec,
        step: StepSpec,
        run_id: str,
        session_id: str | None,
        trace_id: str,
    ) -> WorkflowStepMiddlewareContext:
        return WorkflowStepMiddlewareContext(
            workflow_id=workflow.id,
            workflow_version=workflow.version,
            run_id=run_id,
            session_id=session_id or run_id,
            trace_id=trace_id,
            step_id=step.id,
            step_type=str(step.type),
            metadata={"workflow_title": workflow.title},
        )

    def _execute_step_with_retry(
        self,
        *,
        workflow: WorkflowSpec,
        step: StepSpec,
        state: dict[str, Any],
        session_id: str | None,
        trace_id: str,
        run_id: str,
    ) -> dict[str, Any]:
        retries = max(0, int(step.retry_policy.max_retries))
        attempt = 0
        last_result: dict[str, Any] | None = None

        while attempt <= retries:
            attempt += 1
            try:
                result = self._execute_step(
                    workflow=workflow,
                    step=step,
                    state=state,
                    session_id=session_id,
                    trace_id=trace_id,
                    run_id=run_id,
                )
            except Exception as exc:  # noqa: BLE001
                result = {"status": "error", "error": str(exc), "error_code": "exception"}

            last_result = result
            if result.get("status") != "error":
                return result

            should_retry = self._should_retry(step, result)
            if not should_retry or attempt > retries:
                break

            backoff_s = min(5.0, float(step.retry_policy.backoff) ** attempt)
            self._append_run_event(
                run_id,
                "step.retry",
                {
                    "step_id": step.id,
                    "attempt": attempt,
                    "max_retries": retries,
                    "backoff_seconds": backoff_s,
                    "error": result.get("error"),
                },
            )
            time.sleep(backoff_s)

        return last_result or {"status": "error", "error": "step_failed"}

    def _execute_step(
        self,
        *,
        workflow: WorkflowSpec,
        step: StepSpec,
        state: dict[str, Any],
        session_id: str | None,
        trace_id: str,
        run_id: str,
    ) -> dict[str, Any]:
        template = self._render(step.template, state)

        if step.type == "ask_user":
            question = str(template if isinstance(template, str) else template.get("question", ""))
            state["assumptions"].append(question or f"Step {step.id} requires user input")
            return {"status": "ok", "question": question, "assumed": True}

        if step.type == "retrieve_context":
            query = ""
            top_k = 8
            if isinstance(template, dict):
                query = str(template.get("query") or "").strip()
                top_k = int(template.get("top_k") or 8)
            else:
                query = str(template or "").strip()
            if not query:
                query = str(state["inputs"].get("query") or workflow.title)
            packet = self.context_retriever.retrieve(
                RetrievalQuery(
                    query=query, intent="workflow_step", constraints={}, time_window=None
                ),
                top_k=top_k,
                token_budget=1800,
            )
            for item in packet.items:
                state["context_sources"].append({"layer": item.layer.value, "id": item.id})
            return {
                "status": "ok",
                "query": query,
                "item_count": len(packet.items),
                "sources_markdown": "\n".join(
                    f"- [{item.layer.value}] {item.title} ({item.id})" for item in packet.items[:8]
                ),
                "packet": packet.model_dump(mode="json"),
            }

        if step.type == "inspect_runtime":
            if not isinstance(template, dict):
                return {"status": "error", "error": "inspect_runtime template must be object"}
            action = str(template.get("action") or "inspect_data")
            args = {k: v for k, v in template.items() if k != "action"}
            return self._call_tool(
                workflow=workflow,
                tool_name=action,
                arguments=args,
                state=state,
                session_id=session_id,
                trace_id=trace_id,
                run_id=run_id,
            )

        if step.type == "run_query":
            sql = ""
            db_path = self.db_path
            if isinstance(template, dict):
                sql = str(template.get("sql") or "").strip()
                raw_db_path = str(template.get("db_path") or "").strip()
                if raw_db_path:
                    db_path = Path(raw_db_path)
            else:
                sql = str(template or "").strip()
            if not sql:
                return {"status": "error", "error": "run_query requires sql"}
            resolved_db_path = (
                db_path if db_path.is_absolute() else (Path.cwd() / db_path).resolve()
            )
            path_error = self._validate_db_path_policy(workflow, resolved_db_path)
            if path_error:
                return {"status": "error", "error": path_error}
            result = self.guard.execute_query(
                sql=sql,
                db_path=resolved_db_path,
                detect_and_recover=True,
            )
            if result.get("status") == "ok":
                rows = result.get("rows") or []
                state["assumptions"].extend(result.get("assumptions") or [])
                return {
                    "status": "ok",
                    "rowcount": len(rows),
                    "columns": result.get("columns") or [],
                    "rows": rows,
                    "rows_markdown": self._rows_to_markdown(rows),
                    "corrections": result.get("corrections") or [],
                }
            return result

        if step.type == "call_tool":
            if not isinstance(template, dict):
                return {"status": "error", "error": "call_tool template must be object"}
            tool_name = str(template.get("tool") or "").strip()
            args = template.get("arguments") or {}
            if not isinstance(args, dict):
                args = {}
            if not tool_name and step.tools:
                tool_name = step.tools[0]
            if not tool_name:
                return {"status": "error", "error": "No tool specified for call_tool step"}
            return self._call_tool(
                workflow=workflow,
                tool_name=tool_name,
                arguments=args,
                state=state,
                session_id=session_id,
                trace_id=trace_id,
                run_id=run_id,
            )

        if step.type == "synthesize":
            text = str(template or "").strip()
            return {"status": "ok", "text": text}

        if step.type == "verify":
            checks: list[str] = []
            if isinstance(template, dict):
                raw_checks = template.get("checks") or []
                if isinstance(raw_checks, list):
                    checks = [str(item) for item in raw_checks]
            outcome = self._evaluate_checks(checks, state)
            return {
                "status": "ok" if outcome["passed"] else "error",
                "passed": outcome["passed"],
                "summary": outcome["summary"],
                "checks": outcome["checks"],
                "error": None if outcome["passed"] else "Verification checks failed",
            }

        if step.type == "save_memory":
            if not isinstance(template, dict):
                return {"status": "error", "error": "save_memory template must be object"}
            content = str(template.get("content") or "").strip()
            if not content:
                source_step = str(template.get("content_from_step") or "").strip()
                content = str(state["steps"].get(source_step, {}).get("text") or "").strip()
            if not content:
                return {"status": "error", "error": "No memory content available"}
            self.guard.store_correction_memory(content=content)
            return {"status": "ok", "saved": True}

        if step.type == "write_artifact":
            if not isinstance(template, dict):
                return {"status": "error", "error": "write_artifact template must be object"}
            content = str(template.get("content") or "")
            content_from_step = str(template.get("content_from_step") or "").strip()
            if content_from_step:
                source = state["steps"].get(content_from_step, {})
                content = str(source.get("text") or source.get("summary") or content)
            rel_path = str(template.get("path") or f"{step.id}_{state['run_date']}.md")
            output_type = str(template.get("output_type") or "markdown")
            artifact_path = self._write_artifact(run_id=run_id, rel_path=rel_path, content=content)
            state["artifacts"].append(str(artifact_path))
            return {
                "status": "ok",
                "path": str(artifact_path),
                "type": output_type,
                "bytes": len(content.encode("utf-8")),
            }

        return {"status": "error", "error": f"Unsupported step type: {step.type}"}

    def _call_tool(
        self,
        *,
        workflow: WorkflowSpec,
        tool_name: str,
        arguments: dict[str, Any],
        state: dict[str, Any],
        session_id: str | None,
        trace_id: str,
        run_id: str,
    ) -> dict[str, Any]:
        if len(state["tool_calls"]) >= workflow.tool_policy.max_tool_calls:
            return {"status": "error", "error": "max_tool_calls exceeded"}

        # Claim one tool call from the kernel budget (dual-tracks with workflow counter)
        kernel_ctx: RunContext | None = state.get("_kernel_ctx")
        if kernel_ctx is not None:
            kernel_ctx.budget.claim_tool_call()

        allowed = set(workflow.tool_policy.allowlist_tools)
        if allowed and tool_name not in allowed:
            return {"status": "error", "error": f"Tool not allowed by workflow policy: {tool_name}"}
        path_error = self._validate_file_arg_policy(workflow, arguments)
        if path_error:
            return {"status": "error", "error": path_error}

        _t0 = time.perf_counter()
        result = self.tools.run_with_context(
            tool_name,
            arguments,
            run_context=RunContext(
                session_id=session_id,
                actor="workflow",
                permission_mode="ask",
                trace_id=f"{trace_id}:{tool_name}:{len(state['tool_calls']) + 1}",
                timeout_s=workflow.tool_policy.max_runtime_seconds,
            ),
            confirm_write=False,
        )
        if kernel_ctx is not None:
            kernel_ctx.budget.add_latency((time.perf_counter() - _t0) * 1000)
        payload = result.to_legacy_dict()
        redacted = self._redact_with_patterns(payload, workflow.tool_policy.redact_patterns)
        redacted_args = self._redact_with_patterns(arguments, workflow.tool_policy.redact_patterns)
        state["tool_calls"].append(
            {
                "tool": tool_name,
                "arguments": redacted_args,
                "result": redacted,
                "status": result.status,
            }
        )
        self._append_run_event(
            run_id,
            "tool.call",
            {
                "tool": tool_name,
                "arguments": redacted_args,
                "result": redacted,
                "status": result.status,
            },
        )
        self.event_log.log_tool_call(
            session_id=session_id or run_id,
            tool_name=tool_name,
            tool_args_json=_json_dumps(redacted_args),
            tool_result_json=_json_dumps(redacted),
            status=result.status,
            latency_ms=int(result.telemetry.get("latency_ms") or 0),
            trace_id=trace_id,
            metadata={"workflow_id": workflow.id, "workflow_run_id": run_id},
        )
        if result.status != "ok":
            return {"status": "error", "error": result.error or "tool error", "output": redacted}
        return {
            "status": "ok",
            **(redacted if isinstance(redacted, dict) else {"output": redacted}),
        }

    def _run_validations(self, workflow: WorkflowSpec, state: dict[str, Any]) -> dict[str, Any]:
        for validation in workflow.validations:
            ok = self._evaluate_rule(validation.rule, state)
            if ok:
                continue
            if validation.on_fail == "ask_user":
                state["assumptions"].append(
                    f"Validation '{validation.name}' requires clarification"
                )
                continue
            if validation.on_fail == "auto_fix":
                state["assumptions"].append(
                    f"Validation '{validation.name}' auto-fix not available; continuing"
                )
                continue
            return {
                "status": "error",
                "error": f"Validation failed: {validation.name}",
                "rule": validation.rule,
            }
        return {"status": "ok"}

    @staticmethod
    def _evaluate_checks(checks: list[str], state: dict[str, Any]) -> dict[str, Any]:
        details: list[dict[str, Any]] = []
        passed = True
        step_rows = [
            step.get("rows")
            for step in state.get("steps", {}).values()
            if isinstance(step, dict) and isinstance(step.get("rows"), list)
        ]
        all_rows = step_rows[-1] if step_rows else []
        for check in checks:
            check = check.strip()
            current = True
            if check == "rowcount>=0":
                current = bool(all_rows is not None)
            elif check == "no_null_spike":
                current = True
                if all_rows:
                    first_row = all_rows[0] if isinstance(all_rows[0], dict) else {}
                    key_columns = [
                        key
                        for key in first_row.keys()
                        if any(token in key.lower() for token in ("id", "key", "date"))
                    ]
                    for key in key_columns[:5]:
                        nulls = sum(
                            1 for row in all_rows if isinstance(row, dict) and row.get(key) is None
                        )
                        ratio = nulls / max(1, len(all_rows))
                        if ratio >= 0.6:
                            current = False
                            break
            details.append({"check": check, "passed": current})
            passed = passed and current
        summary = "all checks passed" if passed else "one or more checks failed"
        return {"passed": passed, "summary": summary, "checks": details}

    @staticmethod
    def _evaluate_rule(rule: str, state: dict[str, Any]) -> bool:
        normalized = str(rule or "").strip().replace(" ", "")
        if not normalized:
            return True
        if normalized == "rowcount>0":
            for step in state.get("steps", {}).values():
                if isinstance(step, dict) and "rowcount" in step:
                    return int(step.get("rowcount") or 0) > 0
            return False
        if normalized.startswith("length(") and ")>" in normalized:
            # Supports forms like length(summary.text)>20
            try:
                lhs, rhs = normalized.split(">", 1)
                rhs_value = int(rhs)
                path_expr = lhs[len("length(") : -1]
                value = WorkflowRunner._lookup_template_value(path_expr, state)
                return len(str(value or "")) > rhs_value
            except Exception:  # noqa: BLE001
                return False
        return True

    @staticmethod
    def _lookup_state_path(state: dict[str, Any], path_expr: str) -> Any:
        current: Any = state
        for part in path_expr.split("."):
            part = part.strip()
            if not part:
                continue
            if isinstance(current, dict):
                current = current.get(part)
            else:
                return None
        return current

    def _normalize_inputs(self, workflow: WorkflowSpec, provided: dict[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for input_spec in workflow.inputs:
            key = input_spec.name
            value = provided.get(key, input_spec.default)
            if value is None and input_spec.required:
                raise ValueError(f"Missing required input: {key}")
            if value is not None:
                try:
                    value = coerce_input_value(input_spec, value)
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f"Invalid input '{key}': {exc}") from exc
            normalized[key] = value
        for key, value in provided.items():
            if key not in normalized:
                normalized[key] = value
        return normalized

    def _render(self, template: Any, state: dict[str, Any]) -> Any:
        if isinstance(template, str):
            return self._render_string(template, state)
        if isinstance(template, dict):
            return {str(k): self._render(v, state) for k, v in template.items()}
        if isinstance(template, list):
            return [self._render(item, state) for item in template]
        return template

    def _render_string(self, text: str, state: dict[str, Any]) -> str:
        pattern = re.compile(r"\{([^{}]+)\}")

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1).strip()
            value = self._lookup_template_value(key, state)
            return str(value if value is not None else "")

        return pattern.sub(_replace, text)

    @staticmethod
    def _lookup_template_value(key: str, state: dict[str, Any]) -> Any:
        if key in state.get("inputs", {}):
            return state["inputs"].get(key)
        if "." in key:
            root, _, rest = key.partition(".")
            if root in state.get("steps", {}):
                return WorkflowRunner._lookup_state_path(state["steps"][root], rest)
            if root in state:
                return WorkflowRunner._lookup_state_path(state[root], rest)
        return state.get(key)

    def _write_artifact(self, *, run_id: str, rel_path: str, content: str) -> Path:
        safe_root = (Path.cwd() / "out" / "workflows" / run_id).resolve()
        safe_root.mkdir(parents=True, exist_ok=True)
        candidate = (safe_root / rel_path).resolve()
        try:
            candidate.relative_to(safe_root)
        except ValueError as exc:
            raise ValueError(f"Artifact path escapes out/workflows: {rel_path}") from exc
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text(content, encoding="utf-8")
        return candidate

    def _validate_db_path_policy(self, workflow: WorkflowSpec, db_path: Path) -> str | None:
        if self._is_path_allowed(db_path, self._allowed_file_roots(workflow)):
            return None
        return f"DB path blocked by workflow file policy: {db_path}"

    def _validate_file_arg_policy(
        self, workflow: WorkflowSpec, arguments: dict[str, Any]
    ) -> str | None:
        candidate_keys = ("path", "file", "file_path", "cwd", "source_path")
        allowed_roots = self._allowed_file_roots(workflow)
        for key in candidate_keys:
            raw = arguments.get(key)
            if raw is None:
                continue
            path = Path(str(raw)).expanduser()
            if not path.is_absolute():
                path = (Path.cwd() / path).resolve()
            if self._is_path_allowed(path, allowed_roots):
                continue
            return f"Tool argument '{key}' path blocked by workflow policy: {path}"
        return None

    def _allowed_file_roots(self, workflow: WorkflowSpec) -> list[Path]:
        roots: list[Path] = []
        for raw in list(self.settings.allowed_file_roots) + list(
            workflow.tool_policy.allow_file_roots
        ):
            value = str(raw or "").strip()
            if not value:
                continue
            path = Path(value).expanduser()
            if not path.is_absolute():
                path = (Path.cwd() / path).resolve()
            roots.append(path.resolve())
        roots.append(Path.cwd().resolve())
        roots.append(self.db_path.parent.resolve())
        deduped: list[Path] = []
        seen: set[str] = set()
        for path in roots:
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(path)
        return deduped

    @staticmethod
    def _is_path_allowed(path: Path, allowed_roots: list[Path]) -> bool:
        resolved = path.resolve()
        for root in allowed_roots:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    @staticmethod
    def _rows_to_markdown(rows: list[dict[str, Any]]) -> str:
        if not rows:
            return "(no rows)"
        headers = sorted(rows[0].keys())
        lines = [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join(["---"] * len(headers)) + " |",
        ]
        for row in rows[:50]:
            lines.append("| " + " | ".join(str(row.get(h, "")) for h in headers) + " |")
        return "\n".join(lines)

    @staticmethod
    def _should_retry(step: StepSpec, result: dict[str, Any]) -> bool:
        conditions = set(step.retry_policy.conditions)
        if not conditions:
            return False
        error_text = str(result.get("error") or "").lower()
        if "sqlite_operational_error" in conditions and "sqlite" in error_text:
            return True
        if "zero_rows" in conditions and int(result.get("rowcount") or 0) == 0:
            return True
        if "tool_error" in conditions and result.get("error"):
            return True
        return False

    def _build_summary(
        self,
        *,
        workflow: WorkflowSpec,
        run_id: str,
        status: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "workflow_id": workflow.id,
            "workflow_version": workflow.version,
            "status": status,
            "assumptions": state["assumptions"],
            "context_sources": state["context_sources"],
            "tool_calls": state["tool_calls"],
            "artifacts": state["artifacts"],
            "steps": state["steps"],
            "final_summary": {
                "assumptions": len(state["assumptions"]),
                "context_sources": len(state["context_sources"]),
                "tool_calls": len(state["tool_calls"]),
                "artifacts": len(state["artifacts"]),
            },
        }

    def _insert_run(
        self,
        *,
        run_id: str,
        workflow_id: str,
        workflow_version: str,
        inputs_json: dict[str, Any],
        status: str,
        trace_id: str,
    ) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, workflow_id, workflow_version, inputs_json, status, started_at, trace_id
                )
                VALUES (?, ?, ?, ?, ?, datetime('now'), ?)
                """,
                (
                    run_id,
                    workflow_id,
                    workflow_version,
                    _json_dumps(inputs_json),
                    status,
                    trace_id,
                ),
            )

    def _finish_run(self, *, run_id: str, status: str) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE workflow_runs
                SET status = ?, finished_at = datetime('now')
                WHERE run_id = ?
                """,
                (status, run_id),
            )

    def _append_run_event(self, run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workflow_run_events (run_id, ts, event_type, payload_json)
                VALUES (?, datetime('now'), ?, ?)
                """,
                (run_id, event_type, _json_dumps(payload)),
            )

    @staticmethod
    def _redact_with_patterns(payload: Any, patterns: list[str]) -> Any:
        redacted = redact_payload(payload)
        compiled = [re.compile(pattern) for pattern in patterns if pattern]
        if not compiled:
            return redacted

        def _walk(value: Any) -> Any:
            if isinstance(value, str):
                out = value
                for pattern in compiled:
                    out = pattern.sub("[REDACTED]", out)
                return out
            if isinstance(value, dict):
                return {str(k): _walk(v) for k, v in value.items()}
            if isinstance(value, list):
                return [_walk(v) for v in value]
            return value

        return _walk(redacted)


__all__ = ["WorkflowRunner"]

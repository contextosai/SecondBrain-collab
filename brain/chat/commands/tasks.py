"""The /tasks slash command with all subcommands."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from rich.table import Table

from brain.db.topology import StateDatabase, resolve_db_path
from brain.policies import PermissionMode

from .base import CommandContext, confirm_mutating_command


class TasksCommand:
    name = "tasks"
    aliases: tuple[str, ...] = ()
    help_text = "/tasks <classify|templates|plan|approve|run|resume|status|policy|explain|gate-approve|gate-list> ..."  # noqa: E501

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "classify": None,
            "templates": None,
            "plan": None,
            "approve": None,
            "run": {
                "--yes": None,
                "--approve-plan": None,
                "--permission-mode": None,
                "--no-compiled-controls": None,
                "--enforce-template-gates": None,
            },
            "resume": {
                "--yes": None,
                "--approve-plan": None,
                "--permission-mode": None,
                "--from-step": None,
                "--force-step": None,
                "--dry-run": None,
                "--no-compiled-controls": None,
                "--enforce-template-gates": None,
            },
            "status": None,
            "policy": None,
            "explain": {"--next-only": None},
            "gate-approve": None,
            "gate-list": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            ctx.console.print(
                "[red]Usage:[/red] /tasks "
                "<classify|templates|plan|approve|run|resume|status|policy|explain|gate-approve|gate-list> ..."  # noqa: E501
            )
            return False

        subcommand = tokens[1].lower()

        handler = {
            "classify": self._classify,
            "templates": self._templates,
            "plan": self._plan,
            "status": self._status,
            "policy": self._policy,
            "explain": self._explain,
            "approve": self._approve,
            "run": self._run_or_resume,
            "resume": self._run_or_resume,
            "gate-approve": self._gate_approve,
            "gate-list": self._gate_list,
        }.get(subcommand)

        if handler is None:
            ctx.console.print(
                "[red]Unknown /tasks subcommand.[/red] "
                "Use /tasks classify|templates|plan|approve|run|resume|status|policy|explain|gate-approve|gate-list"  # noqa: E501
            )
            return False

        handler(tokens, state, ctx)
        return False

    @staticmethod
    def _task_db_paths(ctx: CommandContext) -> tuple[str, str]:
        return (
            str(resolve_db_path(ctx.settings.paths.db_path, StateDatabase.WORK)),
            str(resolve_db_path(ctx.settings.paths.db_path, StateDatabase.RUNTIME)),
        )

    # ------------------------------------------------------------------

    def _classify(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.tasks import IntentRiskClassifier

        if len(tokens) < 3:
            ctx.console.print("[red]Usage:[/red] /tasks classify <goal>")
            return
        goal = " ".join(tokens[2:]).strip()
        assessment = IntentRiskClassifier().classify(goal)
        table = Table(title="Intent/Risk Classification")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="white")
        table.add_row("goal", goal)
        table.add_row("intent", assessment.intent)
        table.add_row("template_id", assessment.template_id)
        table.add_row("risk_level", assessment.risk_level)
        table.add_row("confidence", str(assessment.confidence))
        table.add_row("signals", ", ".join(assessment.signals) if assessment.signals else "-")
        ctx.console.print(table)

    def _templates(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.tasks import list_task_templates

        entries = list_task_templates()
        table = Table(title="Task Templates")
        table.add_column("Template", style="cyan")
        table.add_column("Intent", style="magenta")
        table.add_column("Approval Gates", style="green")
        table.add_column("Proof Obligations", style="yellow")
        table.add_column("Description", style="white")
        for entry in entries:
            gate_parts = []
            for level, gates in entry.required_approval_by_risk.items():
                gate_parts.append(f"{level}:{','.join(gates) if gates else '-'}")
            gates_text = "; ".join(gate_parts) if gate_parts else "-"
            obligations = ", ".join(entry.proof_obligations) if entry.proof_obligations else "-"
            table.add_row(
                entry.template_id, entry.intent, gates_text, obligations, entry.description
            )
        ctx.console.print(table)

    def _plan(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.tasks import TaskPlanner

        args = tokens[2:]
        goal_parts: list[str] = []
        delegate_steps: list[str] = []
        a2a_to_agent: str | None = None
        a2a_via: str | None = None
        a2a_agent_card: str | None = None
        a2a_model = "gemini-2.0-flash"
        a2a_payload_json: str | None = None
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--delegate-step":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --delegate-step[/red]")
                    return
                delegate_steps.append(args[i + 1])
                i += 2
                continue
            if token == "--a2a-to-agent":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --a2a-to-agent[/red]")
                    return
                a2a_to_agent = args[i + 1]
                i += 2
                continue
            if token == "--a2a-via":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --a2a-via[/red]")
                    return
                a2a_via = args[i + 1].strip().lower()
                i += 2
                continue
            if token == "--a2a-agent-card":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --a2a-agent-card[/red]")
                    return
                a2a_agent_card = args[i + 1]
                i += 2
                continue
            if token == "--a2a-model":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --a2a-model[/red]")
                    return
                a2a_model = args[i + 1]
                i += 2
                continue
            if token == "--a2a-payload-json":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --a2a-payload-json[/red]")
                    return
                a2a_payload_json = args[i + 1]
                i += 2
                continue
            goal_parts.append(token)
            i += 1

        goal = " ".join(goal_parts).strip()
        if not goal:
            ctx.console.print(
                "[red]Usage:[/red] /tasks plan <goal> [--delegate-step <id>] [--a2a-to-agent <agent>] ..."  # noqa: E501
            )
            return

        if a2a_via is not None and a2a_via not in {"local", "adk"}:
            ctx.console.print("[red]Invalid --a2a-via:[/red] use local or adk.")
            return
        if a2a_via == "adk" and not a2a_agent_card:
            ctx.console.print("[red]--a2a-agent-card is required when --a2a-via=adk.[/red]")
            return

        a2a_payload: dict[str, Any] = {}
        if a2a_payload_json is not None:
            try:
                parsed_payload = json.loads(a2a_payload_json)
                if not isinstance(parsed_payload, dict):
                    raise ValueError("a2a_payload_json must be a JSON object")
                a2a_payload = parsed_payload
            except (json.JSONDecodeError, ValueError) as exc:
                ctx.console.print(f"[red]Invalid --a2a-payload-json:[/red] {exc}")
                return

        work_db_path, _ = self._task_db_paths(ctx)
        planner = TaskPlanner(work_db_path)
        graph = planner.plan(goal)
        changed = False

        if delegate_steps:
            step_map = {step.step_id: step for step in graph.steps}
            missing = [step_id for step_id in delegate_steps if step_id not in step_map]
            if missing:
                ctx.console.print(
                    f"[red]Unknown --delegate-step values:[/red] {', '.join(sorted(set(missing)))}"
                )
                return
            for step_id in delegate_steps:
                step_map[step_id].tool_requirements = ["a2a_delegate"]
            changed = True

        if any(
            value is not None for value in (a2a_to_agent, a2a_via, a2a_agent_card, a2a_payload_json)
        ):
            cfg = dict(graph.metadata.get("a2a_delegate", {}))
            if a2a_to_agent:
                cfg["to_agent"] = a2a_to_agent
            if a2a_via:
                cfg["via"] = a2a_via
            if a2a_agent_card:
                cfg["agent_card"] = a2a_agent_card
            if a2a_model and (a2a_via == "adk" or a2a_agent_card):
                cfg["model"] = a2a_model
            if a2a_payload:
                existing_payload = cfg.get("payload")
                if isinstance(existing_payload, dict):
                    merged_payload = dict(existing_payload)
                    merged_payload.update(a2a_payload)
                    cfg["payload"] = merged_payload
                else:
                    cfg["payload"] = a2a_payload
            graph.metadata["a2a_delegate"] = cfg
            changed = True

        if changed:
            planner.replace_graph(graph, sync_plan_artifact=True)
            graph = planner.load(graph.task_graph_id) or graph

        artifact = planner.get_plan_artifact(graph.task_graph_id) or {}

        ctx.console.print(
            f"[green]Task graph:[/green] {graph.task_graph_id} (risk={graph.risk_level})"
        )
        ctx.console.print(
            f"[dim]Plan artifact:[/dim] id={graph.task_graph_id} status={artifact.get('status', 'planned')}"  # noqa: E501
        )
        for step in graph.steps:
            deps = f" deps={','.join(step.dependencies)}" if step.dependencies else ""
            write = " [write]" if step.write_action else ""
            ctx.console.print(f"- {step.step_id}: {step.title}{deps}{write}")

    def _status(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.tasks import TaskPlanner

        if len(tokens) != 3:
            ctx.console.print("[red]Usage:[/red] /tasks status <task_graph_id>")
            return
        task_graph_id = tokens[2]
        work_db_path, _ = self._task_db_paths(ctx)
        planner = TaskPlanner(work_db_path)
        graph = planner.load(task_graph_id)
        if graph is None:
            ctx.console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
            return
        artifact = planner.get_plan_artifact(task_graph_id)
        ctx.console.print(
            f"[bold]Task graph:[/bold] {graph.task_graph_id}\n"
            f"[bold]Goal:[/bold] {graph.goal}\n"
            f"[bold]Risk:[/bold] {graph.risk_level}\n"
            f"[bold]Status:[/bold] {graph.status}"
        )
        if graph.metadata:
            intent = graph.metadata.get("intent")
            template_id = graph.metadata.get("template_id")
            confidence = graph.metadata.get("intent_confidence")
            if intent or template_id:
                ctx.console.print(
                    f"[bold]Intent:[/bold] {intent or '-'}  "
                    f"[bold]Template:[/bold] {template_id or '-'}  "
                    f"[bold]Confidence:[/bold] {confidence if confidence is not None else '-'}"
                )
        if artifact:
            ctx.console.print(
                f"[bold]Plan artifact:[/bold] {artifact.get('status')} "
                f"(approved_at={artifact.get('approved_at')}, executed_at={artifact.get('executed_at')})"  # noqa: E501
            )
        table = Table(title="Task Steps")
        table.add_column("Step", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Write", style="magenta")
        table.add_column("Title", style="white")
        for step in graph.steps:
            table.add_row(
                step.step_id, step.status, "yes" if step.write_action else "no", step.title
            )
        ctx.console.print(table)

    def _policy(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.context_packs import load_active_policy_bundles
        from brain.tasks import TaskPlanner

        if len(tokens) != 3:
            ctx.console.print("[red]Usage:[/red] /tasks policy <task_graph_id>")
            return
        task_graph_id = tokens[2]
        work_db_path, runtime_db_path = self._task_db_paths(ctx)
        planner = TaskPlanner(work_db_path)
        graph = planner.load(task_graph_id)
        if graph is None:
            ctx.console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
            return

        scope_risk, scope_intents = _policy_scope_for_graph(graph)
        all_bundles = load_active_policy_bundles(runtime_db_path)
        scoped_bundles = load_active_policy_bundles(
            runtime_db_path,
            risk_level=scope_risk or None,
            intents=scope_intents or None,
        )
        scoped_ids = {bundle.bundle_id for bundle in scoped_bundles}
        active_gates = sorted(
            {
                str(rule.then.requires_approval_gate)
                for bundle in scoped_bundles
                for rule in bundle.rules
                if rule.then.requires_approval_gate
            }
        )
        template_constraints = (
            graph.metadata.get("template_constraints", {})
            if isinstance(graph.metadata, dict)
            else {}
        )
        required_gates = [
            str(item)
            for item in (
                template_constraints.get("required_approval_gates", [])
                if isinstance(template_constraints, dict)
                else []
            )
            if str(item).strip()
        ]
        missing_required_gates = sorted(gate for gate in required_gates if gate not in active_gates)

        ctx.console.print(
            f"[bold]Task graph:[/bold] {graph.task_graph_id}\n"
            f"[bold]Risk:[/bold] {scope_risk or '-'}\n"
            f"[bold]Intents:[/bold] {', '.join(scope_intents) if scope_intents else '-'}\n"
            f"[bold]Template gates:[/bold] {', '.join(required_gates) if required_gates else '-'}\n"
            f"[bold]Active gates:[/bold] {', '.join(active_gates) if active_gates else '-'}"
        )
        if missing_required_gates:
            ctx.console.print(
                f"[yellow]Missing required gates:[/yellow] {', '.join(missing_required_gates)}"
            )
        table = Table(title=f"Policy Bundles: {graph.task_graph_id}")
        table.add_column("Bundle", style="cyan")
        table.add_column("Priority", style="magenta")
        table.add_column("Selected", style="green")
        table.add_column("Rules", style="white")
        table.add_column("Invariants", style="yellow")
        table.add_column("Obligations", style="white")
        for bundle in all_bundles:
            table.add_row(
                bundle.bundle_id,
                str(bundle.priority),
                "yes" if bundle.bundle_id in scoped_ids else "no",
                str(len(bundle.rules)),
                str(len(bundle.invariants)),
                str(len(bundle.proof_obligations)),
            )
        ctx.console.print(table)

    def _explain(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.context_packs import load_active_policy_bundles
        from brain.orchestrator import ApprovalStore, OrchestratorRuntime
        from brain.policies import (
            GuardrailPolicy,
            PolicyBundleEvaluator,
            PolicyEngine,
        )
        from brain.tasks import TaskPlanner

        if len(tokens) < 3:
            ctx.console.print(
                "[red]Usage:[/red] /tasks explain <task_graph_id> [--next-only] [--yes]"
            )
            return
        task_graph_id = tokens[2]
        next_only = "--next-only" in tokens[3:]
        yes = "--yes" in tokens[3:]
        permission_override: str | None = None
        extra = tokens[3:]
        if "--permission-mode" in extra:
            idx = extra.index("--permission-mode")
            if idx + 1 >= len(extra):
                ctx.console.print("[red]Missing value for --permission-mode[/red]")
                return
            permission_override = extra[idx + 1]

        work_db_path, runtime_db_path = self._task_db_paths(ctx)
        planner = TaskPlanner(work_db_path)
        graph = planner.load(task_graph_id)
        if graph is None:
            ctx.console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
            return

        guardrail_policy = GuardrailPolicy()
        mode, merged_rules = _resolve_permission_mode_and_rules(
            permission_override, guardrail_policy, ctx
        )
        scope_risk, scope_intents = _policy_scope_for_graph(graph)
        bundles = load_active_policy_bundles(
            runtime_db_path,
            risk_level=scope_risk or None,
            intents=scope_intents or None,
        )
        bundle_evaluator = PolicyBundleEvaluator(bundles=bundles) if bundles else None
        policy_engine = PolicyEngine(
            allowlist=guardrail_policy.allowed_capabilities,
            deny_terms=guardrail_policy.blocked_terms,
            mode=mode,
            rules=merged_rules,
            read_only_default=guardrail_policy.read_only_default,
            bundle_evaluator=bundle_evaluator,
        )
        approval_store = ApprovalStore(runtime_db_path)

        completed = {step.step_id for step in graph.steps if step.status == "completed"}
        rows: list[dict[str, Any]] = []
        for step in graph.steps:
            reasons: list[str] = []
            cap_checks: list[dict[str, Any]] = []
            missing_deps = [dep for dep in step.dependencies if dep not in completed]
            if missing_deps:
                reasons.append(f"dependency_pending:{','.join(missing_deps)}")

            for capability in step.tool_requirements:
                cap_reasons: list[str] = []
                decision = policy_engine.evaluate(
                    capability,
                    "{}",
                    is_read_only=capability in guardrail_policy.read_only_capabilities,
                    confirm_write=yes,
                    intent=graph.goal,
                    task=capability,
                    runtime_context={
                        "action": capability,
                        "session_id": task_graph_id,
                        "actor": "agent",
                    },
                )
                if not decision.allowed:
                    cap_reasons.append(f"policy:{decision.reason}")
                pending_gates = [
                    gate
                    for gate in decision.approval_gates
                    if not approval_store.is_approved(task_graph_id, gate)
                ]
                if pending_gates:
                    cap_reasons.append(f"approval_gate_pending:{','.join(sorted(pending_gates))}")
                if cap_reasons:
                    reasons.extend(cap_reasons)

                cap_checks.append(
                    {
                        "capability": capability,
                        "allowed": decision.allowed,
                        "approval_gates": list(decision.approval_gates),
                        "active_policy_rules": list(decision.active_policy_rules),
                        "reasons": cap_reasons or ["ok"],
                    }
                )

            evaluation = (
                "completed"
                if step.status == "completed"
                else ("blocked" if reasons else "runnable")
            )
            if evaluation == "completed":
                reasons = ["already_completed"]
            elif not reasons:
                reasons = ["all_checks_passed"]

            row_payload: dict[str, Any] = {
                "step_id": step.step_id,
                "title": step.title,
                "current_status": step.status,
                "evaluation": evaluation,
                "missing_dependencies": missing_deps,
                "tool_requirements": list(step.tool_requirements),
                "capability_checks": cap_checks,
                "reasons": reasons,
            }
            if "a2a_delegate" in step.tool_requirements:
                row_payload["a2a_delegate"] = OrchestratorRuntime._resolve_a2a_delegate_config(
                    graph,
                    step.step_id,
                )
            rows.append(row_payload)

        if next_only:
            rows = [
                row
                for row in rows
                if row.get("current_status") != "completed" and not row.get("missing_dependencies")
            ]

        title = f"Task Explain: {graph.task_graph_id}"
        if next_only:
            title = f"Task Explain (Next Only): {graph.task_graph_id}"
        table = Table(title=title)
        table.add_column("Step", style="cyan")
        table.add_column("Current", style="magenta")
        table.add_column("Evaluation", style="green")
        table.add_column("Reasons", style="white")
        for row in rows:
            table.add_row(
                str(row["step_id"]),
                str(row["current_status"]),
                str(row["evaluation"]),
                "; ".join(str(r) for r in row["reasons"]),
            )
        ctx.console.print(table)

    def _approve(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.tasks import TaskPlanner

        if len(tokens) < 3:
            ctx.console.print("[red]Usage:[/red] /tasks approve <task_graph_id> [--yes]")
            return
        task_graph_id = tokens[2]
        extra = tokens[3:]
        if any(token != "--yes" for token in extra):
            ctx.console.print("[red]Usage:[/red] /tasks approve <task_graph_id> [--yes]")
            return
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/tasks approve",
            force_yes="--yes" in extra,
        ):
            return
        work_db_path, _ = self._task_db_paths(ctx)
        planner = TaskPlanner(work_db_path)
        artifact = planner.get_plan_artifact(task_graph_id)
        if artifact is None:
            ctx.console.print(f"[red]Plan artifact not found:[/red] {task_graph_id}")
            return
        changed = planner.approve_plan(task_graph_id)
        if changed:
            ctx.event_log.log_event(
                event_type="tasks.plan.approve",
                actor="user",
                session_id=task_graph_id,
                inputs={"task_graph_id": task_graph_id},
                outputs={"status": "approved"},
                status="completed",
            )
            ctx.console.print(f"[green]Plan approved:[/green] {task_graph_id}")
            return
        ctx.console.print(f"[yellow]Plan already approved/executed:[/yellow] {task_graph_id}")

    def _run_or_resume(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        subcommand = tokens[1].lower()
        if len(tokens) < 3:
            ctx.console.print(f"[red]Usage:[/red] /tasks {subcommand} <task_graph_id> [flags]")
            return
        task_graph_id = tokens[2]
        args = tokens[3:]
        yes = "--yes" in args
        approve_plan = "--approve-plan" in args
        dry_run = "--dry-run" in args if subcommand == "resume" else False
        compiled_controls = "--no-compiled-controls" not in args
        enforce_template_gates = "--enforce-template-gates" in args
        permission_override: str | None = None
        from_step: str | None = None
        force_step: str | None = None

        i = 0
        while i < len(args):
            token = args[i]
            if token in {
                "--yes",
                "--approve-plan",
                "--dry-run",
                "--no-compiled-controls",
                "--enforce-template-gates",
            }:
                i += 1
                continue
            if token == "--permission-mode":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --permission-mode[/red]")
                    return
                permission_override = args[i + 1]
                i += 2
                continue
            if token == "--from-step":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --from-step[/red]")
                    return
                from_step = args[i + 1]
                i += 2
                continue
            if token == "--force-step":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --force-step[/red]")
                    return
                force_step = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /tasks {subcommand}:[/red] {token}")
            return

        if subcommand == "run" and (from_step or force_step or dry_run):
            ctx.console.print(
                "[red]/tasks run does not accept --from-step/--force-step/--dry-run. "
                "Use /tasks resume for resume controls.[/red]"
            )
            return

        if not confirm_mutating_command(
            state,
            ctx,
            command_name=f"/tasks {subcommand}",
            force_yes=yes,
        ):
            return

        try:
            from brain.cli.tasks import _execute_task_graph

            _execute_task_graph(
                task_graph_id=task_graph_id,
                trace_event_type="tasks.resume" if subcommand == "resume" else "tasks.run",
                yes=yes,
                approve_plan=approve_plan,
                compiled_controls=compiled_controls,
                permission_mode=permission_override or state.permission_mode.value,
                resume_from_existing=(subcommand == "resume"),
                resume_from_step=from_step if subcommand == "resume" else None,
                force_step=force_step if subcommand == "resume" else None,
                enforce_template_gates=enforce_template_gates,
                dry_run=dry_run,
            )
        except Exception as exc:
            ctx.console.print(f"[red]Task {subcommand} failed:[/red] {exc}")

    def _gate_approve(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.orchestrator import ApprovalStore

        if len(tokens) < 4:
            ctx.console.print(
                "[red]Usage:[/red] /tasks gate-approve <task_graph_id> <gate_id> "
                "[--decision approved|denied|requested] [--approver <id>] "
                "[--rationale <text>] [--expires-minutes <n>] [--yes]"
            )
            return
        task_graph_id = tokens[2]
        gate_id = tokens[3]
        args = tokens[4:]
        decision = "approved"
        approver: str | None = None
        rationale: str | None = None
        expires_minutes: int | None = None
        force_yes = "--yes" in args

        i = 0
        while i < len(args):
            token = args[i]
            if token == "--yes":
                i += 1
                continue
            if token == "--decision":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --decision[/red]")
                    return
                decision = args[i + 1]
                i += 2
                continue
            if token == "--approver":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --approver[/red]")
                    return
                approver = args[i + 1]
                i += 2
                continue
            if token == "--rationale":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --rationale[/red]")
                    return
                rationale = args[i + 1]
                i += 2
                continue
            if token == "--expires-minutes":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --expires-minutes[/red]")
                    return
                try:
                    expires_minutes = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--expires-minutes must be an integer[/red]")
                    return
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /tasks gate-approve:[/red] {token}")
            return

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/tasks gate-approve",
            force_yes=force_yes,
        ):
            return

        expires_at: str | None = None
        if expires_minutes is not None:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(minutes=expires_minutes)
            ).isoformat()
        _, runtime_db_path = self._task_db_paths(ctx)
        approval_id = ApprovalStore(runtime_db_path).record_decision(
            subject_id=task_graph_id,
            gate_id=gate_id,
            decision=decision,
            approver=approver,
            rationale=rationale,
            expires_at=expires_at,
            metadata={"source": "chat.tasks.gate-approve"},
        )
        ctx.event_log.log_event(
            event_type="tasks.gate.decision",
            actor=approver or "user",
            session_id=task_graph_id,
            inputs={"task_graph_id": task_graph_id, "gate_id": gate_id, "decision": decision},
            outputs={"approval_id": approval_id, "expires_at": expires_at},
            status="completed",
        )
        ctx.console.print(f"[green]Gate decision recorded:[/green] {approval_id}")

    def _gate_list(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.orchestrator import ApprovalStore

        if len(tokens) != 3:
            ctx.console.print("[red]Usage:[/red] /tasks gate-list <task_graph_id>")
            return
        task_graph_id = tokens[2]
        _, runtime_db_path = self._task_db_paths(ctx)
        rows = ApprovalStore(runtime_db_path).list_subject(task_graph_id)
        if not rows:
            ctx.console.print("[dim]No gate decisions recorded.[/dim]")
            return
        table = Table(title=f"Gate Decisions: {task_graph_id}")
        table.add_column("Gate", style="cyan")
        table.add_column("Decision", style="green")
        table.add_column("Approver", style="magenta")
        table.add_column("Created", style="white")
        table.add_column("Expires", style="yellow")
        for row in rows:
            table.add_row(
                str(row.get("gate_id", "")),
                str(row.get("decision", "")),
                str(row.get("approver") or ""),
                str(row.get("created_at", "")),
                str(row.get("expires_at") or ""),
            )
        ctx.console.print(table)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _policy_scope_for_graph(graph: Any) -> tuple[str, tuple[str, ...]]:
    risk_level = str(getattr(graph, "risk_level", "") or "").strip().lower()
    metadata = getattr(graph, "metadata", {}) or {}

    intents: list[str] = []
    intent_label = metadata.get("intent") if isinstance(metadata, dict) else None
    if isinstance(intent_label, str) and intent_label.strip():
        intents.append(intent_label.strip())
    goal = getattr(graph, "goal", None)
    if isinstance(goal, str) and goal.strip():
        intents.append(goal.strip())

    deduped = tuple(dict.fromkeys(intents))
    return risk_level, deduped


def _resolve_permission_mode_and_rules(
    requested_mode: str | None,
    guardrail_policy: Any,
    ctx: CommandContext,
) -> tuple[PermissionMode, tuple]:
    from brain.policies import PolicyRule

    mode_value = requested_mode or ctx.settings.policies.permission_mode
    try:
        mode = PermissionMode(mode_value)
    except ValueError:
        ctx.console.print(
            f"[red]Invalid permission mode:[/red] {mode_value}. Use ask, plan, auto_edit, or bypass."  # noqa: E501
        )
        mode = PermissionMode.ASK
    merged_rules = tuple(guardrail_policy.rules) + tuple(
        PolicyRule(
            effect=rule.effect,
            capability_pattern=rule.capability_pattern,
            args_pattern=rule.args_pattern,
        )
        for rule in ctx.settings.policies.rules
    )
    return mode, merged_rules

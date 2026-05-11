"""Workflow automation tools for the agent tool registry."""

from __future__ import annotations

import json
import shlex
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def _http_method_surface_kind(
    _registry: "AgentToolRegistry", arguments: dict[str, Any] | None
) -> str:
    if arguments is None:
        return "mixed"
    method = str((arguments or {}).get("method", "GET")).strip().upper()
    return "read" if method in {"GET", "HEAD", "OPTIONS"} else "write"


def register_workflow_tools(registry: "AgentToolRegistry") -> None:
    """Register workflow tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["run_shell"] = ToolSpec(
        name="run_shell",
        description="Compatibility alias for shell_exec using a command-string input. Requires user approval.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute"},
                "cwd": {"type": "string", "description": "Working directory (optional)"},
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 120,
                    "description": "Command timeout in seconds",
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "Return the resolved command without executing it",
                },
            },
            "required": ["command"],
        },
        fn=lambda args: _run_shell(registry, args),
        metadata={"alias_for": "shell_exec", "deprecated": True, "risk_tags": ["write"]},
    )
    registry._write_tools.add("run_shell")

    registry.tools["http_request"] = ToolSpec(
        name="http_request",
        description="Make an HTTP request. GET is read-only; POST/PUT/DELETE require write confirmation.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Request URL"},
                "method": {
                    "type": "string",
                    "enum": ["GET", "POST", "PUT", "DELETE", "PATCH"],
                    "description": "HTTP method",
                },
                "headers": {
                    "type": "object",
                    "description": "Request headers",
                },
                "body": {"type": "string", "description": "Request body (for POST/PUT/PATCH)"},
            },
            "required": ["url"],
        },
        fn=lambda args: _http_request(registry, args),
        surface_contract={
            "default_kind": "mixed",
            "resolver": _http_method_surface_kind,
            "list_status": "mixed",
            "list_notes": {
                "plan": "read methods enabled; mutating methods blocked",
                "ask": "read methods enabled; mutating methods require confirmation",
                "default": "all methods enabled",
            },
        },
    )

    registry.tools["schedule_task"] = ToolSpec(
        name="schedule_task",
        description="Compatibility alias for task_create with relative due-date parsing and recurrence metadata.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Task title"},
                "description": {"type": "string", "description": "Task description"},
                "due_date": {
                    "type": "string",
                    "description": "Due date (ISO format or relative: +1d, +1w)",
                },
                "recurrence": {
                    "type": "string",
                    "enum": ["daily", "weekly", "monthly"],
                    "description": "Recurrence pattern (optional)",
                },
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "description": "Task priority",
                },
                "project_id": {"type": "string", "description": "Associated project ID (optional)"},
            },
            "required": ["title"],
        },
        fn=lambda args: _schedule_task(registry, args),
        metadata={"alias_for": "task_create", "deprecated": True, "risk_tags": ["write"]},
    )
    registry._write_tools.add("schedule_task")

    # --- SOTA additions ---

    registry.tools["compose_workflow"] = ToolSpec(
        name="compose_workflow",
        description=(
            "Define a multi-step workflow as a DAG of tasks with dependencies. "
            "Validates for cycles and persists for later execution."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Workflow name"},
                "description": {"type": "string", "description": "Workflow description"},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "Step ID"},
                            "command": {"type": "string", "description": "Shell command to run"},
                            "depends_on": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Step IDs this step depends on",
                            },
                            "timeout_s": {
                                "type": "integer",
                                "description": "Step timeout (default 60)",
                            },
                            "retry": {"type": "integer", "description": "Retry count (default 0)"},
                        },
                        "required": ["id", "command"],
                    },
                    "description": "List of workflow steps",
                },
            },
            "required": ["name", "steps"],
        },
        fn=lambda args: _compose_workflow(registry, args),
    )
    registry._write_tools.add("compose_workflow")

    registry.tools["execute_workflow"] = ToolSpec(
        name="execute_workflow",
        description=(
            "Execute a previously composed workflow. Runs steps respecting "
            "dependency order with wave-parallel execution and retry."
        ),
        parameters={
            "type": "object",
            "properties": {
                "workflow_id": {"type": "string", "description": "Workflow ID to execute"},
                "dry_run": {
                    "type": "boolean",
                    "description": "Show execution plan without running (default false)",
                },
            },
            "required": ["workflow_id"],
        },
        fn=lambda args: _execute_workflow(registry, args),
    )
    registry._write_tools.add("execute_workflow")

    registry.tools["list_workflows"] = ToolSpec(
        name="list_workflows",
        description="List all saved workflow definitions.",
        parameters={
            "type": "object",
            "properties": {},
        },
        fn=lambda args: _list_workflows(registry, args),
    )

    registry.tools["workflow_from_template"] = ToolSpec(
        name="workflow_from_template",
        description="Create a workflow from an existing template in ops/workflow_templates/.",
        parameters={
            "type": "object",
            "properties": {
                "template_id": {
                    "type": "string",
                    "description": "Template ID (e.g. 'context_qa', 'data_summary')",
                },
                "variables": {
                    "type": "object",
                    "description": "Template variable substitutions",
                },
                "name": {"type": "string", "description": "Override workflow name (optional)"},
            },
            "required": ["template_id"],
        },
        fn=lambda args: _workflow_from_template(registry, args),
    )
    registry._write_tools.add("workflow_from_template")

    registry.tools["cron_manage"] = ToolSpec(
        name="cron_manage",
        description="Create, list, or delete recurring scheduled commands.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "list", "delete"],
                    "description": "Action to perform",
                },
                "schedule": {
                    "type": "string",
                    "description": "Cron expression (for create, e.g. '0 9 * * *')",
                },
                "command": {"type": "string", "description": "Command to schedule (for create)"},
                "cron_id": {"type": "string", "description": "Cron ID (for delete)"},
                "label": {"type": "string", "description": "Human-friendly label (for create)"},
            },
            "required": ["action"],
        },
        fn=lambda args: _cron_manage(registry, args),
    )
    registry._write_tools.add("cron_manage")


def _run_shell(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.kernel.tools.local_platform import ShellExecRequest

    command = str(arguments.get("command", "")).strip()
    if not command:
        return {"error": "Command is required"}

    result = registry._platform_tools.shell_exec(
        ShellExecRequest(
            command=command,
            cwd=str(arguments.get("cwd", "")).strip() or None,
            timeout_s=arguments.get("timeout_s"),
            dry_run=bool(arguments.get("dry_run", False)),
        )
    )
    return result.model_dump(mode="json")


def _http_request(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    import urllib.error
    import urllib.request

    url = str(arguments.get("url", "")).strip()
    method = str(arguments.get("method", "GET")).upper()
    headers = arguments.get("headers") or {}
    body = arguments.get("body")

    if not url:
        return {"error": "URL is required"}

    try:
        data = body.encode("utf-8") if body else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=30) as resp:
            response_body = resp.read(10240).decode("utf-8", errors="replace")
            return {
                "status_code": resp.status,
                "headers": dict(resp.headers),
                "body": response_body,
            }
    except urllib.error.HTTPError as exc:
        return {
            "status_code": exc.code,
            "error": str(exc),
            "body": exc.read(10240).decode("utf-8", errors="replace") if exc.fp else "",
        }
    except Exception as exc:
        return {"error": str(exc)}


def _schedule_task(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.kernel.tools.local_platform import TaskCreateRequest
    from brain.workflows.scheduler import Scheduler

    title = str(arguments.get("title", "")).strip()
    if not title:
        return {"error": "Task title is required"}

    scheduler = Scheduler(registry.settings.paths.db_path)

    due_date = arguments.get("due_date")
    if due_date:
        due_date = scheduler.parse_relative_date(str(due_date))

    metadata: dict[str, Any] = {}
    recurrence = arguments.get("recurrence")
    project_id = arguments.get("project_id")
    if recurrence:
        metadata["recurrence"] = str(recurrence)
    if project_id:
        metadata["project_id"] = str(project_id)

    result = registry._platform_tools.task_create(
        TaskCreateRequest(
            title=title,
            description=str(arguments.get("description", "")),
            priority=str(arguments.get("priority", "medium")),
            due_at=str(due_date) if due_date else None,
            metadata=metadata,
            source="workflow.schedule_task",
        )
    )
    task = result.get("task") or {}
    return {
        "task_id": result.get("task_id"),
        "title": task.get("title", title),
        "due_date": task.get("due_at"),
        "status": task.get("status", "open"),
        "task": task,
    }


# ---------------------------------------------------------------------------
# SOTA additions: compose, execute, list, template, cron
# ---------------------------------------------------------------------------

_WORKFLOWS_DIR_NAME = "workflows"


def _get_workflows_dir(registry: "AgentToolRegistry") -> Path:
    """Get or create workflows storage directory."""
    try:
        state_dir = registry.settings.paths.state_dir
    except AttributeError:
        state_dir = Path.home() / ".secondbrain" / "state"
    wf_dir = state_dir / _WORKFLOWS_DIR_NAME
    wf_dir.mkdir(parents=True, exist_ok=True)
    return wf_dir


def _topological_sort(steps: list[dict[str, Any]]) -> list[list[str]] | None:
    """Topological sort returning execution waves. Returns None if cycle detected."""
    step_ids = {s["id"] for s in steps}
    deps: dict[str, set[str]] = {}
    for s in steps:
        deps[s["id"]] = set(s.get("depends_on") or []) & step_ids

    waves: list[list[str]] = []
    remaining = dict(deps)

    while remaining:
        # Find all steps with no remaining dependencies
        ready = [sid for sid, d in remaining.items() if not d]
        if not ready:
            return None  # Cycle detected
        waves.append(sorted(ready))
        for sid in ready:
            del remaining[sid]
        for d in remaining.values():
            d -= set(ready)

    return waves


def _compose_workflow(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Define a workflow DAG and persist it."""
    name = str(arguments.get("name", "")).strip()
    if not name:
        return {"error": "name is required"}

    steps = arguments.get("steps") or []
    if not steps:
        return {"error": "steps list is required"}

    # Validate step IDs unique
    ids = [s["id"] for s in steps]
    if len(ids) != len(set(ids)):
        return {"error": "Duplicate step IDs found"}

    # Validate dependencies reference existing steps
    id_set = set(ids)
    for s in steps:
        for dep in s.get("depends_on") or []:
            if dep not in id_set:
                return {"error": f"Step '{s['id']}' depends on unknown step '{dep}'"}

    # Check for cycles via topological sort
    waves = _topological_sort(steps)
    if waves is None:
        return {"error": "Circular dependency detected in workflow steps"}

    workflow_id = f"wf_{uuid.uuid4().hex[:8]}"
    spec = {
        "workflow_id": workflow_id,
        "name": name,
        "description": arguments.get("description", ""),
        "steps": steps,
        "execution_order": waves,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }

    wf_dir = _get_workflows_dir(registry)
    out = wf_dir / f"{workflow_id}.json"
    out.write_text(json.dumps(spec, indent=2), encoding="utf-8")

    return {
        "workflow_id": workflow_id,
        "name": name,
        "step_count": len(steps),
        "wave_count": len(waves),
        "execution_order": waves,
        "path": str(out),
    }


def _execute_workflow(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute a workflow with wave-parallel execution."""
    workflow_id = str(arguments.get("workflow_id", "")).strip()
    if not workflow_id:
        return {"error": "workflow_id is required"}

    dry_run = bool(arguments.get("dry_run", False))

    wf_dir = _get_workflows_dir(registry)
    spec_path = wf_dir / f"{workflow_id}.json"
    if not spec_path.exists():
        return {"error": f"Workflow not found: {workflow_id}"}

    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"error": f"Cannot load workflow: {exc}"}

    waves = spec.get("execution_order", [])
    steps_by_id = {s["id"]: s for s in spec.get("steps", [])}

    if dry_run:
        return {
            "workflow_id": workflow_id,
            "dry_run": True,
            "waves": waves,
            "step_count": len(steps_by_id),
        }

    results: dict[str, dict[str, Any]] = {}
    failed_steps: set[str] = set()
    start_time = time.monotonic()

    for wave in waves:

        def _run_step(step_id: str) -> tuple[str, dict[str, Any]]:
            step = steps_by_id[step_id]
            # Skip if any dependency failed
            for dep in step.get("depends_on") or []:
                if dep in failed_steps:
                    return step_id, {"status": "skipped", "reason": f"dependency '{dep}' failed"}

            timeout = int(step.get("timeout_s", 60))
            retries = int(step.get("retry", 0))
            command = step["command"]
            last_err = None

            for attempt in range(retries + 1):
                try:
                    proc = subprocess.run(
                        shlex.split(command),
                        shell=False,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                    )
                    if proc.returncode == 0:
                        return step_id, {
                            "status": "success",
                            "stdout": proc.stdout[:2048],
                            "returncode": 0,
                            "attempt": attempt + 1,
                        }
                    last_err = proc.stderr[:1024]
                except subprocess.TimeoutExpired:
                    last_err = f"Timed out after {timeout}s"
                except Exception as exc:
                    last_err = str(exc)

            return step_id, {"status": "failed", "error": last_err, "attempts": retries + 1}

        with ThreadPoolExecutor(max_workers=min(4, len(wave))) as pool:
            futures = {pool.submit(_run_step, sid): sid for sid in wave}
            for future in as_completed(futures):
                step_id, result = future.result()
                results[step_id] = result
                if result["status"] != "success":
                    failed_steps.add(step_id)

    total_ms = round((time.monotonic() - start_time) * 1000, 1)
    return {
        "workflow_id": workflow_id,
        "steps": results,
        "total_duration_ms": total_ms,
        "success": len(failed_steps) == 0,
        "failed_count": len(failed_steps),
    }


def _list_workflows(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """List saved workflow definitions."""
    wf_dir = _get_workflows_dir(registry)
    workflows = []
    for f in sorted(wf_dir.glob("wf_*.json")):
        try:
            spec = json.loads(f.read_text(encoding="utf-8"))
            workflows.append(
                {
                    "workflow_id": spec.get("workflow_id", f.stem),
                    "name": spec.get("name", ""),
                    "step_count": len(spec.get("steps", [])),
                    "created_at": spec.get("created_at", ""),
                }
            )
        except Exception:
            continue
    return {"workflows": workflows, "count": len(workflows)}


def _workflow_from_template(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    """Create a workflow from a template in ops/workflow_templates/."""
    template_id = str(arguments.get("template_id", "")).strip()
    if not template_id:
        return {"error": "template_id is required"}

    variables = arguments.get("variables") or {}

    # Find template file
    templates_dir = Path("ops/workflow_templates")
    if not templates_dir.exists():
        # Try relative to project root
        try:
            project_root = registry.settings.paths.project_root
            templates_dir = project_root / "ops" / "workflow_templates"
        except AttributeError:
            pass

    candidates = [
        templates_dir / f"{template_id}.yaml",
        templates_dir / f"{template_id}.yml",
        templates_dir / f"{template_id}.json",
    ]
    template_path = None
    for c in candidates:
        if c.exists():
            template_path = c
            break

    if template_path is None:
        return {"error": f"Template not found: {template_id}. Checked: {templates_dir}"}

    try:
        raw = template_path.read_text(encoding="utf-8")
    except Exception as exc:
        return {"error": f"Cannot read template: {exc}"}

    # Substitute variables
    for key, value in variables.items():
        raw = raw.replace(f"{{{{{key}}}}}", str(value))
        raw = raw.replace(f"{{inputs.{key}}}", str(value))

    # Parse template
    try:
        if template_path.suffix in (".yaml", ".yml"):
            import yaml  # type: ignore

            spec = yaml.safe_load(raw)
        else:
            spec = json.loads(raw)
    except Exception as exc:
        return {"error": f"Template parse error: {exc}"}

    workflow_name = arguments.get("name") or spec.get("title") or f"from_{template_id}"

    # Convert template steps to compose format
    steps = []
    for step in spec.get("steps", []):
        steps.append(
            {
                "id": step.get("id", f"step_{len(steps)}"),
                "command": step.get("template", step.get("command", "echo placeholder")),
                "depends_on": step.get("depends_on", []),
                "timeout_s": step.get("timeout_s", 60),
            }
        )

    return _compose_workflow(
        registry,
        {
            "name": workflow_name,
            "description": f"Created from template: {template_id}",
            "steps": steps,
        },
    )


def _cron_manage(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Create, list, or delete cron-like scheduled commands."""
    action = str(arguments.get("action", "")).strip().lower()

    cron_file = _get_workflows_dir(registry) / "cron_registry.json"

    # Load existing crons
    crons: list[dict[str, Any]] = []
    if cron_file.exists():
        try:
            crons = json.loads(cron_file.read_text(encoding="utf-8"))
        except Exception:
            crons = []

    if action == "list":
        return {"crons": crons, "count": len(crons)}

    if action == "create":
        schedule = str(arguments.get("schedule", "")).strip()
        command = str(arguments.get("command", "")).strip()
        if not schedule or not command:
            return {"error": "schedule and command are required for create"}

        cron_id = f"cron_{uuid.uuid4().hex[:8]}"
        entry = {
            "cron_id": cron_id,
            "schedule": schedule,
            "command": command,
            "label": arguments.get("label", ""),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "enabled": True,
        }
        crons.append(entry)
        cron_file.write_text(json.dumps(crons, indent=2), encoding="utf-8")
        return {"cron_id": cron_id, "created": True, "entry": entry}

    if action == "delete":
        cron_id = str(arguments.get("cron_id", "")).strip()
        if not cron_id:
            return {"error": "cron_id is required for delete"}
        original_len = len(crons)
        crons = [c for c in crons if c.get("cron_id") != cron_id]
        if len(crons) == original_len:
            return {"error": f"Cron not found: {cron_id}"}
        cron_file.write_text(json.dumps(crons, indent=2), encoding="utf-8")
        return {"deleted": cron_id, "remaining": len(crons)}

    return {"error": f"Unknown cron action: {action}"}

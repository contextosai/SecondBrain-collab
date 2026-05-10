"""Bridge to the `claude` CLI (Claude Code) binary.

Wraps the modern non-interactive ``claude --print`` flow so SecondBrain can
delegate tasks to Claude Code with vault context automatically injected.
"""

from __future__ import annotations

import os
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from brain.superpowers.sessions import (
    SessionRecord,
    SessionStore,
    allocate_workdir,
)
from brain.superpowers.skill_inject import SkillInjectionResult, inject_skills

_CLAUDE_BINARY = "claude"
_MAX_CONTEXT_CHARS = 12_000  # ~3 k tokens — stays well inside claude --print limits
_CLAUDE_AUTH_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_API_KEY",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)
_CLAUDE_KEEP_AUTH_ENV = "SB_CLAUDE_PRESERVE_AUTH_ENV"
_BRIDGE_RESULT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "status": {
            "type": "string",
            "enum": ["success", "partial", "blocked", "error"],
        },
        "summary": {"type": "string"},
        "write_status": {
            "type": "string",
            "enum": ["succeeded", "denied", "no_op", "unknown"],
        },
        "changed_files": {
            "type": "array",
            "items": {"type": "string"},
        },
        "notes": {
            "type": "array",
            "items": {"type": "string"},
        },
        "next_action": {"type": "string"},
    },
    "required": ["status", "summary", "write_status", "changed_files", "notes"],
}
_BRIDGE_RESULT_REQUIRED_KEYS = frozenset(_BRIDGE_RESULT_SCHEMA["required"])


@dataclass
class BridgeResult:
    """Structured result from an external CLI bridge call."""

    ok: bool
    stdout: str
    stderr: str
    returncode: int
    context_chars: int = 0  # chars of SecondBrain context injected into the prompt
    last_message: str = ""
    structured_output: dict[str, object] | None = None
    events: list[dict[str, object]] = field(default_factory=list)
    runtime_metadata: dict[str, object] | None = None
    session: SessionRecord | None = None
    skill_injection: SkillInjectionResult | None = None


def _normalize_cli_path(path: str | Path) -> str:
    """Return a stable string path for external CLI flags."""
    return str(Path(path).expanduser())


def _resolve_target_path(path: str | Path, cwd: str | Path | None = None) -> Path:
    """Resolve a user-supplied path, optionally relative to a provided working dir."""
    candidate = Path(path).expanduser()
    if cwd is not None and not candidate.is_absolute():
        candidate = Path(cwd).expanduser() / candidate
    return candidate


def _bridge_env() -> dict[str, str]:
    """Build a subprocess env that prefers local Claude CLI session auth.

    ``scripts/sb`` sources provider keys from ``.env`` and ``keys.env`` so the
    main SecondBrain runtime can call hosted APIs. Claude Code behaves
    differently: when Anthropic auth env vars are present it can switch from the
    user's local Claude session to direct API-key auth. That makes ``sb claude``
    fail with account/billing errors even when raw ``claude --print`` works in
    the same shell.

    By default, strip Anthropic-specific auth env vars for the Claude
    subprocess only. Operators can opt out by setting
    ``SB_CLAUDE_PRESERVE_AUTH_ENV=1``.
    """
    env = dict(os.environ)
    if env.get(_CLAUDE_KEEP_AUTH_ENV, "").strip().lower() in {"1", "true", "yes", "on"}:
        return env
    for key in _CLAUDE_AUTH_ENV_VARS:
        env.pop(key, None)
    return env


class ClaudeBridge:
    """Thin subprocess wrapper around the `claude` CLI binary.

    The bridge prepends a ``<context>`` block (built from SecondBrain's vault)
    to every prompt so Claude Code has full domain awareness.

    Example::

        bridge = ClaudeBridge()
        if bridge.available():
            result = bridge.run("summarize all open loops", context_preamble=ctx)
            print(result.stdout)
    """

    def __init__(
        self,
        binary: str = _CLAUDE_BINARY,
        *,
        session_store: SessionStore | None = None,
    ) -> None:
        self._binary = binary
        self._session_store = session_store

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def available(self) -> bool:
        """Return True if the `claude` binary is on PATH."""
        return shutil.which(self._binary) is not None

    def version(self) -> str:
        """Return the claude binary version string (empty string on failure)."""
        try:
            proc = subprocess.run(
                [self._binary, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                env=_bridge_env(),
            )
            return (proc.stdout or proc.stderr).strip()
        except Exception:
            return ""

    def run(
        self,
        task: str,
        context_preamble: str = "",
        model: Optional[str] = None,
        cwd: str | Path | None = None,
        add_dirs: Optional[list[str | Path]] = None,
        permission_mode: Optional[str] = None,
        timeout: int = 300,
        session_name: Optional[str] = None,
        skills: Optional[list[str]] = None,
    ) -> BridgeResult:
        """Run ``claude --print`` with optional SecondBrain context.

        Args:
            task: The natural-language task or question.
            context_preamble: Vault context to inject before the task (built
                by the CLI layer from SecondBrain retrieval).
            model: Optional model override passed via ``--model``.
            cwd: Optional working directory for the external CLI session.
            add_dirs: Optional extra directories to expose via ``--add-dir``.
            permission_mode: Optional Claude permission mode override.
            timeout: Subprocess timeout in seconds.
            session_name: Optional durable session alias. When provided, the
                bridge persists ``(session_id, work_dir)`` in the shared
                :class:`SessionStore` and reuses them on subsequent calls.
                The CLI is invoked with ``--resume <session_id>`` whenever a
                prior session id is available.
            skills: Optional list of skill slugs to inject under
                ``<workdir>/.claude/skills/`` before invoking the CLI.

        Returns:
            :class:`BridgeResult` with stdout, stderr, returncode, and
            the number of context characters injected.
        """
        if not self.available():
            return BridgeResult(
                ok=False,
                stdout="",
                stderr=(
                    f"`{self._binary}` binary not found. "
                    "Install with: npm install -g @anthropic-ai/claude-code"
                ),
                returncode=127,
            )

        session_record: SessionRecord | None = None
        resume_session_id: str | None = None
        effective_cwd: str | Path | None = cwd

        if session_name:
            store = self._session_store or SessionStore()
            existing = store.get("claude", session_name)
            if existing is not None and existing.work_dir:
                work_dir = Path(existing.work_dir)
                work_dir.mkdir(parents=True, exist_ok=True)
            else:
                work_dir = allocate_workdir("claude", session_name)
            if cwd is None:
                effective_cwd = work_dir
            if existing is not None and existing.session_id:
                resume_session_id = existing.session_id
            session_record = existing or SessionRecord(
                bridge="claude",
                name=session_name,
                work_dir=str(work_dir),
            )
            session_record.work_dir = str(work_dir)
            self._session_store = store

        skill_result: SkillInjectionResult | None = None
        if skills:
            inject_root = Path(effective_cwd) if effective_cwd is not None else None
            if inject_root is None:
                inject_root = allocate_workdir("claude", session_name or "_ephemeral")
                effective_cwd = inject_root
            skill_result = inject_skills(skills, provider="claude", workdir=inject_root)

        preamble = context_preamble[:_MAX_CONTEXT_CHARS] if context_preamble else ""
        combined = self._build_prompt(task, preamble)

        cmd = [self._binary]
        if model:
            cmd += ["--model", model]
        if permission_mode:
            cmd += ["--permission-mode", permission_mode]
        if effective_cwd is not None:
            cmd += ["--add-dir", _normalize_cli_path(effective_cwd)]
        for add_dir in add_dirs or []:
            cmd += ["--add-dir", _normalize_cli_path(add_dir)]
        cmd += [
            "--print",
            "--verbose",
            "--output-format",
            "stream-json",
            "--include-hook-events",
        ]
        if resume_session_id:
            cmd += ["--resume", resume_session_id]
        elif not session_name:
            # Only opt out of CLI-side session persistence for ephemeral runs.
            cmd += ["--no-session-persistence"]
        cmd += [
            "--json-schema",
            json.dumps(_BRIDGE_RESULT_SCHEMA),
            combined,
        ]

        result = self._exec(
            cmd,
            context_chars=len(preamble),
            timeout=timeout,
            cwd=_normalize_cli_path(effective_cwd) if effective_cwd is not None else None,
        )
        result.skill_injection = skill_result

        if session_record is not None and self._session_store is not None:
            new_session_id = _session_id_from_metadata(result.runtime_metadata)
            persisted = self._session_store.touch(
                "claude",
                session_name,
                session_id=new_session_id or session_record.session_id or "",
                work_dir=session_record.work_dir,
                metadata={
                    "model": model,
                    "permission_mode": permission_mode,
                    "last_returncode": result.returncode,
                },
            )
            result.session = persisted

        return result

    def review(
        self,
        path: str | Path,
        context_preamble: str = "",
        model: Optional[str] = None,
        cwd: str | Path | None = None,
        add_dirs: Optional[list[str | Path]] = None,
        permission_mode: Optional[str] = None,
        timeout: int = 180,
        session_name: Optional[str] = None,
        skills: Optional[list[str]] = None,
    ) -> BridgeResult:
        """Ask claude to review a file or directory with SecondBrain context.

        Args:
            path: Local file or directory path to review.
            context_preamble: Vault context to inject.
            model: Optional model override.
            cwd: Optional working directory for relative paths and CLI execution.
            add_dirs: Optional extra directories to expose via ``--add-dir``.
            permission_mode: Optional Claude permission mode override.
            timeout: Subprocess timeout in seconds.
        """
        p = _resolve_target_path(path, cwd)
        if not p.exists():
            return BridgeResult(
                ok=False,
                stdout="",
                stderr=f"Path not found: {p}",
                returncode=1,
            )
        task = (
            f"Review the code/content at {p.resolve()}. "
            "Provide a concise assessment covering: quality, potential bugs, "
            "security concerns, and concrete improvement suggestions."
        )
        return self.run(
            task,
            context_preamble=context_preamble,
            model=model,
            cwd=cwd,
            add_dirs=add_dirs,
            permission_mode=permission_mode,
            timeout=timeout,
            session_name=session_name,
            skills=skills,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _exec(
        self,
        cmd: list[str],
        *,
        context_chars: int,
        timeout: int,
        cwd: str | None = None,
    ) -> BridgeResult:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=cwd,
                env=_bridge_env(),
            )
            stderr = (proc.stderr or "").strip()
            raw_stdout = proc.stdout or ""
            events = _parse_jsonl_events(raw_stdout)
            runtime_metadata = _extract_runtime_metadata(events)
            structured_output = _extract_structured_output(events)
            last_message = _extract_last_message(events, structured_output, runtime_metadata)
            stdout = _display_text(structured_output, last_message, raw_stdout)
            if proc.returncode != 0 and not stderr:
                stderr = (
                    last_message or stdout
                ).strip() or f"{self._binary} exited with code {proc.returncode} without output"
            return BridgeResult(
                ok=proc.returncode == 0,
                stdout=stdout,
                stderr=stderr,
                returncode=proc.returncode,
                context_chars=context_chars,
                last_message=last_message,
                structured_output=structured_output,
                events=events,
                runtime_metadata=runtime_metadata,
            )
        except subprocess.TimeoutExpired:
            return BridgeResult(
                ok=False,
                stdout="",
                stderr=f"claude timed out after {timeout}s",
                returncode=1,
                context_chars=context_chars,
            )
        except Exception as exc:
            return BridgeResult(
                ok=False,
                stdout="",
                stderr=str(exc),
                returncode=1,
                context_chars=context_chars,
            )

    @staticmethod
    def _build_prompt(task: str, context_preamble: str) -> str:
        contract = (
            "<secondbrain_claude_contract>\n"
            "You are executing as the Claude bridge for SecondBrain.\n"
            "Perform the requested task truthfully against the local workspace.\n"
            "Your final response must match the provided JSON schema.\n"
            "Set write_status to:\n"
            "- succeeded: you changed one or more files in the workspace\n"
            "- denied: you intended to write but permissions or policy blocked it\n"
            "- no_op: you made no file changes\n"
            "- unknown: only if you genuinely cannot determine the outcome\n"
            "List changed_files as workspace-relative paths when possible.\n"
            "Keep summary concise and factual.\n"
            "</secondbrain_claude_contract>"
        )
        if not context_preamble:
            return f"{contract}\n\n{task}"
        return f"<context>\n{context_preamble}\n</context>\n\n{contract}\n\n{task}"


def _session_id_from_metadata(metadata: dict[str, object] | None) -> str:
    """Extract the provider session id from the init event metadata.

    Returns an empty string when metadata is absent or the field is missing.
    """
    if not isinstance(metadata, dict):
        return ""
    value = metadata.get("session_id")
    return str(value).strip() if value else ""


def _parse_jsonl_events(stdout: str) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            events.append(payload)
    return events


def _extract_structured_output(events: list[dict[str, object]]) -> dict[str, object] | None:
    for event in reversed(events):
        payload = _find_structured_payload(event)
        if payload is not None:
            return payload
    return None


def _find_structured_payload(node: object) -> dict[str, object] | None:
    stack: list[object] = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if _is_structured_result(current):
                return current
            stack.extend(reversed(list(current.values())))
            continue
        if isinstance(current, list):
            stack.extend(reversed(current))
            continue
        if isinstance(current, str):
            parsed = _maybe_parse_json(current)
            if isinstance(parsed, dict):
                if _is_structured_result(parsed):
                    return parsed
                stack.append(parsed)
            elif isinstance(parsed, list):
                stack.append(parsed)
    return None


def _is_structured_result(payload: dict[str, object]) -> bool:
    return _BRIDGE_RESULT_REQUIRED_KEYS.issubset(payload.keys())


def _maybe_parse_json(value: str) -> object | None:
    text = value.strip()
    if not text or text[0] not in "[{":
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _extract_last_message(
    events: list[dict[str, object]],
    structured_output: dict[str, object] | None,
    runtime_metadata: dict[str, object] | None,
) -> str:
    if isinstance(structured_output, dict):
        try:
            return json.dumps(structured_output)
        except Exception:
            summary = structured_output.get("summary")
            return str(summary).strip() if summary is not None else ""
    if isinstance(runtime_metadata, dict):
        result_text = str(runtime_metadata.get("result_text") or "").strip()
        if result_text:
            return result_text
        assistant_text = str(runtime_metadata.get("assistant_text") or "").strip()
        if assistant_text:
            return assistant_text
    for event in reversed(events):
        text = _find_last_text(event)
        if text:
            return text
    return ""


def _extract_runtime_metadata(events: list[dict[str, object]]) -> dict[str, object] | None:
    init_event: dict[str, object] | None = None
    assistant_event: dict[str, object] | None = None
    result_event: dict[str, object] | None = None

    for event in events:
        event_type = str(event.get("type") or "").strip().lower()
        subtype = str(event.get("subtype") or "").strip().lower()
        if event_type == "system" and subtype == "init":
            init_event = event
        elif event_type == "assistant":
            assistant_event = event
        elif event_type == "result":
            result_event = event

    if init_event is None and assistant_event is None and result_event is None:
        return None

    payload: dict[str, object] = {}
    if isinstance(init_event, dict):
        payload.update(
            {
                "session_id": init_event.get("session_id"),
                "model": init_event.get("model"),
                "permission_mode": init_event.get("permissionMode"),
                "available_tools": init_event.get("tools"),
                "slash_commands": init_event.get("slash_commands"),
                "agents": init_event.get("agents"),
                "skills": init_event.get("skills"),
            }
        )
    if isinstance(assistant_event, dict):
        assistant_text = _assistant_event_text(assistant_event)
        if assistant_text:
            payload["assistant_text"] = assistant_text
        assistant_error = str(assistant_event.get("error") or "").strip()
        if assistant_error:
            payload["assistant_error"] = assistant_error
    if isinstance(result_event, dict):
        payload.update(
            {
                "result_subtype": result_event.get("subtype"),
                "terminal_reason": result_event.get("terminal_reason"),
                "duration_ms": result_event.get("duration_ms"),
                "total_cost_usd": result_event.get("total_cost_usd"),
                "permission_denials": result_event.get("permission_denials"),
            }
        )
        result_text = str(result_event.get("result") or "").strip()
        if result_text:
            payload["result_text"] = result_text

    return {key: value for key, value in payload.items() if value not in (None, "", [], {})}


def _assistant_event_text(event: dict[str, object]) -> str:
    message = event.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text") or "").strip()
                if text:
                    parts.append(text)
            if parts:
                return "\n".join(parts)
    text = str(event.get("text") or "").strip()
    if text:
        return text
    return ""


def _find_last_text(node: object) -> str:
    if isinstance(node, str):
        return node.strip()
    if isinstance(node, list):
        for item in reversed(node):
            text = _find_last_text(item)
            if text:
                return text
        return ""
    if isinstance(node, dict):
        for key in ("text", "message", "content", "output", "result"):
            if key in node:
                text = _find_last_text(node[key])
                if text:
                    return text
        for value in reversed(list(node.values())):
            text = _find_last_text(value)
            if text:
                return text
    return ""


def _display_text(
    structured_output: dict[str, object] | None,
    last_message: str,
    raw_stdout: str,
) -> str:
    if isinstance(structured_output, dict):
        summary = str(structured_output.get("summary") or "").strip()
        changed_files = structured_output.get("changed_files")
        if isinstance(changed_files, list):
            files = [str(item).strip() for item in changed_files if str(item).strip()]
        else:
            files = []
        parts = [summary] if summary else []
        if files:
            parts.append("Changed files: " + ", ".join(files))
        if parts:
            return "\n".join(parts)
    text = last_message.strip()
    if text:
        return text
    return raw_stdout

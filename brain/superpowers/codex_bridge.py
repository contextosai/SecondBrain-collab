"""Bridge to the OpenAI `codex` CLI binary.

Wraps the modern non-interactive ``codex exec`` flow so SecondBrain can
delegate coding tasks to Codex with vault context automatically injected.

Codex approval modes:
    suggest    — use a read-only sandbox (safe default)
    auto-edit  — use a workspace-write sandbox
    full-auto  — use Codex full-auto mode
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Literal, Optional

from brain.superpowers.claude_bridge import (
    BridgeResult,
    _MAX_CONTEXT_CHARS,
    _normalize_cli_path,
    _resolve_target_path,
)
from brain.superpowers.sessions import (
    SessionRecord,
    SessionStore,
    allocate_workdir,
)
from brain.superpowers.skill_inject import SkillInjectionResult, inject_skills

_CODEX_BINARY = "codex"
_CODEX_AUTH_ENV_VARS = (
    "OPENAI_API_KEY",
    "OPENAI_API_BASE",
    "OPENAI_BASE_URL",
    "OPENAI_ORG_ID",
    "OPENAI_PROJECT_ID",
)
_CODEX_KEEP_AUTH_ENV = "SB_CODEX_PRESERVE_AUTH_ENV"
_CODEX_RESULT_SCHEMA = {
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

ApprovalMode = Literal["suggest", "auto-edit", "full-auto"]
APPROVAL_MODES: tuple[str, ...] = ("suggest", "auto-edit", "full-auto")
_SANDBOX_BY_APPROVAL_MODE: dict[str, str] = {
    "suggest": "read-only",
    "auto-edit": "workspace-write",
}


def _bridge_env(*, codex_home: Path | None = None) -> dict[str, str]:
    """Build a subprocess env that prefers local Codex CLI session auth.

    ``scripts/sb`` loads provider keys for the main SecondBrain runtime, but
    leaking OpenAI auth vars into the Codex CLI can force Codex onto API-key
    auth instead of using the operator's existing local Codex login/session.
    Strip those vars for the bridge subprocess by default while leaving the
    parent SecondBrain process unchanged.

    When ``codex_home`` is provided (used by durable sessions) it is exported
    as ``CODEX_HOME`` so the CLI keeps its state inside the session workdir
    instead of the user's global ``~/.codex``.
    """
    env = dict(os.environ)
    if env.get(_CODEX_KEEP_AUTH_ENV, "").strip().lower() not in {"1", "true", "yes", "on"}:
        for key in _CODEX_AUTH_ENV_VARS:
            env.pop(key, None)
    if codex_home is not None:
        env["CODEX_HOME"] = str(codex_home)
    return env


class CodexBridge:
    """Thin subprocess wrapper around the OpenAI `codex` CLI binary.

    The bridge prepends a ``<context>`` block (built from SecondBrain's vault)
    to every prompt so Codex has full domain awareness.

    Example::

        bridge = CodexBridge()
        if bridge.available():
            result = bridge.run(
                "add unit tests for brain/data_agent/",
                context_preamble=ctx,
                approval_mode="auto-edit",
            )
            print(result.stdout)
    """

    def __init__(
        self,
        binary: str = _CODEX_BINARY,
        *,
        session_store: SessionStore | None = None,
    ) -> None:
        self._binary = binary
        self._session_store = session_store

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def available(self) -> bool:
        """Return True if the `codex` binary is on PATH."""
        return shutil.which(self._binary) is not None

    def version(self) -> str:
        """Return the codex binary version string (empty string on failure)."""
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
        approval_mode: ApprovalMode = "suggest",
        model: Optional[str] = None,
        cwd: str | Path | None = None,
        add_dirs: Optional[list[str | Path]] = None,
        timeout: int = 300,
        session_name: Optional[str] = None,
        skills: Optional[list[str]] = None,
    ) -> BridgeResult:
        """Run ``codex exec`` with task (+ optional SecondBrain context preamble).

        Args:
            task: Natural-language task for Codex.
            context_preamble: Vault context to inject before the task.
            approval_mode: ``suggest`` | ``auto-edit`` | ``full-auto``.
            model: Optional model override passed via ``--model``.
            cwd: Optional working directory for the external CLI session.
            add_dirs: Optional extra directories to expose via ``--add-dir``.
            timeout: Subprocess timeout in seconds.

        Returns:
            :class:`BridgeResult` with stdout, stderr, returncode, and
            the number of context characters injected.
        """
        if not self.available():
            return BridgeResult(
                ok=False,
                stdout="",
                stderr=(
                    f"`{self._binary}` binary not found. Install with: npm install -g @openai/codex"
                ),
                returncode=127,
            )

        session_record: SessionRecord | None = None
        codex_home: Path | None = None
        effective_cwd: str | Path | None = cwd

        if session_name:
            store = self._session_store or SessionStore()
            existing = store.get("codex", session_name)
            if existing is not None and existing.work_dir:
                work_dir = Path(existing.work_dir)
                work_dir.mkdir(parents=True, exist_ok=True)
            else:
                work_dir = allocate_workdir("codex", session_name)
            codex_home = work_dir / ".codex_home"
            codex_home.mkdir(parents=True, exist_ok=True)
            if cwd is None:
                effective_cwd = work_dir
            session_record = existing or SessionRecord(
                bridge="codex",
                name=session_name,
                work_dir=str(work_dir),
            )
            session_record.work_dir = str(work_dir)
            self._session_store = store

        skill_result: SkillInjectionResult | None = None
        if skills:
            inject_root = Path(effective_cwd) if effective_cwd is not None else None
            if inject_root is None:
                inject_root = allocate_workdir("codex", session_name or "_ephemeral")
                effective_cwd = inject_root
            skill_result = inject_skills(skills, provider="codex", workdir=inject_root)

        preamble = context_preamble[:_MAX_CONTEXT_CHARS] if context_preamble else ""
        combined = self._build_prompt(task, preamble)

        with tempfile.TemporaryDirectory(prefix="sb-codex-bridge-") as tmp_dir:
            schema_path = Path(tmp_dir) / "codex-output-schema.json"
            output_path = Path(tmp_dir) / "codex-last-message.json"
            schema_path.write_text(json.dumps(_CODEX_RESULT_SCHEMA), encoding="utf-8")

            cmd = [self._binary, "exec", "--json", "--color", "never"]
            # ``--ephemeral`` discards Codex's per-session state (session files
            # under $CODEX_HOME). Drop it when the caller opted into a durable
            # session so workdir artefacts and Codex's own session files
            # accumulate in the pinned CODEX_HOME across turns.
            if session_name is None:
                cmd.append("--ephemeral")
            if approval_mode == "full-auto":
                cmd.append("--full-auto")
            else:
                cmd += [
                    "--sandbox",
                    _SANDBOX_BY_APPROVAL_MODE[approval_mode],
                    "--ask-for-approval",
                    "never",
                ]
            if model:
                cmd += ["--model", model]
            if effective_cwd is not None:
                cmd += ["--cd", _normalize_cli_path(effective_cwd)]
            for add_dir in add_dirs or []:
                cmd += ["--add-dir", _normalize_cli_path(add_dir)]
            cmd += [
                "--output-schema",
                str(schema_path),
                "--output-last-message",
                str(output_path),
                combined,
            ]

            result = self._exec(
                cmd,
                context_chars=len(preamble),
                timeout=timeout,
                cwd=_normalize_cli_path(effective_cwd) if effective_cwd is not None else None,
                output_path=output_path,
                codex_home=codex_home,
            )
            result.skill_injection = skill_result

            if session_record is not None and self._session_store is not None:
                new_session_id = _codex_session_id_from_events(result.events)
                persisted = self._session_store.touch(
                    "codex",
                    session_name,
                    session_id=new_session_id or session_record.session_id or "",
                    work_dir=session_record.work_dir,
                    metadata={
                        "model": model,
                        "approval_mode": approval_mode,
                        "codex_home": str(codex_home) if codex_home else "",
                        "last_returncode": result.returncode,
                    },
                )
                result.session = persisted

            return result

    def review(
        self,
        path: str | Path,
        context_preamble: str = "",
        approval_mode: ApprovalMode = "suggest",
        cwd: str | Path | None = None,
        add_dirs: Optional[list[str | Path]] = None,
        timeout: int = 180,
        session_name: Optional[str] = None,
        skills: Optional[list[str]] = None,
    ) -> BridgeResult:
        """Ask Codex to review a file or directory with SecondBrain context.

        Args:
            path: Local file or directory path to review.
            context_preamble: Vault context to inject.
            approval_mode: Codex approval mode (default: ``suggest``).
            cwd: Optional working directory for relative paths and CLI execution.
            add_dirs: Optional extra directories to expose via ``--add-dir``.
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
            f"Review the code at {p.resolve()}. "
            "Identify bugs, style issues, and missing test coverage. "
            "Suggest concrete improvements."
        )
        return self.run(
            task,
            context_preamble=context_preamble,
            approval_mode=approval_mode,
            cwd=cwd,
            add_dirs=add_dirs,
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
        output_path: Path | None = None,
        codex_home: Path | None = None,
    ) -> BridgeResult:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=cwd,
                env=_bridge_env(codex_home=codex_home),
            )
            stderr = (proc.stderr or "").strip()
            raw_stdout = proc.stdout or ""
            events = _parse_jsonl_events(raw_stdout)
            structured_output, last_message = _read_structured_output(output_path)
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
            )
        except subprocess.TimeoutExpired:
            return BridgeResult(
                ok=False,
                stdout="",
                stderr=f"codex timed out after {timeout}s",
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
            "<secondbrain_codex_contract>\n"
            "You are executing as the Codex bridge for SecondBrain.\n"
            "Perform the requested coding task truthfully against the local workspace.\n"
            "Your final response must match the provided JSON schema.\n"
            "Set write_status to:\n"
            "- succeeded: you changed one or more files in the workspace\n"
            "- denied: you intended to write but sandbox/permissions blocked it\n"
            "- no_op: you made no file changes\n"
            "- unknown: only if you genuinely cannot determine the outcome\n"
            "List changed_files as workspace-relative paths when possible.\n"
            "Keep summary concise and factual.\n"
            "</secondbrain_codex_contract>"
        )
        if not context_preamble:
            return f"{contract}\n\n{task}"
        return f"<context>\n{context_preamble}\n</context>\n\n{contract}\n\n{task}"


def _codex_session_id_from_events(events: list[dict[str, object]]) -> str:
    """Extract a codex session/conversation id from the JSON event stream.

    Different codex CLI versions surface the id under different keys (e.g.
    ``session_id``, ``conversation_id``). We scan for the first non-empty
    match so this continues to work across minor CLI releases.
    """
    keys = ("session_id", "conversation_id", "sessionId", "conversationId")
    for event in events:
        if not isinstance(event, dict):
            continue
        for key in keys:
            value = event.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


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


def _read_structured_output(output_path: Path | None) -> tuple[dict[str, object] | None, str]:
    if output_path is None or not output_path.exists():
        return None, ""
    try:
        raw = output_path.read_text(encoding="utf-8").strip()
    except Exception:
        return None, ""
    if not raw:
        return None, ""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None, raw
    if isinstance(payload, dict):
        return payload, raw
    return None, raw


def _display_text(
    structured_output: dict[str, object] | None,
    last_message: str,
    raw_stdout: str,
) -> str:
    if structured_output:
        summary = str(structured_output.get("summary") or "").strip()
        changed_files = [
            str(item).strip()
            for item in (structured_output.get("changed_files") or [])
            if str(item).strip()
        ]
        if summary and changed_files:
            return f"{summary}\nChanged files: {', '.join(changed_files[:12])}"
        if summary:
            return summary
    if last_message:
        return last_message
    return raw_stdout

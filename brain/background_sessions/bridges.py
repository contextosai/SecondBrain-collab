"""Shared adapter contract for external CLI bridge sessions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from brain.superpowers.claude_bridge import BridgeResult, ClaudeBridge
from brain.superpowers.codex_bridge import CodexBridge
from brain.superpowers.worker_policy import SuperpowerWorkerPolicy, load_worker_policy

from .models import BackgroundSessionRecord


def normalize_codex_approval_mode(raw: str | None) -> str:
    """Map native UI approval words onto Codex bridge approval modes."""
    value = (raw or "").strip()
    aliases = {
        "": "suggest",
        "read_only": "suggest",
        "read-only": "suggest",
        "safe": "suggest",
        "auto_edit": "auto-edit",
        "full": "full-auto",
    }
    return aliases.get(value, value)


def _checkpoint_payload(result: BridgeResult) -> dict[str, object]:
    payload: dict[str, object] = {
        "ok": result.ok,
        "returncode": result.returncode,
        "stderr": result.stderr,
        "context_chars": result.context_chars,
    }
    if result.structured_output is not None:
        payload["structured_output"] = result.structured_output
    if result.runtime_metadata is not None:
        payload["runtime_metadata"] = result.runtime_metadata
    if result.events:
        payload["event_count"] = len(result.events)
        payload["event_types"] = [
            str(event.get("type") or event.get("event") or "unknown")
            for event in result.events
            if isinstance(event, dict)
        ]
    return payload


def _render_user_output(result: BridgeResult) -> str:
    if isinstance(result.structured_output, dict):
        summary = str(result.structured_output.get("summary") or "").strip()
        if summary:
            return summary
    return result.stdout.strip() or result.stderr.strip()


def _bridge_skills(session: BackgroundSessionRecord) -> list[str] | None:
    """Resolve skill slugs from background-session metadata for bridge injection."""
    resolved = session.metadata.get("resolved_skills")
    names: list[str] = []
    if isinstance(resolved, list):
        for item in resolved:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if name:
                names.append(name)
    raw = session.metadata.get("skills")
    if isinstance(raw, list):
        for item in raw:
            value = str(item or "").strip()
            if not value:
                continue
            names.append(value.rsplit("/", 1)[-1])
    ordered = list(dict.fromkeys(names))
    return ordered or None


def _worker_policy() -> SuperpowerWorkerPolicy:
    try:
        return load_worker_policy()
    except Exception:
        return SuperpowerWorkerPolicy()


@dataclass(frozen=True)
class ExternalBridgeStep:
    task: str
    context_preamble: str = ""
    cwd: str | None = None
    model: str | None = None


class ExternalBridgeAdapter(Protocol):
    """Common contract for bridge-backed background sessions."""

    engine: str

    def start_session(self, session: BackgroundSessionRecord) -> None: ...

    def run_step(
        self, session: BackgroundSessionRecord, step: ExternalBridgeStep
    ) -> BridgeResult: ...

    def checkpoint(
        self, session: BackgroundSessionRecord, result: BridgeResult
    ) -> dict[str, object]: ...

    def resume(
        self, session: BackgroundSessionRecord, step: ExternalBridgeStep
    ) -> BridgeResult: ...

    def cancel(self, session: BackgroundSessionRecord) -> None: ...

    def render_user_output(self, result: BridgeResult) -> str: ...


class ClaudeSessionAdapter:
    engine = "claude"

    def __init__(self) -> None:
        self.bridge = ClaudeBridge()

    def start_session(self, session: BackgroundSessionRecord) -> None:
        _ = session

    def run_step(self, session: BackgroundSessionRecord, step: ExternalBridgeStep) -> BridgeResult:
        add_dirs = []
        if step.cwd:
            add_dirs.append(Path(step.cwd))
        return self.bridge.run(
            step.task,
            context_preamble=step.context_preamble,
            model=step.model,
            cwd=step.cwd,
            add_dirs=add_dirs,
            permission_mode=session.permission_mode
            or _worker_policy().safety.claude_default_permission_mode
            or None,
            session_name=session.session_id,
            skills=_bridge_skills(session),
        )

    def checkpoint(
        self, session: BackgroundSessionRecord, result: BridgeResult
    ) -> dict[str, object]:
        _ = session
        return _checkpoint_payload(result)

    def resume(self, session: BackgroundSessionRecord, step: ExternalBridgeStep) -> BridgeResult:
        return self.run_step(session, step)

    def cancel(self, session: BackgroundSessionRecord) -> None:
        _ = session

    def render_user_output(self, result: BridgeResult) -> str:
        return _render_user_output(result)


class CodexSessionAdapter:
    engine = "codex"

    def __init__(self) -> None:
        self.bridge = CodexBridge()

    def start_session(self, session: BackgroundSessionRecord) -> None:
        _ = session

    def run_step(self, session: BackgroundSessionRecord, step: ExternalBridgeStep) -> BridgeResult:
        add_dirs = []
        if step.cwd:
            add_dirs.append(Path(step.cwd))
        return self.bridge.run(
            step.task,
            context_preamble=step.context_preamble,
            approval_mode=normalize_codex_approval_mode(
                session.approval_mode or _worker_policy().safety.codex_default_approval_mode
            ),  # type: ignore[arg-type]
            model=step.model,
            cwd=step.cwd,
            add_dirs=add_dirs,
            session_name=session.session_id,
            skills=_bridge_skills(session),
        )

    def checkpoint(
        self, session: BackgroundSessionRecord, result: BridgeResult
    ) -> dict[str, object]:
        _ = session
        return _checkpoint_payload(result)

    def resume(self, session: BackgroundSessionRecord, step: ExternalBridgeStep) -> BridgeResult:
        return self.run_step(session, step)

    def cancel(self, session: BackgroundSessionRecord) -> None:
        _ = session

    def render_user_output(self, result: BridgeResult) -> str:
        return _render_user_output(result)

"""SessionCommitGate — clean-state requirement for project-mode sessions.

The article's discipline: every coding-agent session ends with (1) a smoke run
to confirm the repo is in a working state, (2) a commit referencing the touched
files, and (3) an entry appended to `.sb/progress.md`. On smoke failure the
changes are stashed (never discarded) and a failure entry is logged.

The gate is invoked explicitly — by the user via `sb project finalize` or by an
agent harness that has been configured to run it. It does not auto-attach to
every chat turn; that would be a heavy default for ambient REPL use.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from brain.agent.project_mode.bootstrap import (
    PROGRESS_FILE_NAME,
    PROJECT_DIR_NAME,
)


SMOKE_SCRIPT_NAME = "smoke.sh"


@dataclass
class GateResult:
    """Outcome of a single ``SessionCommitGate.finalize`` invocation."""

    ok: bool
    smoke_ran: bool
    smoke_passed: bool
    committed: bool
    stashed: bool
    progress_appended: bool
    smoke_output: str = ""
    commit_sha: str = ""
    stash_ref: str = ""
    files_touched: list[str] = field(default_factory=list)
    evidence: dict[str, list[str]] = field(default_factory=dict)
    error: str = ""


class SessionCommitGate:
    """Run smoke → commit on green → stash on red. Never discards work."""

    def __init__(
        self,
        *,
        smoke_command: Sequence[str] | None = None,
        smoke_timeout_s: int = 120,
    ) -> None:
        self._smoke_cmd_override = list(smoke_command) if smoke_command else None
        self._smoke_timeout_s = int(smoke_timeout_s)

    # ------------------------------------------------------------------ #
    # Smoke
    # ------------------------------------------------------------------ #

    def _resolved_smoke(self, root: Path) -> list[str] | None:
        if self._smoke_cmd_override is not None:
            return list(self._smoke_cmd_override)
        candidate = root / PROJECT_DIR_NAME / SMOKE_SCRIPT_NAME
        if candidate.is_file():
            return ["bash", str(candidate)]
        return None

    def _run_smoke(self, root: Path) -> tuple[bool, str, bool]:
        cmd = self._resolved_smoke(root)
        if cmd is None:
            return True, "", False
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
                timeout=self._smoke_timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            output = (exc.stdout or "") + (exc.stderr or "")
            return False, f"smoke timed out after {self._smoke_timeout_s}s\n{output}", True
        except FileNotFoundError as exc:
            return False, f"smoke command not found: {exc}", True
        output = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode == 0, output, True

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def finalize(
        self,
        root: Path,
        *,
        summary: str,
        trace_ids: Sequence[str] | None = None,
        session_ids: Sequence[str] | None = None,
        quality_run_ids: Sequence[str] | None = None,
        replay_case_ids: Sequence[str] | None = None,
        verification_commands: Sequence[str] | None = None,
    ) -> GateResult:
        """Run smoke → commit on green → stash on red.

        ``summary`` is a short, human-readable description of what the session
        worked on; it lands in the commit message and progress entry.

        Both paths aim to leave the working tree clean: on green the progress
        entry is included in the work commit; on red the work is stashed first,
        then the progress entry is committed on its own as a session log.
        """
        root = Path(root).resolve()
        evidence = _evidence_payload(
            trace_ids=trace_ids,
            session_ids=session_ids,
            quality_run_ids=quality_run_ids,
            replay_case_ids=replay_case_ids,
            verification_commands=verification_commands,
        )

        smoke_ok, smoke_output, smoke_ran = self._run_smoke(root)
        touched = _changed_files(root)

        if not smoke_ok:
            stash_ref = ""
            if touched:
                stash_ref = _git_stash(root, summary)
            # After stashing, the tree is clean; the progress entry below is
            # the only modification, and we commit it as a session-failure log.
            progress_path = self._append_progress(
                root,
                summary=summary,
                status="red",
                smoke_output=smoke_output,
                touched=touched,
                stash_ref=stash_ref,
                evidence=evidence,
            )
            _git_commit(root, [str(progress_path)], f"session-failed: {summary}")
            return GateResult(
                ok=False,
                smoke_ran=smoke_ran,
                smoke_passed=False,
                committed=False,
                stashed=bool(stash_ref),
                progress_appended=True,
                smoke_output=smoke_output,
                stash_ref=stash_ref,
                files_touched=touched,
                evidence=evidence,
                error="smoke failed",
            )

        # Green path: write the progress entry FIRST so it lands in the same
        # commit as the work — leaves a clean tree afterwards.
        progress_path = self._append_progress(
            root,
            summary=summary,
            status="green",
            smoke_output=smoke_output,
            touched=touched,
            commit_sha="",
            evidence=evidence,
        )
        committed = False
        commit_sha = ""
        commit_files = list(touched)
        progress_rel = str(progress_path.relative_to(root))
        if progress_rel not in commit_files:
            commit_files.append(progress_rel)
        if commit_files:
            committed, commit_sha = _git_commit(root, commit_files, summary)

        return GateResult(
            ok=True,
            smoke_ran=smoke_ran,
            smoke_passed=smoke_ok,
            committed=committed,
            stashed=False,
            progress_appended=True,
            smoke_output=smoke_output,
            commit_sha=commit_sha,
            files_touched=touched,
            evidence=evidence,
        )

    # ------------------------------------------------------------------ #
    # Progress writer
    # ------------------------------------------------------------------ #

    def _append_progress(
        self,
        root: Path,
        *,
        summary: str,
        status: str,
        smoke_output: str,
        touched: list[str],
        commit_sha: str = "",
        stash_ref: str = "",
        evidence: dict[str, list[str]] | None = None,
    ) -> Path:
        progress = root / PROJECT_DIR_NAME / PROGRESS_FILE_NAME
        progress.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        emoji = {"green": "[ok]", "red": "[fail]"}.get(status, "[?]")
        lines = [
            "",
            f"## {ts} {emoji} {summary or '(no summary)'}",
            f"- status: {status}",
            f"- files: {', '.join(touched) if touched else '(none)'}",
        ]
        if commit_sha:
            lines.append(f"- commit: {commit_sha}")
        if stash_ref:
            lines.append(f"- stash: {stash_ref}")
        evidence = evidence or {}
        if evidence:
            lines.append("- evidence:")
            for key, values in evidence.items():
                if values:
                    lines.append(f"  - {key}: {', '.join(values)}")
        if smoke_output.strip():
            tail = "\n".join(smoke_output.strip().splitlines()[-10:])
            lines.append("- smoke tail:")
            lines.append("```")
            lines.append(tail)
            lines.append("```")
        lines.append("")
        with open(progress, "a", encoding="utf-8") as f:
            f.write("\n".join(lines))
        return progress


# ---------------------------------------------------------------------------
# Git plumbing (kept private to this module)
# ---------------------------------------------------------------------------


def _git_run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=False)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _changed_files(root: Path) -> list[str]:
    """Return paths the working tree has changed (modified, added, deleted, untracked)."""
    rc, out = _git_run(["git", "status", "--porcelain"], cwd=root)
    if rc != 0:
        return []
    paths: list[str] = []
    for raw in out.splitlines():
        if not raw.strip():
            continue
        # `git status --porcelain` lines look like "?? path" or " M path"
        # or "R  oldpath -> newpath". Take the right-hand side after " -> "
        # if present, otherwise everything past the 3-char status prefix.
        body = raw[3:] if len(raw) > 3 else raw
        if " -> " in body:
            body = body.split(" -> ", 1)[1]
        paths.append(body.strip().strip('"'))
    return paths


def _clean_values(values: Sequence[str] | None) -> list[str]:
    return [str(value).strip() for value in values or [] if str(value).strip()]


def _evidence_payload(
    *,
    trace_ids: Sequence[str] | None = None,
    session_ids: Sequence[str] | None = None,
    quality_run_ids: Sequence[str] | None = None,
    replay_case_ids: Sequence[str] | None = None,
    verification_commands: Sequence[str] | None = None,
) -> dict[str, list[str]]:
    rows = {
        "trace_ids": _clean_values(trace_ids),
        "session_ids": _clean_values(session_ids),
        "quality_run_ids": _clean_values(quality_run_ids),
        "replay_case_ids": _clean_values(replay_case_ids),
        "verification_commands": _clean_values(verification_commands),
    }
    return {key: values for key, values in rows.items() if values}


def _git_commit(root: Path, files: list[str], summary: str) -> tuple[bool, str]:
    if not files:
        return False, ""
    rc, _ = _git_run(["git", "add", "--", *files], cwd=root)
    if rc != 0:
        return False, ""
    msg = f"session: {summary or 'project-mode session commit'}"
    rc, _ = _git_run(["git", "commit", "-q", "-m", msg], cwd=root)
    if rc != 0:
        return False, ""
    rc, sha = _git_run(["git", "rev-parse", "--short", "HEAD"], cwd=root)
    return True, (sha if rc == 0 else "")


def _git_stash(root: Path, summary: str) -> str:
    """Stash the current working tree non-destructively. Returns the stash ref or ''."""
    label = f"session-fail: {summary or 'project-mode session'}"
    rc, _ = _git_run(["git", "stash", "push", "-u", "-m", label], cwd=root)
    if rc != 0:
        return ""
    rc, out = _git_run(["git", "stash", "list"], cwd=root)
    if rc != 0 or not out:
        return ""
    # First line is the most recent stash, e.g. "stash@{0}: On main: …"
    first = out.splitlines()[0]
    return first.split(":", 1)[0].strip()

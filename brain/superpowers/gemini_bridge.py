"""Bridge to the `gemini` CLI (Google Gemini CLI) binary.

Wraps the non-interactive one-shot mode so SecondBrain can delegate tasks to
Gemini with vault context automatically injected.

Non-interactive usage:
    gemini "prompt"                             # one-shot
    gemini "prompt" --model gemini-2.0-flash
    gemini "prompt" --output-format json
    gemini "prompt" --include-directories <dir>
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from brain.superpowers.claude_bridge import (
    BridgeResult,
    _MAX_CONTEXT_CHARS,
    _normalize_cli_path,
    _resolve_target_path,
)

_GEMINI_BINARY = "gemini"
_GEMINI_AUTH_ENV_VARS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GEMINI_BASE_URL",
)
_GEMINI_KEEP_AUTH_ENV = "SB_GEMINI_PRESERVE_AUTH_ENV"


def _bridge_env() -> dict[str, str]:
    """Build a subprocess env for the Gemini bridge.

    Strip provider API key env vars by default so the local Gemini CLI session
    auth is used instead of any hosted keys loaded by SecondBrain.
    """
    env = dict(os.environ)
    if env.get(_GEMINI_KEEP_AUTH_ENV, "").strip().lower() in {"1", "true", "yes", "on"}:
        return env
    for key in _GEMINI_AUTH_ENV_VARS:
        env.pop(key, None)
    return env


class GeminiBridge:
    """Thin subprocess wrapper around the Google `gemini` CLI binary.

    The bridge prepends a ``<context>`` block to every prompt so Gemini has
    full SecondBrain vault domain awareness.

    Example::

        bridge = GeminiBridge()
        if bridge.available():
            result = bridge.run("explain the open loops", context_preamble=ctx)
            print(result.stdout)
    """

    def __init__(self, binary: str = _GEMINI_BINARY) -> None:
        self._binary = binary

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def available(self) -> bool:
        """Return True if the `gemini` binary is on PATH."""
        return shutil.which(self._binary) is not None

    def version(self) -> str:
        """Return the gemini binary version string (empty on failure)."""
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
        timeout: int = 300,
    ) -> BridgeResult:
        """Run ``gemini PROMPT`` in non-interactive one-shot mode.

        Args:
            task: Natural-language task or question.
            context_preamble: Vault context to inject before the task.
            model: Optional model override (e.g. ``gemini-2.0-flash``).
            cwd: Optional working directory.
            add_dirs: Extra directories exposed via ``--include-directories``.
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
                    f"`{self._binary}` binary not found. "
                    "Install with: npm install -g @google/gemini-cli"
                ),
                returncode=127,
            )

        preamble = context_preamble[:_MAX_CONTEXT_CHARS] if context_preamble else ""
        combined = self._build_prompt(task, preamble)

        cmd = [self._binary]
        if model:
            cmd += ["--model", model]
        if add_dirs:
            dirs_csv = ",".join(_normalize_cli_path(d) for d in add_dirs)
            cmd += ["--include-directories", dirs_csv]
        cmd.append(combined)

        return self._exec(
            cmd,
            context_chars=len(preamble),
            timeout=timeout,
            cwd=_normalize_cli_path(cwd) if cwd is not None else None,
        )

    def review(
        self,
        path: str | Path,
        context_preamble: str = "",
        model: Optional[str] = None,
        cwd: str | Path | None = None,
        add_dirs: Optional[list[str | Path]] = None,
        timeout: int = 180,
    ) -> BridgeResult:
        """Ask Gemini to review a file or directory with SecondBrain context."""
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
            timeout=timeout,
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
            stdout = proc.stdout or ""
            if proc.returncode != 0 and not stderr:
                stderr = (
                    stdout.strip()
                    or f"{self._binary} exited with code {proc.returncode} without output"
                )
            return BridgeResult(
                ok=proc.returncode == 0,
                stdout=stdout,
                stderr=stderr,
                returncode=proc.returncode,
                context_chars=context_chars,
            )
        except subprocess.TimeoutExpired:
            return BridgeResult(
                ok=False,
                stdout="",
                stderr=f"gemini timed out after {timeout}s",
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
        if not context_preamble:
            return task
        return f"<context>\n{context_preamble}\n</context>\n\n{task}"

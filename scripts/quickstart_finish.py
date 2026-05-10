#!/usr/bin/env python
"""End-of-quickstart verification + success banner.

Runs after the rest of `make quickstart` succeeds. Re-verifies the demo path
end-to-end (offline context index has rows; ReActAgent works under the
LocalEchoProvider) and prints a concise "what you have, what to do next" banner.
Exits non-zero if any verification fails so users see red instead of silent
confusion.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _verify_context_index() -> tuple[int, dict[str, int]]:
    from brain.cli.context import run_context_index

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        payload = run_context_index(json_out=False)
    count = int(payload.get("count", 0))
    layers = {str(k): int(v) for k, v in dict(payload.get("layers", {})).items()}
    return count, layers


def _verify_react_demo() -> tuple[bool, int]:
    from brain.patterns import ReActAgent
    from brain.providers import LocalEchoProvider

    def knowledge_lookup(query: str) -> str:
        return "RAG combines retrieval and generation."

    agent = ReActAgent(
        tools={"knowledge_lookup": knowledge_lookup},
        provider=LocalEchoProvider(),
        max_steps=4,
    )
    result = agent.run("Look up RAG and report.")
    return bool(result.ok), int(result.iterations)


def _banner(*, indexed: int, qa_ok: bool, react_ok: bool, react_steps: int) -> str:
    config = os.environ.get("SB_CONFIG", str(REPO_ROOT / ".secondbrain/config/config.yaml"))
    state = os.environ.get("SB_STATE_DIR", str(REPO_ROOT / ".secondbrain/state"))
    vault = os.environ.get("SB_VAULT_DIR", str(REPO_ROOT / ".secondbrain/demo_vault"))
    bar = "=" * 60
    qa_label = "OK (citation-first, no provider key)" if qa_ok else "FAILED"
    step_word = "step" if react_steps == 1 else "steps"
    react_label = f"OK (LocalEchoProvider, {react_steps} {step_word})" if react_ok else "FAILED"
    return "\n".join(
        [
            "",
            bar,
            "  SecondBrain quickstart complete",
            bar,
            "",
            f"  Config:        {config}",
            f"  State:         {state}",
            f"  Demo vault:    {vault}",
            f"  Indexed rows:  {indexed}",
            f"  Demo Q&A:      {qa_label}",
            f"  ReAct demo:    {react_label}",
            "",
            "  Next steps:",
            '    1) sb ask "What is blocking the Orion release?" --no-synthesize',
            '    2) sb pack "Summarize the Orion launch state"',
            (
                '    3) sb onboard --vault "$PWD/vault" --approval-mode safe '
                "--skip-knowledge --skip-index"
            ),
            "    4) docs/getting-started/index.md      # user path",
            "    5) docs/contributor/quickstart.md     # contributor path",
            "",
            "  Stuck? sb doctor   |   make help   |   docs/INDEX.md",
            bar,
            "",
        ]
    )


def main() -> int:
    failures: list[str] = []

    indexed = 0
    qa_ok = False
    try:
        indexed, _layers = _verify_context_index()
        qa_ok = indexed > 0
        if not qa_ok:
            failures.append("offline context index has 0 rows after demo-knowledge")
    except Exception as exc:  # pragma: no cover - surfaced to user
        failures.append(f"context index check raised: {exc}")

    react_ok = False
    react_steps = 0
    try:
        react_ok, react_steps = _verify_react_demo()
        if not react_ok:
            failures.append("ReActAgent demo did not return ok=True")
    except Exception as exc:  # pragma: no cover - surfaced to user
        failures.append(f"ReActAgent demo raised: {exc}")

    print(_banner(indexed=indexed, qa_ok=qa_ok, react_ok=react_ok, react_steps=react_steps))

    if failures:
        print("Quickstart verification FAILED:", file=sys.stderr)
        for item in failures:
            print(f"  - {item}", file=sys.stderr)
        print(
            "Run `sb doctor`, then re-read docs/getting-started/index.md "
            "and docs/contributor/quickstart.md.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

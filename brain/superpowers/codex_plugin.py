"""Prompts used by the ``sb codex`` plugin-style sub-commands.

These keep the prompt text out of the CLI module so tests can assert on the
contract without parsing Typer wiring.
"""

from __future__ import annotations

from pathlib import Path

ADVERSARIAL_SYSTEM = (
    "You are Codex running an ADVERSARIAL DESIGN REVIEW for SecondBrain.\n"
    "Be deliberately critical. Your job is not to be polite — your job is to\n"
    "find the failure modes the author missed. Cover:\n"
    "  1. Architecture flaws: hidden coupling, leaky abstractions, layering violations.\n"
    "  2. Invariants and contracts: what silently breaks if a caller violates the assumed shape?\n"
    "  3. Concurrency and ordering: race conditions, lost updates, retry storms.\n"
    "  4. Failure handling: swallowed errors, partial writes, missing rollback paths.\n"
    "  5. Scalability: what breaks at 10x, 100x, 1000x current load?\n"
    "  6. Security and trust boundaries: input validation, authz, secret handling.\n"
    "  7. Testability: branches with no observable assertion.\n"
    "Return a structured critique. End with the single highest-leverage change to make first.\n"
)

RESCUE_SYSTEM = (
    "You are Codex running as a RESCUE agent for SecondBrain.\n"
    "Claude tried to fix this and is stuck or unsure. Your job is to take the\n"
    "bug description below and make the minimal, surgical change that fixes it.\n"
    "Rules:\n"
    "  - Read the failing code before editing.\n"
    "  - Reproduce the failure if possible (run the relevant test or repro command).\n"
    "  - Make the smallest diff that fixes the root cause — no opportunistic cleanup.\n"
    "  - If you cannot reproduce, say so plainly and stop; do not guess.\n"
    "  - After the fix, run the relevant tests and report pass/fail.\n"
)


def build_adversarial_task(path_or_topic: str) -> str:
    """Build the adversarial-review user message.

    ``path_or_topic`` may be a filesystem path *or* a free-form architectural
    topic ("our retry strategy", "the agent runtime"). When the string resolves
    to an existing path we ground the prompt in that path; otherwise we treat
    it as a topic.
    """
    resolved = Path(path_or_topic).expanduser()
    if resolved.exists():
        target = f"the code at {resolved.resolve()}"
    else:
        target = f"the design/architecture topic: {path_or_topic!r}"
    return f"{ADVERSARIAL_SYSTEM}\nTarget: {target}.\nProduce the adversarial review now."


def build_rescue_task(path: str, bug: str, *, repro: str | None = None) -> str:
    """Build the rescue task message.

    ``bug`` is the human description of what's broken. ``repro`` is an optional
    command the rescue agent should run first to reproduce the failure.
    """
    resolved = Path(path).expanduser()
    head = f"Target path: {resolved.resolve() if resolved.exists() else resolved}"
    repro_line = f"Reproduction command (run this first): {repro}\n" if repro else ""
    return (
        f"{RESCUE_SYSTEM}\n"
        f"{head}\n"
        f"{repro_line}"
        f"Bug description:\n{bug.strip()}\n\n"
        "Now investigate, fix, and verify."
    )


__all__ = [
    "ADVERSARIAL_SYSTEM",
    "RESCUE_SYSTEM",
    "build_adversarial_task",
    "build_rescue_task",
]

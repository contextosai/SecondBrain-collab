"""Artifact executor — turn an outcome card into a finished, usable draft.

This is the step that makes the factory *produce*, not just prioritise. Given a
scored :class:`Outcome`, it drafts the right artifact for the category (a
finished email, a LinkedIn post, a decision memo, an essay outline, …),
**grounded in the outcome's own evidence and the cited source text** so the
draft cannot invent facts, names, dates, or metrics.

The LLM call is injected as ``generate_fn(system, user) -> str`` so the prompt
construction (the part with real logic) is testable without a provider, and the
CLI can wire any configured provider behind it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from brain.outcomes.schemas import Artifact, Outcome, OutcomeCategory

GenerateFn = Callable[[str, str], str]

# Which artifact each category should produce, and the kind label we stamp.
_KIND_BY_CATEGORY: dict[OutcomeCategory, str] = {
    "follow_up": "email",
    "decision_memo": "decision_memo",
    "distribution": "linkedin_post",
    "canonical_artifact": "essay_outline",
    "repo_improvement": "readme_section",
    "meeting_brief": "meeting_brief",
    "synthesis": "synthesis",
    "diagnosis": "action_plan",
}

# Category-specific shape instructions appended to the user prompt.
_KIND_INSTRUCTIONS: dict[str, str] = {
    "email": (
        "Refine the cover email's wording only. NEVER invent recipient names or "
        "email addresses — preserve every [bracketed] placeholder exactly as it "
        "appears in the source; do not fill them with example or guessed values. "
        "Output a Subject line and a tight body — nothing else."
    ),
    "decision_memo": (
        "Write a one-page decision memo with these sections: **Context**, "
        "**Options** (2-3, each with a one-line trade-off), **Recommendation**, "
        "**Reversibility** (one-way vs two-way door), **The ask**."
    ),
    "linkedin_post": (
        "Write ONE LinkedIn post (120-220 words): a sharp first-line hook, one "
        "concrete insight or story, a light CTA pointing to contextosai.com. "
        "Max 3 hashtags. No 'I'm excited to announce' clichés."
    ),
    "essay_outline": (
        "Write a tight outline for one canonical essay/spec: a working title, "
        "then 5-8 section headers, each with a one-line statement of what it "
        "establishes. End with the single sentence the piece should make land."
    ),
    "readme_section": (
        "Write a README section in clean markdown: a heading, 2-4 sentences of "
        "positioning, and a short bulleted 'what it does' list."
    ),
    "meeting_brief": (
        "Write a prep pack: **Objective**, **Attendees & what each wants**, "
        "**Desired decision**, **Talking points** (3-5), **Likely objections**, "
        "**Questions to ask**, **Post-meeting follow-up** (a 2-line draft)."
    ),
    "synthesis": (
        "Synthesise the cited material into a structured note: a one-sentence "
        "thesis, 3-6 key points (each with which source supports it), and the "
        "open questions that remain."
    ),
    "action_plan": (
        "Write a concrete action plan: **Problem**, **Root cause**, **Steps** "
        "(3-5, each with an owner), **Done when**."
    ),
}

_SYSTEM = (
    "You are SecondBrain's artifact executor for the operator. Turn the outcome "
    "into a finished, ready-to-use {kind}. Ground every claim strictly in the "
    "EVIDENCE and SOURCE below — never invent names, email addresses, dates, "
    "numbers, or commitments. If a value is not present in the source, keep the "
    "original [bracketed] placeholder verbatim rather than guessing. Write in a "
    "crisp, senior-operator voice. Output ONLY the artifact, with no preamble, "
    "explanation, or sign-off about what you did."
)


def kind_for(outcome: Outcome) -> str:
    return _KIND_BY_CATEGORY.get(outcome.category, "note")


def build_prompt(outcome: Outcome, *, source_excerpt: str = "") -> tuple[str, str]:
    """Deterministically build (system, user) prompts for *outcome*."""
    kind = kind_for(outcome)
    system = _SYSTEM.format(kind=kind.replace("_", " "))

    evidence_lines = "\n".join(f"- {e.ref}: {e.detail}" for e in outcome.evidence) or "(none)"
    existing = ""
    if outcome.artifacts:
        existing = (
            "\n\nEXISTING DRAFT (improve, don't discard):\n" + outcome.artifacts[0].body.strip()
        )
    source_block = (
        f"\n\nSOURCE (verbatim, for grounding):\n{source_excerpt.strip()}"
        if source_excerpt.strip()
        else ""
    )
    instruction = _KIND_INSTRUCTIONS.get(kind, "Produce a clear, usable artifact.")

    user = (
        f"OUTCOME: {outcome.title}\n"
        f"WHY NOW: {outcome.why_now}\n"
        f"SUGGESTED ACTION: {outcome.suggested_action}\n\n"
        f"EVIDENCE:\n{evidence_lines}"
        f"{existing}{source_block}\n\n"
        f"TASK: {instruction}"
    )
    return system, user


def load_source_excerpt(outcome: Outcome, vault_dir: str | Path, *, max_chars: int = 4000) -> str:
    """Pull text from the first evidence ref that resolves to a real file.

    Grounding the draft in the actual source is what keeps the executor from
    confabulating. Returns "" when no ref resolves (the prompt still works).
    """
    vault_dir = Path(vault_dir)
    for ev in outcome.evidence:
        ref = ev.ref
        if ":" in ref and not ref.startswith(("/", ".")) and "/" not in ref.split(":", 1)[0]:
            continue  # synthetic ref like "operator:stale_commitments"
        for candidate in (Path(ref), vault_dir / ref, vault_dir / ref.removeprefix("vault/")):
            try:
                if candidate.is_file():
                    return candidate.read_text(encoding="utf-8", errors="ignore")[:max_chars]
            except OSError:
                continue
    return ""


def draft_artifact(
    outcome: Outcome, *, generate_fn: GenerateFn, source_excerpt: str = ""
) -> Artifact:
    """Produce a finished artifact for *outcome* using the injected LLM call."""
    system, user = build_prompt(outcome, source_excerpt=source_excerpt)
    body = (generate_fn(system, user) or "").strip()
    kind = kind_for(outcome)
    return Artifact(
        kind=f"draft:{kind}",
        title=f"Drafted {kind.replace('_', ' ')} — {outcome.title}",
        body=body,
    )

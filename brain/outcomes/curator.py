"""Outcome curator — turn a single outcome card into a *reasoned, ready move*.

The board (`sb aha`) ranks. The executor (`sb outcome draft`) drafts. The
curator combines and *grounds* both: for a mail outcome it pulls the full
Outlook thread, builds an enriched prompt, drafts the reply against the actual
bodies, then runs a deterministic verifier that flags fabricated recipients,
dropped placeholders, refusals, and empty drafts. The result is one card →
"here's what to send, here's why it's safe, here's the next step."

The LLM call and thread fetch are injected (``generate_fn``, ``fetch_thread_fn``)
so the curator is testable without a provider or Graph.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from brain.outcomes import executor
from brain.outcomes.ledger import OutcomeLedger
from brain.outcomes.schemas import Artifact, Outcome

GenerateFn = Callable[[str, str], str]
FetchThreadFn = Callable[[str], list[dict[str, Any]]]

# Phrases that mean the model refused/punted — never acceptable in a draft.
_REFUSAL_MARKERS = (
    "as an ai",
    "i cannot",
    "i'm sorry, but i cannot",
    "i apologize, but",
    "i am not able to",
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PLACEHOLDER_RE = re.compile(r"\[([a-z][a-z0-9 _\-/]{2,60})\]", re.IGNORECASE)
_EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net")


@dataclass(slots=True)
class Issue:
    severity: Literal["error", "warn", "info"]
    message: str


@dataclass(slots=True)
class CuratedResponse:
    outcome: Outcome
    thread_summary: str  # markdown thread excerpt (or "" for non-mail outcomes)
    draft: Artifact
    issues: list[Issue] = field(default_factory=list)
    next_step: str = ""

    @property
    def has_errors(self) -> bool:
        return any(i.severity == "error" for i in self.issues)


# ---------------------------------------------------------------------------


def format_thread(messages: list[dict[str, Any]]) -> str:
    """Render a thread as a readable markdown block for prompt + display."""
    if not messages:
        return ""
    lines = [f"## Thread context — {len(messages)} message(s), oldest first", ""]
    for i, m in enumerate(messages, 1):
        from_name = m.get("from_name") or m.get("from_addr") or "?"
        from_addr = m.get("from_addr") or ""
        recv = m.get("received", "")
        subj = m.get("subject", "")
        lines.append(f"### [{i}] {recv} — {from_name} <{from_addr}>")
        if subj:
            lines.append(f"_subject_: {subj}")
        body = (m.get("body") or "").strip()
        if body:
            lines.append("")
            lines.append(body[:800] + ("…" if len(body) > 800 else ""))
        lines.append("")
    return "\n".join(lines)


def _is_placeholder(addr: str) -> bool:
    return any(d in addr.lower() for d in _EXAMPLE_DOMAINS)


def verify(
    draft: Artifact,
    *,
    outcome: Outcome,
    source_text: str = "",
    thread: list[dict[str, Any]] | None = None,
) -> list[Issue]:
    """Deterministic safety/quality checks on a generated draft.

    Catches the failure modes that matter for a send-ready artifact:
    fabricated email addresses (the worst), refusal text, empty drafts, and
    silently-dropped placeholders.
    """
    issues: list[Issue] = []
    body = draft.body or ""

    if len(body.strip()) < 40:
        issues.append(Issue("error", "draft is empty or trivially short"))
        return issues  # nothing else worth checking

    lowered = body.lower()
    if any(marker in lowered for marker in _REFUSAL_MARKERS):
        issues.append(Issue("error", "draft contains refusal/AI-disclaimer language"))

    if draft.kind.endswith(":email"):
        draft_emails = {e.lower() for e in _EMAIL_RE.findall(body)}
        known_emails: set[str] = set()
        for m in thread or []:
            if m.get("from_addr"):
                known_emails.add(str(m["from_addr"]).lower())
        # Recipients already in evidence (e.g. "From X <a@b>") count as known.
        for ev in outcome.evidence:
            for e in _EMAIL_RE.findall(ev.detail or ""):
                known_emails.add(e.lower())
        for e in _EMAIL_RE.findall(source_text or ""):
            known_emails.add(e.lower())
        fabricated = sorted(
            e for e in draft_emails if e not in known_emails and not _is_placeholder(e)
        )
        if fabricated:
            issues.append(
                Issue(
                    "error",
                    "draft contains email address(es) not present in the source: "
                    + ", ".join(fabricated),
                )
            )

    # Placeholders dropped without being replaced by a real value.
    source_phs = {p.lower() for p in _PLACEHOLDER_RE.findall(source_text or "")}
    if source_phs:
        kept = {p.lower() for p in _PLACEHOLDER_RE.findall(body)}
        missing = source_phs - kept
        # If the draft has no concrete recipient line at all, dropping the
        # placeholder is silently losing information.
        has_concrete_recipient = bool(
            re.search(r"^\s*(?:to|cc|hi|hello|dear)\b[^\n]*\S", body, re.IGNORECASE | re.MULTILINE)
        )
        if missing and not has_concrete_recipient:
            issues.append(
                Issue(
                    "warn",
                    "source placeholder(s) dropped without replacement: "
                    + ", ".join(sorted(missing)),
                )
            )
    return issues


def _next_step(outcome: Outcome, issues: list[Issue]) -> str:
    if any(i.severity == "error" for i in issues):
        return "Fix the verification errors above before sending."
    return f"Review the draft, then: sb outcome ship {outcome.outcome_id}"


def curate(
    outcome_id: str,
    *,
    ledger: OutcomeLedger,
    vault_dir: str,
    generate_fn: GenerateFn,
    fetch_thread_fn: FetchThreadFn | None = None,
) -> CuratedResponse:
    """Build a fully reasoned response for one outcome.

    For mail outcomes (``source_key`` starts with ``mail:``) the curator fetches
    the conversation via ``fetch_thread_fn`` (when provided) and grounds the
    draft in the actual thread bodies — the difference between "polished
    template" and "the right reply to the right thread".
    """
    o = ledger.get(outcome_id)
    if o is None:
        raise KeyError(outcome_id)

    thread: list[dict[str, Any]] = []
    if fetch_thread_fn is not None and o.source_key.startswith("mail:"):
        cid = o.source_key.split(":", 1)[1]
        try:
            thread = fetch_thread_fn(cid) or []
        except Exception:
            thread = []  # degrade — verifier will see no thread but still runs

    thread_text = format_thread(thread)
    # Prefer thread bodies as the grounding excerpt; fall back to a vault file.
    source_text = thread_text or executor.load_source_excerpt(o, vault_dir)
    draft = executor.draft_artifact(o, generate_fn=generate_fn, source_excerpt=source_text)
    issues = verify(draft, outcome=o, source_text=source_text, thread=thread)
    return CuratedResponse(
        outcome=o,
        thread_summary=thread_text,
        draft=draft,
        issues=issues,
        next_step=_next_step(o, issues),
    )


def render(response: CuratedResponse) -> str:
    """Format a CuratedResponse as readable markdown for the CLI / agent."""
    o = response.outcome
    parts = [
        f"# Curated outcome — {o.title}",
        f"*score {o.score} · {o.category} · id {o.outcome_id}*",
        "",
        f"**Why now:** {o.why_now}",
        "",
    ]
    if response.thread_summary:
        parts.append(response.thread_summary)
        parts.append("")
    parts.append(f"## Draft — {response.draft.kind}")
    parts.append("")
    parts.append(response.draft.body.strip() or "(empty draft)")
    parts.append("")
    if response.issues:
        parts.append("## Verification")
        for issue in response.issues:
            badge = {"error": "❌", "warn": "⚠️ ", "info": "·"}[issue.severity]
            parts.append(f"- {badge} **{issue.severity}** — {issue.message}")
        parts.append("")
    else:
        parts.append("## Verification\n- ✅ no issues detected\n")
    parts.append(f"**Next:** {response.next_step}")
    return "\n".join(parts)

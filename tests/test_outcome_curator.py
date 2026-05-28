"""Tests for the outcome curator + verifier.

The verifier is the safety net that catches what almost shipped the wrong
recipient last time — these are intent tests, not just execution tests.
"""

from __future__ import annotations

from pathlib import Path

from brain.outcomes import curator
from brain.outcomes.ledger import OutcomeLedger
from brain.outcomes.schemas import Artifact, Evidence, Outcome, ScoreComponents


def _mail_outcome(
    conv: str = "abc", evidence_email: str | None = None, title: str = "Re: AI pilot review"
) -> Outcome:
    ev = [
        Evidence(ref="outlook", detail=f"From Casey Lee <{evidence_email or 'CL@example.com'}>")
    ]
    return Outcome(
        title=f"Reply/handle: {title}",
        category="follow_up",
        why_now="live thread",
        suggested_action="reply",
        next_step="ship",
        source_key=f"mail:{conv}",
        evidence=ev,
        scores=ScoreComponents(strategic_value=4, time_sensitivity=3),
    )


# --- verifier --------------------------------------------------------------


def test_verify_flags_fabricated_recipient_emails() -> None:
    o = _mail_outcome()
    draft = Artifact(
        kind="draft:email",
        title="x",
        body=(
            "Subject: Re: AI pilot review\n"
            "To: alex.stone@example.org, jordan.park@acme.test\n\n"
            "Thanks for the note — agree on the framing. Let's set up time.\n"
            "Best,\nOperator"
        ),
    )
    thread = [{"from_addr": "CL@example.com", "from_name": "Casey Lee", "body": "thoughts?"}]
    issues = curator.verify(draft, outcome=o, source_text="", thread=thread)
    msgs = " | ".join(i.message for i in issues)
    assert any(i.severity == "error" for i in issues)
    # The example.com placeholder address is allowed; the made-up real one isn't.
    assert "jordan.park@acme.test" in msgs
    assert "alex.stone@example.org" not in msgs


def test_verify_passes_when_only_known_addresses_used() -> None:
    o = _mail_outcome()
    draft = Artifact(
        kind="draft:email",
        title="x",
        body=(
            "Subject: Re: AI pilot review\n"
            "To: Casey Lee <CL@example.com>\n\n"
            "Agreed — let me come back with two concrete pilots by Friday.\n"
            "Best,\nOperator"
        ),
    )
    thread = [{"from_addr": "CL@example.com", "from_name": "Casey Lee", "body": "..."}]
    assert curator.verify(draft, outcome=o, source_text="", thread=thread) == []


def test_verify_flags_refusal_and_empty() -> None:
    o = _mail_outcome()
    refusal = Artifact(
        kind="draft:email",
        title="x",
        body="As an AI, I cannot draft this email without more information.",
    )
    empty = Artifact(kind="draft:email", title="x", body="ok")
    assert any(
        i.severity == "error" and "refusal" in i.message for i in curator.verify(refusal, outcome=o)
    )
    assert any(i.severity == "error" for i in curator.verify(empty, outcome=o))


def test_verify_warns_on_dropped_placeholders() -> None:
    o = Outcome(
        title="Send kickoff",
        category="follow_up",
        why_now="",
        suggested_action="",
        next_step="",
        source_key="follow_up:k.md",
    )
    source = "To: [partner exec sponsor], [partner solutions architect]\nSubject: Kickoff"
    draft = Artifact(
        kind="draft:email",
        title="x",
        body="Subject: Kickoff\n\nTeam, here are the dates — please confirm. Best,\nOperator",
    )
    issues = curator.verify(draft, outcome=o, source_text=source, thread=None)
    assert any(i.severity == "warn" and "placeholder" in i.message.lower() for i in issues)


# --- curate (end-to-end with injected deps, hermetic) ----------------------


def test_curate_grounds_in_thread_and_returns_safe_draft(tmp_path: Path) -> None:
    ledger = OutcomeLedger(":memory:")
    o = _mail_outcome(conv="conv1")
    ledger.upsert(o)

    thread = [
        {
            "subject": "AI pilot review",
            "from_addr": "alice@example.com",
            "from_name": "Alice",
            "received": "2026-05-25T09:00:00",
            "body": "Found this interesting article on agentic systems.",
        },
        {
            "subject": "Re: AI pilot review",
            "from_addr": "CL@example.com",
            "from_name": "Casey Lee",
            "received": "2026-05-26T12:08:00",
            "body": "Worth discussing in Monday's review. Your thoughts?",
        },
    ]

    captured: dict = {}

    def fake_gen(system: str, user: str) -> str:
        captured["user"] = user
        # Reply that stays within known recipients ⇒ verifier passes.
        return (
            "Subject: Re: AI pilot review\n"
            "To: Casey Lee <CL@example.com>\n\n"
            "Agreed it's worth a Monday slot — I'll bring two concrete pilot bets.\n"
            "Best,\nOperator"
        )

    resp = curator.curate(
        o.outcome_id,
        ledger=ledger,
        vault_dir=str(tmp_path),
        generate_fn=fake_gen,
        fetch_thread_fn=lambda cid: thread,
    )
    assert resp.thread_summary  # thread was rendered for the prompt
    assert "Casey Lee" in captured["user"]  # thread bodies reached the LLM
    assert resp.issues == []
    assert "ship" in resp.next_step
    assert "CL@example.com" in resp.draft.body


def test_curate_catches_fabricated_recipient_end_to_end(tmp_path: Path) -> None:
    ledger = OutcomeLedger(":memory:")
    o = _mail_outcome(conv="conv2")
    ledger.upsert(o)

    def fake_gen(system: str, user: str) -> str:
        return (
            "Subject: Re: AI pilot review\n"
            "To: someone.invented@acme.test\n\n"
            "Picking up the thread — let's set up time.\nBest,\nOperator"
        )

    resp = curator.curate(
        o.outcome_id,
        ledger=ledger,
        vault_dir=str(tmp_path),
        generate_fn=fake_gen,
        fetch_thread_fn=lambda cid: [{"from_addr": "CL@example.com", "body": "?"}],
    )
    assert resp.has_errors
    assert "Fix the verification errors" in resp.next_step


def test_curate_works_without_fetch_thread_for_non_mail(tmp_path: Path) -> None:
    ledger = OutcomeLedger(":memory:")
    o = Outcome(
        title="Decision: vector backend",
        category="decision_memo",
        why_now="pending",
        suggested_action="memo",
        next_step="circulate",
        source_key="decision:vec",
    )
    ledger.upsert(o)
    resp = curator.curate(
        o.outcome_id,
        ledger=ledger,
        vault_dir=str(tmp_path),
        generate_fn=lambda s, u: (
            "## Context\nWe need to pick a vector backend.\n## Recommendation\nLanceDB."
        ),
        fetch_thread_fn=None,
    )
    assert resp.thread_summary == ""  # non-mail ⇒ no thread
    assert "vector" in resp.draft.body.lower()
    assert resp.next_step.startswith("Review the draft")

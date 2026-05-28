"""Behavioural tests for the Outcome Factory (brain/outcomes).

These assert *intent*, not just that code runs: a finished-but-unsent
deliverable must out-rank a far-off idea; an overdue date must beat a future
one; the ledger must be idempotent and must never silently reset a status the
human set; weak/stale signals must be dropped.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from brain.outcomes import executor, miner, scorer
from brain.outcomes.daily_brief import build_brief, render_cards
from brain.outcomes.ledger import OutcomeLedger
from brain.outcomes.schemas import Artifact, Evidence, Outcome, ScoreComponents

TODAY = date(2026, 5, 27)


def _write(path: Path, frontmatter: dict, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fm_lines = ["---"]
    for k, v in frontmatter.items():
        fm_lines.append(f"{k}: {v}")
    fm_lines.append("---")
    path.write_text("\n".join(fm_lines) + "\n\n" + body, encoding="utf-8")


@pytest.fixture
def kickoff_vault(tmp_path: Path) -> Path:
    """A vault holding one drafted, unsent kickoff email past its timeline."""
    doc = tmp_path / "01_projects" / "Partnership" / "kickoff.md"
    _write(
        doc,
        {
            "title": "Partnership Kickoff",
            "project": "Partnership",
            "status": "draft",
            "created_at": "2026-05-21",
            "follow_up_age_days": 53,
            "source_meeting": "vault/04_meetings/origin.md",
        },
        "## Cover email — ready to send\n\n"
        "> **To:** [partner]\n"
        "> **Subject:** Kickoff — sessions week of 2026-05-26 / 2026-06-02\n"
        "> Please confirm attendees by Friday.\n\n"
        "Session 1 is the week of 2026-05-26.\n",
    )
    return tmp_path


# --- schema / scorer -------------------------------------------------------


def test_score_composite_subtracts_effort_and_risk() -> None:
    sc = ScoreComponents(
        strategic_value=4,
        reusability=2,
        time_sensitivity=5,
        evidence_strength=3,
        distribution_potential=1,
        execution_effort=1,
        risk=1,
    )
    assert sc.composite == 13.0


def test_overdue_outranks_future() -> None:
    assert scorer.time_sensitivity_score(-1) == 5.0
    assert scorer.time_sensitivity_score(-1) > scorer.time_sensitivity_score(10)


def test_outcome_id_is_stable_per_source_key() -> None:
    a = Outcome(
        title="x",
        category="follow_up",
        why_now="",
        suggested_action="",
        next_step="",
        source_key="follow_up:doc.md",
    )
    b = Outcome(
        title="different",
        category="synthesis",
        why_now="",
        suggested_action="",
        next_step="",
        source_key="follow_up:doc.md",
    )
    assert a.outcome_id == b.outcome_id  # id follows the source, not the title


# --- miner -----------------------------------------------------------------


def test_unsent_deliverable_is_top_outcome(kickoff_vault: Path) -> None:
    outcomes = miner.mine(kickoff_vault, today=TODAY)
    assert outcomes, "expected at least one outcome"
    top = outcomes[0]
    assert top.category == "follow_up"
    assert "unsent" in top.why_now
    assert "53 days old" in top.why_now
    # The ready artifact must be carried so the outcome is act-on-able now.
    assert top.artifacts and top.artifacts[0].kind == "email"
    assert "Subject:" in top.artifacts[0].body
    # Overdue (timeline already started) ⇒ max time-sensitivity.
    assert top.scores.time_sensitivity == 5.0


def test_year_old_draft_is_not_surfaced(tmp_path: Path) -> None:
    _write(
        tmp_path / "00_inbox" / "old_readme.md",
        {"title": "README", "status": "draft", "created_at": "2025-01-01"},
        "## Draft\n\nSome notes dated 2025-01-15.\n",
    )
    assert miner.mine(tmp_path, today=TODAY) == []


def test_duplicate_deliverables_collapse(kickoff_vault: Path) -> None:
    # Same cover email re-ingested as a meeting note ⇒ one card, not two.
    dup = kickoff_vault / "04_meetings" / "kickoff_dup.md"
    _write(
        dup,
        {"title": "Kickoff (meeting copy)", "status": "draft", "created_at": "2026-05-21"},
        "> **To:** [partner]\n"
        "> **Subject:** Kickoff — sessions week of 2026-05-26 / 2026-06-02\n"
        "> Please confirm attendees by Friday.\n\n"
        "Session 1 is the week of 2026-05-26.\n",
    )
    follow_ups = [o for o in miner.mine(kickoff_vault, today=TODAY) if o.category == "follow_up"]
    assert len(follow_ups) == 1


def test_operator_context_filters_fragment_noise() -> None:
    ctx = {
        "stale_commitments": [
            {"title": "Send Q2 platform roadmap to leadership", "days_overdue": 4, "owner": "me"},
            {"title": "[Risk] a show_credentials tool may be needed"},  # PDF fragment
        ]
    }
    outs = miner.mine_from_operator_context(ctx, today=TODAY)
    titles = [o.title for o in outs]
    assert any("Q2 platform roadmap" in t for t in titles)
    assert not any("show_credentials" in t for t in titles)


# --- ledger ----------------------------------------------------------------


def _sample_outcome() -> Outcome:
    return Outcome(
        title="Send the kickoff",
        category="follow_up",
        why_now="unsent",
        suggested_action="send it",
        next_step="ship",
        source_key="follow_up:kickoff.md",
        evidence=[Evidence(ref="kickoff.md", detail="draft")],
        artifacts=[Artifact(kind="email", title="cover", body="Subject: hi")],
        scores=ScoreComponents(strategic_value=4, time_sensitivity=5),
    )


def test_ledger_upsert_is_idempotent() -> None:
    ledger = OutcomeLedger(":memory:")
    ledger.upsert(_sample_outcome())
    ledger.upsert(_sample_outcome())
    assert len(ledger.list(limit=100)) == 1
    stored = ledger.list(limit=1)[0]
    assert len(stored.evidence) == 1  # not duplicated on re-upsert
    assert len(stored.artifacts) == 1


def test_ledger_preserves_human_status_on_remine() -> None:
    ledger = OutcomeLedger(":memory:")
    o = ledger.upsert(_sample_outcome())
    assert ledger.set_status(o.outcome_id, "shipped")
    # A later mining pass re-proposes the same source_key...
    ledger.upsert(_sample_outcome())
    refreshed = ledger.get(o.outcome_id)
    assert refreshed is not None
    assert refreshed.status == "shipped"  # human decision is sticky


def test_set_status_unknown_id_returns_false() -> None:
    ledger = OutcomeLedger(":memory:")
    assert ledger.set_status("out_doesnotexist", "shipped") is False


# --- brief -----------------------------------------------------------------


def test_build_brief_drops_shipped_from_live_board(kickoff_vault: Path) -> None:
    ledger = OutcomeLedger(":memory:")
    cards = build_brief(kickoff_vault, ledger, today=TODAY, top=5)
    assert cards
    ledger.set_status(cards[0].outcome_id, "shipped")
    again = build_brief(kickoff_vault, ledger, today=TODAY, top=5)
    assert all(c.outcome_id != cards[0].outcome_id for c in again)


def test_render_cards_has_required_sections(kickoff_vault: Path) -> None:
    ledger = OutcomeLedger(":memory:")
    cards = build_brief(kickoff_vault, ledger, today=TODAY, top=3)
    text = render_cards(cards, today=TODAY)
    for section in ("Why now:", "Evidence:", "Next:", "Ready artifact"):
        assert section in text


def test_render_cards_empty_is_honest() -> None:
    text = render_cards([], today=TODAY)
    assert "No high-leverage outcomes" in text


# --- live comms (Outlook) --------------------------------------------------


def _mail(**kw) -> dict:
    base = {
        "subject": "Hi",
        "from_addr": "person@example.com",
        "from_name": "A Person",
        "received": "2026-05-26T09:00:00",
        "is_read": True,
        "importance": "normal",
        "flag_status": "",
        "body_preview": "",
        "web_link": "https://outlook/x",
        "conversation_id": "c1",
        "to_me": False,
    }
    base.update(kw)
    return base


def test_comms_is_noise_classifies_machines_and_humans() -> None:
    from brain.outcomes import comms

    assert comms.is_noise(_mail(from_addr="airflow@example.com"))
    assert comms.is_noise(_mail(from_addr="x@example.com", subject="[FIRING:1] alert g"))
    assert comms.is_noise(_mail(from_addr="servicesupport@example.org"))
    assert comms.is_noise(_mail(subject="Announcing Winners | Employee of the Quarter"))
    assert not comms.is_noise(_mail(from_addr="cl@example.com", subject="Re: AI pilot review"))


def test_sender_addr_parses_name_and_email() -> None:
    from brain.outcomes import comms

    assert comms._sender_addr("Casey Lee <CL@example.com>") == ("CL@example.com", "Casey Lee")
    assert comms._sender_addr("plain@x.com") == ("plain@x.com", "plain@x.com")


def test_mine_from_comms_surfaces_human_over_noise() -> None:
    comms_snap = {
        "owner": "operator@example.com",
        "mail": [
            _mail(
                subject="Airflow alert: task failed",
                from_addr="airflow@example.com",
                conversation_id="n1",
            ),
            _mail(
                subject="Re: AI pilot: Interesting Take",
                from_addr="CL@example.com",
                from_name="Casey Lee",
                conversation_id="h1",
            ),
        ],
        "calendar": [],
    }
    outs = miner.mine_from_comms(comms_snap, today=TODAY)
    titles = [o.title for o in outs]
    assert any("Casey Lee" in t for t in titles)
    assert not any("Airflow" in t for t in titles)


def test_mine_from_comms_skips_canceled_and_personal_meetings() -> None:
    comms_snap = {
        "mail": [],
        "calendar": [
            {
                "subject": "Canceled: Spend review",
                "start": "2026-05-28T06:30",
                "attendees_count": 9,
            },
            {"subject": "Focus time", "start": "2026-05-28T09:00", "attendees_count": 0},
            {"subject": "Lunch", "start": "2026-05-28T12:00", "attendees_count": 1},
            {
                "subject": "GenAI Cadence: Architecture Review",
                "start": "2026-05-28T15:00",
                "attendees_count": 8,
            },
        ],
    }
    outs = miner.mine_from_comms(comms_snap, today=TODAY)
    titles = [o.title for o in outs]
    assert any("GenAI Cadence" in t for t in titles)
    assert not any("Canceled" in t or "Focus time" in t or "Lunch" in t for t in titles)


def test_mine_from_comms_boosts_reply_threads() -> None:
    reply = {"mail": [_mail(subject="Re: budget", conversation_id="r")], "calendar": []}
    fresh = {"mail": [_mail(subject="budget", conversation_id="f")], "calendar": []}
    r = miner.mine_from_comms(reply, today=TODAY)[0]
    f = miner.mine_from_comms(fresh, today=TODAY)[0]
    assert r.score > f.score  # an active Re: thread outranks a first-touch note


def test_live_comms_suppress_vault(kickoff_vault: Path) -> None:
    # With live comms present, the stale vault deliverable must NOT appear.
    comms_snap = {
        "mail": [_mail(subject="Re: pilot", from_name="Lead", conversation_id="p")],
        "calendar": [],
    }
    outs = miner.mine(kickoff_vault, comms=comms_snap, today=TODAY)
    assert outs
    assert not any("drafted, unsent" in o.title for o in outs)  # vault suppressed
    assert any(o.source_key.startswith("mail:") for o in outs)
    # …but forcing include_vault brings it back.
    forced = miner.mine(kickoff_vault, comms=comms_snap, today=TODAY, include_vault=True)
    assert any("drafted, unsent" in o.title for o in forced)


# --- executor --------------------------------------------------------------


def test_build_prompt_is_category_aware() -> None:
    dist = Outcome(
        title="Turn the tokenomics blog into a campaign",
        category="distribution",
        why_now="It's live and timely",
        suggested_action="post it",
        next_step="publish",
        source_key="dist:tokenomics",
        evidence=[Evidence(ref="blog.md", detail="published")],
    )
    system, user = executor.build_prompt(dist)
    assert "LinkedIn" in user  # category-specific shape instruction
    assert "blog.md" in user  # evidence is carried into the prompt
    assert "never invent" in system.lower()  # grounding guardrail


def test_build_prompt_includes_existing_draft_and_source() -> None:
    o = Outcome(
        title="Send kickoff",
        category="follow_up",
        why_now="unsent",
        suggested_action="send",
        next_step="ship",
        source_key="follow_up:k.md",
        artifacts=[Artifact(kind="email", title="cover", body="Subject: original")],
    )
    _, user = executor.build_prompt(o, source_excerpt="SESSION 1 is week of 2026-05-26")
    assert "Subject: original" in user  # improve, don't discard
    assert "2026-05-26" in user  # source grounding present


def test_draft_artifact_uses_injected_generate_fn() -> None:
    o = Outcome(
        title="Decide vector backend",
        category="decision_memo",
        why_now="pending",
        suggested_action="memo",
        next_step="circulate",
        source_key="decision:vec",
    )
    captured: dict[str, str] = {}

    def fake_gen(system: str, user: str) -> str:
        captured["system"] = system
        captured["user"] = user
        return "## Context\nA memo."

    art = executor.draft_artifact(o, generate_fn=fake_gen)
    assert art.kind == "draft:decision_memo"
    assert art.body == "## Context\nA memo."
    assert "decision memo" in captured["system"].replace("_", " ")


def test_load_source_excerpt_skips_synthetic_refs(tmp_path: Path) -> None:
    real = tmp_path / "doc.md"
    real.write_text("# Real source\nbody text", encoding="utf-8")
    o = Outcome(
        title="t",
        category="follow_up",
        why_now="",
        suggested_action="",
        next_step="",
        source_key="follow_up:doc.md",
        evidence=[
            Evidence(ref="operator:stale_commitments", detail="synthetic"),
            Evidence(ref="doc.md", detail="real"),
        ],
    )
    excerpt = executor.load_source_excerpt(o, tmp_path)
    assert "Real source" in excerpt

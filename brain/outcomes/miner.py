"""Opportunity mining — turn raw context into scored, grounded Outcomes.

Mining is deliberately *deterministic*: every signal is a pure function of
files-on-disk (or an already-gathered operator-context dict), so the same vault
yields the same board and the logic is testable without an LLM. The LLM's job
(later, in the executor) is to *improve* artifacts, not to decide what matters.

Signals, strongest first:

1. ``mine_ready_deliverables`` — a finished deliverable (cover email / drafted
   doc) sitting **unsent past its own timeline**. This is the highest-leverage,
   lowest-effort outcome there is: the work already exists, it's just stuck.
2. ``mine_from_operator_context`` — stale commitments, pending decisions, and
   imminent meetings pulled from the same snapshot ``sb today`` uses.
3. ``mine_repeated_themes`` — a topic recurring across many notes with no
   durable artifact yet ⇒ write the canonical one.
4. ``mine_noise_diagnosis`` — quantifies machine-extracted fragments diluting
   the signal, so the system can name its own blind spot.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

from brain.outcomes import scorer
from brain.outcomes.schemas import Artifact, Evidence, Outcome, ScoreComponents
from brain.utils.hidden_paths import is_hidden_path

# Directories that hold generated state, archives, or reference corpora rather
# than authored deliverables — never mine these for "things to ship".
_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".archive",
        ".datasets",
        ".experiments",
        "_prompts",
        "raw",
        "briefs",  # our own daily output — would be self-referential
    }
)

_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
# A blockquoted email: a run of ``>``-prefixed lines that names a Subject/To.
_EMAIL_BLOCK_RE = re.compile(r"(?:^[ \t]*>.*(?:\n|$))+", re.MULTILINE)
_DELIVERABLE_HEADING_RE = re.compile(
    r"^#{1,4}\s+.*(deliverable|cover email|ready to send|draft|one-?pager|memo)",
    re.IGNORECASE | re.MULTILINE,
)
# Frontmatter statuses that mean "authored but not yet out the door".
_UNSENT_STATUS = frozenset({"", "draft", "ready", "pending", "in_progress", "in-progress"})
_DONE_STATUS = frozenset({"done", "sent", "shipped", "closed", "complete", "completed"})

# Topic/tag tokens too generic to be a "theme worth a canonical artifact".
_THEME_STOPWORDS: frozenset[str] = frozenset(
    {
        "page",
        "min",
        "week",
        "production",
        "outcomes",
        "tool",
        "task",
        "note",
        "notes",
        "meeting",
        "meeting-derived",
        "execution",
        "model",
        "per",
        "usage",
        "three",
        "general",
        "draft",
        # structural / boilerplate tokens that ride in on ingestion
        "git_repo",
        "apache",
        "license",
        "copyright",
        "http",
        "https",
        "github",
        "repo",
        "source",
        "readme",
        "data",
        "code",
        "file",
        "files",
        "type",
        "item",
        "items",
        "with",
        "from",
        "this",
        "that",
        "your",
        "about",
        "using",
        "2026",
        "2025",
        # vault note-type / folder words that ride into auto-generated titles
        "decision",
        "decisions",
        "tasks",
        "meetings",
        "project",
        "projects",
        "inbox",
        "playbook",
        "playbooks",
        "presentation",
        "presentations",
        "person",
        "people",
        "brief",
        "briefs",
        "memory",
    }
)


def _load_note(path: Path) -> tuple[dict[str, Any], str]:
    """Return (frontmatter, body). Tolerant of malformed / huge files."""
    try:
        import frontmatter

        post = frontmatter.load(str(path))
        return dict(post.metadata or {}), str(post.content or "")
    except Exception:
        try:
            return {}, path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return {}, ""


def _iter_notes(vault_dir: Path):
    for md in Path(vault_dir).rglob("*.md"):
        parts = set(md.relative_to(vault_dir).parts[:-1])
        if parts & _SKIP_DIRS or is_hidden_path(md, Path(vault_dir)):
            continue
        yield md


def _extract_dates(text: str) -> list[date]:
    out: list[date] = []
    for y, m, d in _ISO_DATE_RE.findall(text):
        try:
            out.append(date(int(y), int(m), int(d)))
        except ValueError:
            continue
    return out


def _coerce_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        found = _extract_dates(value)
        return found[0] if found else None
    return None


def _extract_email_block(content: str) -> str | None:
    """Return the largest blockquote that reads like an email, de-quoted."""
    best = ""
    for block in _EMAIL_BLOCK_RE.findall(content):
        lowered = block.lower()
        if ("subject:" in lowered or "to:" in lowered) and len(block) > len(best):
            best = block
    if not best:
        return None
    lines = [re.sub(r"^[ \t]*>\s?", "", ln) for ln in best.splitlines()]
    return "\n".join(lines).strip() or None


def _title_of(meta: dict[str, Any], content: str, fallback: str) -> str:
    if meta.get("title"):
        return str(meta["title"])
    m = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
    return m.group(1).strip() if m else fallback


# ---------------------------------------------------------------------------
# Signal 1 — finished-but-unsent deliverables (the star)
# ---------------------------------------------------------------------------


def mine_ready_deliverables(vault_dir: Path, *, today: date) -> list[Outcome]:
    out: list[Outcome] = []
    vault_dir = Path(vault_dir)
    for md in _iter_notes(vault_dir):
        meta, content = _load_note(md)
        status = str(meta.get("status", "")).lower().strip()
        if status in _DONE_STATUS:
            continue
        scan = content[:40000]  # bound regex cost on the few large transcripts
        email_block = _extract_email_block(scan)
        has_deliverable = bool(_DELIVERABLE_HEADING_RE.search(scan))
        unsent = status in _UNSENT_STATUS
        # Qualify only real, act-on-able deliverables — an email block, or a
        # drafted doc that explicitly contains a deliverable section.
        if not (email_block or (unsent and has_deliverable)):
            continue

        dates = _extract_dates(scan)
        created = _coerce_date(meta.get("created_at"))
        if created:
            dates.append(created)
        age_days = meta.get("follow_up_age_days")
        if not dates and age_days is None:
            continue  # nothing dated ⇒ can't reason about urgency

        # Recency gate: a deliverable is only "live" if its timeline touches
        # the present (a dated item within ~45 days either side, or a recent
        # commitment). This drops year-old drafts (e.g. a stale README) that
        # would otherwise score high on a long-overdue date.
        near_term = any(abs((d - today).days) <= 45 for d in dates) or (
            isinstance(age_days, (int, float)) and 0 <= age_days <= 120
        )
        if not near_term:
            continue

        future = sorted(d for d in dates if d > today)
        past = sorted((d for d in dates if d <= today), reverse=True)
        recent_past = [d for d in past if (today - d).days <= 30]
        overdue = bool(unsent and recent_past)
        if overdue:
            days_until = (recent_past[0] - today).days  # <= 0
        elif future:
            days_until = (future[0] - today).days
        elif past:
            days_until = (past[0] - today).days
        else:
            days_until = None

        rel = str(md.relative_to(vault_dir))
        project = str(meta.get("project") or md.parent.name)
        doc_title = _title_of(meta, content, md.stem)

        # ---- grounded why-now -------------------------------------------
        clauses: list[str] = []
        if isinstance(age_days, (int, float)):
            clauses.append(f"the underlying commitment is {int(age_days)} days old")
        if overdue:
            clauses.append(
                f"its own timeline has already started (dated item {recent_past[0].isoformat()}) "
                "yet the deliverable is still unsent"
            )
        elif future:
            clauses.append(
                f"the next dated item is in {days_until} day(s) ({future[0].isoformat()})"
            )
        why_now = (
            f"A finished deliverable for '{doc_title}' has sat at status:{status or 'draft'} "
            f"in {rel}" + (f" — {'; '.join(clauses)}" if clauses else "") + "."
        )

        evidence = [Evidence(ref=rel, detail=f"Drafted deliverable, status:{status or 'draft'}")]
        src_meeting = meta.get("source_meeting")
        if src_meeting:
            evidence.append(Evidence(ref=str(src_meeting), detail="Origin commitment"))
        if isinstance(age_days, (int, float)):
            evidence.append(Evidence(ref=rel, detail=f"Commitment age {int(age_days)} days"))
        if dates:
            shown = ", ".join(d.isoformat() for d in sorted(set(dates))[:6])
            evidence.append(Evidence(ref=rel, detail=f"Dated items: {shown}"))

        artifacts: list[Artifact] = []
        if email_block:
            artifacts.append(
                Artifact(
                    kind="email", title="Cover email — ready to send", body=email_block, path=rel
                )
            )

        sc = scorer.baseline_components("follow_up")
        sc.time_sensitivity = scorer.time_sensitivity_score(days_until)
        sc.evidence_strength = scorer.evidence_strength_score(
            len(evidence), has_artifact=bool(artifacts)
        )

        action = (
            "Replace the bracketed placeholders and send the cover email."
            if email_block
            else "Finish and route the drafted deliverable to its owners."
        )
        out.append(
            Outcome(
                title=f"Send the {project} deliverable — drafted, unsent",
                category="follow_up",
                why_now=why_now,
                suggested_action=action,
                next_step=f"Review the ready draft, then: sb outcome ship --id {Outcome.make_id('follow_up:' + rel)}",
                source_key=f"follow_up:{rel}",
                expected_value="Unblocks a timeline that is otherwise slipping in real time.",
                success_metric="Deliverable sent; recipients confirmed; next milestone scheduled.",
                risk="Dates inside the draft may be stale — re-check them before sending.",
                evidence=evidence,
                artifacts=artifacts,
                scores=sc,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Signal 2 — operator-context (reuses the snapshot `sb today` builds)
# ---------------------------------------------------------------------------


def _looks_like_noise(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < 6:
        return True
    if t.startswith((">", "-", "*", "[[")) or re.match(r"^\[(risk|follow-?up|todo)\]", t, re.I):
        return True
    return False


def mine_from_operator_context(ctx: dict[str, Any] | None, *, today: date) -> list[Outcome]:
    if not ctx:
        return []
    out: list[Outcome] = []

    for c in (ctx.get("stale_commitments") or [])[:5]:
        title = str(c.get("title") or "").strip()
        if not title or _looks_like_noise(title):
            continue
        overdue = c.get("days_overdue")
        days_until = -int(overdue) if isinstance(overdue, (int, float)) else None
        sc = scorer.baseline_components("follow_up")
        sc.time_sensitivity = scorer.time_sensitivity_score(days_until)
        sc.evidence_strength = scorer.evidence_strength_score(1)
        owner = c.get("owner")
        out.append(
            Outcome(
                title=f"Close stale commitment: {title[:70]}",
                category="follow_up",
                why_now=(
                    f"Commitment overdue by {overdue} day(s)"
                    if overdue
                    else "Commitment is open and ageing"
                )
                + (f"; owner: {owner}" if owner else "")
                + ".",
                suggested_action="Send the status/closure update or re-scope the commitment.",
                next_step="Draft the update, then mark shipped.",
                source_key=f"commitment:{title.lower()[:80]}",
                expected_value="Keeps a stakeholder relationship and a deliverable on track.",
                success_metric="Commitment closed or explicitly re-dated.",
                risk="Closing without the actual deliverable erodes trust.",
                evidence=[Evidence(ref="operator:stale_commitments", detail=title)],
                scores=sc,
            )
        )

    for d in (ctx.get("decision_watchlist") or [])[:3]:
        title = str(d.get("title") or "").strip()
        if not title or _looks_like_noise(title):
            continue
        sc = scorer.baseline_components("decision_memo")
        sc.time_sensitivity = 2.5
        sc.evidence_strength = scorer.evidence_strength_score(1)
        project = d.get("project")
        out.append(
            Outcome(
                title=f"Write the decision memo: {title[:70]}",
                category="decision_memo",
                why_now=f"Pending decision flagged on the watchlist (assessment: {d.get('assessment', 'n/a')}).",
                suggested_action="Draft a one-page memo: options, recommendation, reversibility.",
                next_step="Generate the memo, circulate for sign-off.",
                source_key=f"decision:{title.lower()[:80]}",
                expected_value="Unblocks downstream work waiting on this call.",
                success_metric="Decision recorded with an owner and a date.",
                risk="Deciding without evidence; cite the grounding notes.",
                evidence=[
                    Evidence(
                        ref=f"project:{project}" if project else "operator:decision_watchlist",
                        detail=title,
                    )
                ],
                scores=sc,
            )
        )

    for e in (ctx.get("upcoming_events") or [])[:3]:
        summary = str(e.get("summary") or "").strip()
        start = _coerce_date(e.get("start"))
        if not summary or start is None:
            continue
        days_until = (start - today).days
        if days_until < 0 or days_until > 2:
            continue  # only the truly imminent ones deserve a prep pack now
        sc = scorer.baseline_components("meeting_brief")
        sc.time_sensitivity = scorer.time_sensitivity_score(days_until)
        sc.evidence_strength = scorer.evidence_strength_score(1)
        out.append(
            Outcome(
                title=f"Prep pack for: {summary[:70]}",
                category="meeting_brief",
                why_now=f"Meeting in {days_until} day(s) ({start.isoformat()}).",
                suggested_action="Assemble context, stakeholders, desired decision, talking points.",
                next_step="Generate the brief and review before the meeting.",
                source_key=f"meeting:{summary.lower()[:80]}:{start.isoformat()}",
                expected_value="Walk in with a decision ask, not just an update.",
                success_metric="Meeting ends with a recorded decision and owners.",
                risk="Generic prep; ground it in the relevant project notes.",
                evidence=[Evidence(ref="operator:upcoming_events", detail=summary)],
                scores=sc,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Signal 3 — repeated theme with no canonical artifact
# ---------------------------------------------------------------------------


def mine_repeated_themes(
    vault_dir: Path,
    *,
    today: date,
    window_days: int = 60,
    min_notes: int = 5,
    max_notes: int = 25,
) -> list[Outcome]:
    vault_dir = Path(vault_dir)
    tag_notes: dict[str, set[str]] = {}
    title_notes: dict[str, set[str]] = {}
    for md in _iter_notes(vault_dir):
        meta, content = _load_note(md)
        created = _coerce_date(meta.get("created_at"))
        if created and (today - created).days > window_days:
            continue
        rel = str(md.relative_to(vault_dir))
        # Auto-extracted topics/tags — high recall, low precision.
        tags: list[str] = []
        for key in ("topics", "tags"):
            val = meta.get(key)
            if isinstance(val, list):
                tags.extend(str(t).lower().strip() for t in val)
        for tok in tags:
            if len(tok) < 4 or tok in _THEME_STOPWORDS:
                continue
            tag_notes.setdefault(tok, set()).add(rel)
        # Authored title words — low recall, high precision.
        for word in re.findall(r"[a-z][a-z0-9]{3,}", _title_of(meta, content, md.stem).lower()):
            if word in _THEME_STOPWORDS:
                continue
            title_notes.setdefault(word, set()).add(rel)

    # A *real* theme is one the auto-tagger AND the human (in titles) both keep
    # naming. Requiring the intersection filters structural tags like
    # ``git_repo``/``apache`` (never in a title) without an LLM.
    counts = Counter(
        {t: len(notes) for t, notes in tag_notes.items() if len(title_notes.get(t, set())) >= 3}
    )
    out: list[Outcome] = []
    for theme, n in counts.most_common(15):
        if n < min_notes:
            break
        # A token spread across a huge slice of the vault is a structural tag,
        # not a focused theme worth one canonical artifact.
        if n > max_notes:
            continue
        theme_notes = tag_notes  # alias for evidence lookup below
        sc = scorer.baseline_components("canonical_artifact")
        sc.time_sensitivity = 1.0
        sc.evidence_strength = scorer.evidence_strength_score(min(4, n))
        refs = sorted(theme_notes[theme])[:5]
        out.append(
            Outcome(
                title=f"Write the canonical artifact on '{theme}'",
                category="canonical_artifact",
                why_now=f"'{theme}' recurs across {n} recent notes but has no single durable artifact.",
                suggested_action=f"Synthesise the {n} notes into one canonical essay/spec on '{theme}'.",
                next_step="Generate the synthesis outline, then expand.",
                source_key=f"theme:{theme}",
                expected_value="Converts scattered thinking into one reusable, publishable asset.",
                success_metric="One canonical artifact others can cite instead of re-deriving.",
                risk="Premature canonisation; mark it living/v0.1.",
                evidence=[Evidence(ref=r, detail=f"mentions '{theme}'") for r in refs],
                scores=sc,
            )
        )
        if len(out) >= 1:  # one canonical proposal per run keeps the board sharp
            break
    return out


# ---------------------------------------------------------------------------
# Signal 4 — diagnose the noise that hides the signal
# ---------------------------------------------------------------------------


def mine_noise_diagnosis(vault_dir: Path, *, today: date, threshold: int = 8) -> list[Outcome]:
    """Count machine-extracted fragments masquerading as tasks/loops.

    This is the meta-outcome: name *why* the signal has been hard to see, with
    a real count, so it can be fixed rather than tolerated.
    """
    vault_dir = Path(vault_dir)
    tasks_dir = vault_dir / "02_tasks"
    if not tasks_dir.exists():
        return []
    noisy = 0
    sampled: list[str] = []
    for md in tasks_dir.rglob("*.md"):
        meta, content = _load_note(md)
        refs = meta.get("source_refs") or []
        pdf_sourced = any(str(r).lower().endswith(".pdf") for r in refs)
        body = re.sub(r"^---.*?---", "", content, flags=re.DOTALL).strip()
        # A real task has a short imperative line; fragments are bracketed
        # marker dumps or sentence shards copied out of a paper.
        fragment = bool(re.search(r"\[(risk|follow-?up|todo)\]", body, re.I)) or (
            pdf_sourced and len(body) > 200
        )
        if fragment:
            noisy += 1
            if len(sampled) < 3:
                first = next((ln for ln in body.splitlines() if ln.strip()), "")
                sampled.append(first.strip()[:70])
    if noisy < threshold:
        return []
    sc = scorer.baseline_components("diagnosis")
    sc.time_sensitivity = 1.5
    sc.evidence_strength = scorer.evidence_strength_score(3)
    return [
        Outcome(
            title=f"Denoise open-loops: {noisy} machine-extracted fragments are diluting your signal",
            category="diagnosis",
            why_now=(
                f"{noisy} task/loop notes are PDF-extraction fragments, not real commitments "
                "(e.g. " + "; ".join(f'"{s}"' for s in sampled) + "). "
                "Real commitments rank below them, which is why the board has felt like noise."
            ),
            suggested_action="Tighten the ingest filter so paper fragments never become tasks, "
            "and quarantine the existing ones.",
            next_step="Decide: auto-archive PDF-sourced fragment tasks, or tag them non-actionable.",
            source_key="diagnosis:open_loops_noise",
            expected_value="Restores signal-to-noise so the daily board is trustworthy.",
            success_metric="Open-loops shows only authored commitments.",
            risk="Over-filtering could hide a real task; quarantine, don't delete.",
            evidence=[Evidence(ref="vault/02_tasks", detail=f"{noisy} fragment task notes")],
            scores=sc,
        )
    ]


# ---------------------------------------------------------------------------
# Signal 0 — LIVE communications (Outlook mail + calendar). The real signal.
# ---------------------------------------------------------------------------

# Words that mark an email as something needing your action, not just an FYI.
_ACTION_CUES = (
    "?",
    "please",
    "can you",
    "could you",
    "kindly",
    "approve",
    "approval",
    "sign off",
    "sign-off",
    "review",
    "by eod",
    "by tomorrow",
    "urgent",
    "asap",
    "request",
    "action required",
    "await",
    "waiting",
    "follow up",
    "follow-up",
    "reminder",
    "confirm",
    "feedback",
    "thoughts",
    "your input",
)

# Calendar subjects that are personal holds / broadcasts, not meetings to prep.
_PERSONAL_CALENDAR_HINTS = (
    "focus time",
    "lunch",
    "dinner",
    "break",
    "hold",
    "ooo",
    "out of office",
    "no meetings",
    "do not book",
    "busy",
    "tentative",
    "commute",
    "travel time",
    "webinar",
    "register to",
)


def mine_from_comms(
    comms: dict[str, Any] | None, *, today: date, window_days: int = 7, top_threads: int = 8
) -> list[Outcome]:
    """Turn live Outlook mail + calendar into recency-weighted outcomes.

    Aggressively drops machine traffic (alerts/reports/bulk) so only genuine
    human asks and imminent meetings surface — the opposite of the stale vault.
    """
    if not comms:
        return []
    from brain.outcomes import comms as comms_mod

    out: list[Outcome] = []

    # ----- mail: one card per human thread that looks like it needs you -----
    seen: set[str] = set()
    threads: list[dict[str, Any]] = []
    for m in comms.get("mail") or []:
        if comms_mod.is_noise(m):
            continue
        key = m.get("conversation_id") or m.get("subject", "")
        if key in seen:
            continue  # mail is newest-first ⇒ first seen is the latest in thread
        seen.add(key)
        threads.append(m)

    for m in threads[:top_threads]:
        subject = m.get("subject", "(no subject)")
        from_name = m.get("from_name") or m.get("from_addr") or "someone"
        received = m.get("received", "")
        days_ago = _days_since(received, today)
        blob = f"{subject} {m.get('body_preview', '')}".lower()
        cued = any(c in blob for c in _ACTION_CUES)
        flagged = m.get("flag_status") == "flagged"
        important = str(m.get("importance")) == "high"
        unread = not m.get("is_read", True)
        # A reply/forward is an *active* thread — more likely to actually need
        # you than a first-touch broadcast.
        reply = subject.lower().lstrip().startswith(("re:", "fw:", "fwd:"))

        sc = ScoreComponents(
            strategic_value=3.0 + (1.0 if reply else 0.0),
            reusability=0.5,
            distribution_potential=0.0,
            execution_effort=1.0,
            risk=0.5,
        )
        sc.time_sensitivity = scorer.time_sensitivity_score(days_ago)
        ev_base = 2.0 + sum([unread, flagged, important, cued, reply, m.get("to_me", False)])
        sc.evidence_strength = round(min(5.0, ev_base), 3)

        marks = []
        if flagged:
            marks.append("flagged")
        if unread:
            marks.append("unread")
        if important:
            marks.append("high importance")
        if cued:
            marks.append("asks for a reply/decision")
        mark_str = ("; ".join(marks) + "; ") if marks else ""
        out.append(
            Outcome(
                title=f"Reply/handle: {subject[:64]} — {from_name}",
                category="follow_up",
                why_now=(
                    f"Live email from {from_name} ({received or 'recent'}); {mark_str}"
                    f"in the last {window_days} days."
                ),
                suggested_action="Reply, delegate, or decide — then close the loop.",
                next_step=f"Draft a reply: sb outcome draft {Outcome.make_id('mail:' + (m.get('conversation_id') or subject))}",
                source_key=f"mail:{m.get('conversation_id') or subject}",
                expected_value="Keeps a live thread (and the person on it) moving.",
                success_metric="Replied / delegated / explicitly deferred.",
                risk="Don't act on stale thread context — open it before sending.",
                evidence=[
                    Evidence(
                        ref=m.get("web_link") or "outlook",
                        detail=f"From {from_name} <{m.get('from_addr', '')}> · {received}",
                    )
                ],
                scores=sc,
            )
        )

    # ----- calendar: imminent meetings deserve a prep pack -----
    for e in (comms.get("calendar") or [])[:10]:
        subject = e.get("subject", "(no title)")
        slow = subject.lower().lstrip()
        # Skip canceled meetings, personal blocks, and webinar invites — none
        # are a meeting you walk into with a decision to make.
        if slow.startswith(("canceled:", "cancelled:")):
            continue
        if any(p in slow for p in _PERSONAL_CALENDAR_HINTS):
            continue
        # A personal hold has no other attendees; a real meeting does.
        if int(e.get("attendees_count") or 0) < 2:
            continue
        start = e.get("start", "")
        days_ahead = _days_since(start, today)
        days_ahead = -days_ahead if days_ahead is not None else None  # future ⇒ positive
        sc = scorer.baseline_components("meeting_brief")
        sc.time_sensitivity = scorer.time_sensitivity_score(days_ahead)
        sc.evidence_strength = scorer.evidence_strength_score(1)
        out.append(
            Outcome(
                title=f"Prep: {subject[:64]}",
                category="meeting_brief",
                why_now=f"Meeting {start or 'soon'} · {e.get('attendees_count', 0)} attendees"
                + (f" · organized by {e['organizer']}" if e.get("organizer") else "")
                + ".",
                suggested_action="Walk in with a decision ask, not just an update.",
                next_step="Generate a prep pack and skim the related thread.",
                source_key=f"meeting:{subject}:{start}",
                expected_value="Turns a calendar block into a decision.",
                success_metric="Meeting ends with a recorded decision + owners.",
                risk="Generic prep; ground it in the actual agenda/thread.",
                evidence=[Evidence(ref="outlook:calendar", detail=f"{subject} @ {start}")],
                scores=sc,
            )
        )
    return out


def _days_since(iso: str, today: date) -> int | None:
    """Whole days from *iso* date to *today* (negative if iso is in the future)."""
    if not iso:
        return None
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        return None
    return (today - d).days


# ---------------------------------------------------------------------------
# Aggregate
# ---------------------------------------------------------------------------


def mine(
    vault_dir: str | Path,
    *,
    operator_ctx: dict[str, Any] | None = None,
    comms: dict[str, Any] | None = None,
    today: date | None = None,
    include_vault: bool | None = None,
    limit: int = 50,
) -> list[Outcome]:
    """Run every signal, dedup by source_key (highest score wins), rank.

    Live comms lead. When live comms are present, the stale-vault signals are
    suppressed by default (``include_vault=None``) — the whole point of the
    pivot — but can be forced on with ``include_vault=True``.
    """
    today = today or date.today()
    vault_dir = Path(vault_dir)
    has_comms = bool(comms and (comms.get("mail") or comms.get("calendar")))
    use_vault = include_vault if include_vault is not None else not has_comms

    candidates: list[Outcome] = []
    candidates += mine_from_comms(comms, today=today)
    candidates += mine_from_operator_context(operator_ctx, today=today)
    if use_vault:
        candidates += mine_ready_deliverables(vault_dir, today=today)
        candidates += mine_repeated_themes(vault_dir, today=today)
        candidates += mine_noise_diagnosis(vault_dir, today=today)

    by_key: dict[str, Outcome] = {}
    for c in candidates:
        prev = by_key.get(c.source_key)
        if prev is None or c.score > prev.score:
            by_key[c.source_key] = c

    # Cross-signal dedup: the same deliverable is often ingested twice (e.g. a
    # project doc *and* a meeting note carrying the same cover email). Collapse
    # outcomes whose ready artifact is byte-for-byte the same, keeping the
    # higher-scored one, so the board shows one card per real thing.
    deduped: dict[str, Outcome] = {}
    passthrough: list[Outcome] = []
    for o in by_key.values():
        fp = _artifact_fingerprint(o)
        if fp is None:
            passthrough.append(o)
            continue
        prev = deduped.get(fp)
        if prev is None or o.score > prev.score:
            deduped[fp] = o
    return scorer.rank(list(deduped.values()) + passthrough)[:limit]


def _artifact_fingerprint(o: Outcome) -> str | None:
    """Stable key over an outcome's primary artifact body, or None if none."""
    if not o.artifacts:
        return None
    body = o.artifacts[0].body
    normalized = re.sub(r"\s+", " ", body).strip().lower()[:400]
    return f"{o.category}:{normalized}" if normalized else None

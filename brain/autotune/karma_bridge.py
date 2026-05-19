"""Karma → Autotune bridge — closes the self-improvement loop.

This module sits at the boundary between Karma (records what happened
and whether it was a regret) and Autotune (proposes/evaluates prompt
and config mutations). Two paths from a single regret:

  1. ``propose_idea_from_karma`` writes an ``IdeaRecord`` with the
     regret's lesson, on the lane that maps to the action_type. The
     next ``sb autotune run <lane>`` consumes it as research direction.

  2. ``propose_benchmark_candidate_from_karma`` writes a
     ``BenchmarkCandidate`` (status=pending_triage, origin=real_failure)
     using the regret's input as a probe and the lesson as the failure
     reason. After triage + enrichment + promotion to a benchmark pack
     (typically ``recent_failures``), the case becomes part of the
     lane's evaluation harness — giving autotune something concrete to
     measurably improve against.

Together: regrets become both *direction* (what to try) AND *fixtures*
(how to measure success). Without (2), autotune has lessons but no
failing cases to verify mutation impact — exactly what the production
dogfood revealed.

The Karma ledger records every action's outcome; some are flagged as
regrets (with a lesson). Autotune, separately, ships a mutation queue
keyed off ``IdeaMemory``. Until now those tracks were parallel: a regret
in the ledger never *triggered* a mutation. This module bridges them.

When called from ``KarmaLedger.record(entry)`` for a regret whose
``action_type`` maps to a known Autotune lane, this writes a
``source="derived"`` ``IdeaRecord`` so the next Autotune run on that
lane picks it up. The bridge is gated on
``AntahkaranaConfig.karma_autotune_bridge_enabled`` (default ``False``)
so adopters opt in only after they've configured Autotune itself.

Brand promise audit trail:

  Karma regret  ─┐
                 ├─→ KARMA_TO_AUTOTUNE_TOTAL{action_type, lane}
                 │   (per-lane self-improvement signal)
                 │
                 └─→ IdeaMemory.add(source="derived", tags=["karma_regret", "karma:<id>"])
                                                            │
                                                            └─→ AutotuneRunner picks up next run

The dedupe contract — if an idea already exists with tag
``karma:<entry.action_id>``, we skip. So a regret can fan out to one
idea per (action_id, lane) pair, no more.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - type-only imports
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.autotune.schemas import IdeaRecord
    from brain.autotune.store import AutotuneStore

log = logging.getLogger(__name__)


# Action types that have a natural autotune lane to learn from. The
# mapping is intentionally sparse — only well-known action types map.
# An unknown action_type returns no lane and the bridge skips. This
# bounds the label cardinality on ``KARMA_TO_AUTOTUNE_TOTAL`` to known
# pairs.
#
# Lane values are autotune **spec names** (snake_case, no dots) — that's
# what ``LaneRegistry.get(lane)`` and ``IdeaMemory.next_for_lane(lane)``
# query by. An earlier version used the evaluator name (dotted form);
# ideas written under that key were orphaned because the runner couldn't
# find them. Production audit (2026-05-08) caught the bug.
#
# Routing principle: classify by what the *lesson* is most cheaply
# addressed by, not by what the action superficially "did". A
# search_more decision that produced a generic "more context required"
# response is a prompt-text problem (the buddhi prompt encouraged the
# response shape), not a confidence_threshold problem — even though
# search_more is technically a "decision". So decision-related regrets
# whose lessons are about wording route to the prompt lane.
#
KARMA_ACTION_TO_LANE: dict[str, str] = {
    # ── Decision / generation regrets → repl_prompt ──────────────────
    # The fix path is to mutate the agent prompt that produced the
    # regretted decision or response.
    "search_more": "repl_prompt",
    "direct_answer": "repl_prompt",
    "buddhi_decision": "repl_prompt",
    "viveka_evaluation": "repl_prompt",
    "travel_query": "repl_prompt",
    "synthesize": "repl_prompt",
    "briefing_build": "repl_prompt",
    "repl": "repl_prompt",
    "prompt_response": "repl_prompt",
    # ── Kernel `sb agent` runs → kernel_agent_prompt ────────────────
    # `KarmaRecordingHooks` writes ``action_type="query"`` for run
    # outcomes and ``action_type="tool_call"`` per tool entry. The
    # kernel_agent_prompt lane knows how to mutate the ``instructions:``
    # field on the originating kernel YAML agent (see
    # ``brain/autotune/kernel_agent_mutations.py``). The bridge passes
    # the source YAML path through via ``entry.metadata
    # ["kernel_agent_yaml_path"]`` (stamped by KarmaRecordingHooks when
    # constructed with ``agent_yaml_path=...``); without that field
    # ``propose_idea_from_karma`` still creates an idea but with empty
    # ``target_files`` (which the mutator treats as "use spec default").
    #
    # Slice 18 mapped both action types to ``repl_prompt`` — wrong
    # artifact. Slice 19 removed the mapping. Slice 21 added the proper
    # lane (this entry).
    "query": "kernel_agent_prompt",
    "tool_call": "kernel_agent_prompt",
    # ── Retrieval regrets → vault_retrieval ──────────────────────────
    # The action did a search; the regret means retrieval ranked the
    # right chunk poorly or missed it entirely.
    "travel_search": "vault_retrieval",
    "vault_query": "vault_retrieval",
    "vault_search": "vault_retrieval",
    "grounded_answer": "vault_retrieval",
    # ── Memory regrets → memory_retrieval ────────────────────────────
    # Promotion / recall regrets tune via memory.retrieval thresholds
    # and ranking weights.
    "memory_promotion": "memory_retrieval",
    "memory_retrieval_action": "memory_retrieval",
    "memory_search": "memory_retrieval",
    # ── AutoData regrets → autodata ──────────────────────────────────
    # A rejected AutoData round (gate failure) becomes an autotune idea
    # on the autodata lane: the lesson string is the gate reasons, and
    # the next `sb autotune run autodata` cycle picks it up.
    "autodata_round": "autodata",
}


def lane_for_action_type(action_type: str) -> str | None:
    """Return the autotune lane that owns improvements for this karma
    action type, or ``None`` if there's no mapping (the bridge skips)."""
    if not action_type:
        return None
    return KARMA_ACTION_TO_LANE.get(action_type.strip())


def _repo_root_for_normalization() -> Path:
    """Locate the repo root used as the base for relativizing kernel paths.

    Falls back to the current working directory when settings or git
    aren't reachable — the worst case is we leave the original path
    unchanged and the mutator rejects it at use-time.
    """
    try:
        from brain.config import get_settings

        settings = get_settings()
        repo_root = getattr(getattr(settings, "paths", None), "repo_root", None)
        if repo_root:
            return Path(repo_root).resolve()
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass
    return Path.cwd().resolve()


def _normalize_kernel_path_for_target_files(raw: str) -> str | None:
    """Turn a kernel-stamped agent YAML path into a worktree-safe relative one.

    The autotune runner copies the repo into a managed worktree and
    joins ``workspace_root / target`` to locate the mutation target. An
    absolute path stamped by the kernel (e.g. ``/opt/SecondBrain/agents/x.yaml``)
    would silently escape that worktree, so we relativize against the
    repo root here. Returns ``None`` when the path can't be safely
    relativized — caller falls back to operator-supplied targets.
    """
    if not raw:
        return None
    candidate = Path(str(raw))
    if not candidate.is_absolute():
        # Already relative — defer the safety check to the mutator,
        # which knows the actual workspace_root at run time.
        return str(candidate)
    repo_root = _repo_root_for_normalization()
    try:
        rel = candidate.resolve().relative_to(repo_root)
    except (ValueError, OSError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None  # outside the repo — bridge can't safely mutate
    return str(rel)


def _resolve_default_store() -> "AutotuneStore | None":
    """Best-effort: build an ``AutotuneStore`` from settings paths.

    Returns ``None`` if anything fails — the caller treats that as a
    no-op (the regret is still in the ledger; only the cross-reference
    to autotune is skipped).
    """
    try:
        from brain.autotune.store import AutotuneStore
        from brain.config import get_settings

        settings = get_settings()
        db_path = Path(settings.paths.db_path)
        artifacts_root = Path(settings.paths.state_dir) / "artifacts" / "autotune"
        return AutotuneStore(db_path=db_path, artifacts_root=artifacts_root)
    except Exception:  # noqa: BLE001 — never block ledger write on autotune unavailable
        log.debug("karma_bridge: AutotuneStore unavailable; skipping")
        return None


def _existing_idea_with_tag(store: "AutotuneStore", *, lane: str, tag: str) -> bool:
    """True if any idea in the lane already carries this dedupe tag."""
    try:
        ideas = store.list_ideas(lane=lane, limit=200)
    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        return False
    for idea in ideas:
        if tag in (idea.tags or []):
            return True
    return False


def propose_idea_from_karma(
    entry: "KarmaEntry",
    *,
    store: "AutotuneStore | None" = None,
) -> "IdeaRecord | None":
    """Write an autotune idea derived from a Karma regret.

    Returns the created ``IdeaRecord`` on success, or ``None`` if the
    bridge skipped (not a regret, no lane mapping, idea already exists,
    or autotune store unavailable).

    This function is best-effort: any internal failure is logged at
    debug level and returns ``None``. It must never raise into a Karma
    write path.
    """
    # Only regrets fan out to autotune. Successes don't need
    # mutation pressure, and "pending" outcomes haven't been judged yet.
    if not getattr(entry, "regret", False):
        return None

    lane = lane_for_action_type(entry.action_type)
    if lane is None:
        return None

    if store is None:
        store = _resolve_default_store()
    if store is None:
        return None

    dedupe_tag = f"karma:{entry.action_id}"
    if _existing_idea_with_tag(store, lane=lane, tag=dedupe_tag):
        log.debug("karma_bridge: duplicate idea for %s; skipping", dedupe_tag)
        return None

    lesson = (entry.lesson or "").strip()
    title = lesson[:64] if lesson else f"Karma regret on {entry.action_type}"
    hypothesis = lesson or (
        f"Action {entry.action_type!r} produced regret on trace "
        f"{entry.trace_id or '<unknown>'}; mutating prompts on this lane "
        f"may reduce repeat failures."
    )

    # Carry the kernel YAML path forward so kernel_agent_prompt knows
    # which agent file to mutate. Empty list when not a kernel run —
    # other lanes ignore target_files and resolve from spec.mutable_paths.
    # ``target_files`` MUST be repo-relative because the autotune runner
    # operates on a worktree under :class:`ManagedWorkspace` — absolute
    # paths recorded by the kernel would otherwise escape the worktree
    # when the mutator joins ``workspace_root / target``.
    entry_metadata = getattr(entry, "metadata", None) or {}
    target_files: list[str] = []
    extra_tags: list[str] = []
    kernel_path = entry_metadata.get("kernel_agent_yaml_path")
    if kernel_path:
        normalized = _normalize_kernel_path_for_target_files(kernel_path)
        if normalized:
            target_files = [normalized]
        # Tag carries the original string for operator traceability even
        # when we couldn't normalize it (e.g. ran from a sibling repo).
        extra_tags.append(f"kernel_agent_path:{kernel_path}")
    kernel_agent_name = entry_metadata.get("kernel_agent_name")
    if kernel_agent_name:
        extra_tags.append(f"kernel_agent_name:{kernel_agent_name}")

    try:
        from brain.autotune.ideas import IdeaMemory

        idea = IdeaMemory(store).add(
            lane=lane,
            source="derived",
            title=title,
            hypothesis=hypothesis,
            expected_effect=("Reduce frequency of this regret class on the lane's primary metric"),
            mutation_strategy="prompt_mutations",
            target_files=target_files,
            tags=["karma_regret", entry.action_type, dedupe_tag, *extra_tags],
            priority=1.0 + min(float(entry.confidence or 0.0), 1.0),
        )
    except Exception:  # noqa: BLE001 — never block on autotune internals
        log.debug("karma_bridge: idea write failed", exc_info=True)
        return None

    # Surface the cross-link to /metrics + /v1/cognitive/uplift so the
    # closed loop is observable. Best-effort.
    try:
        from brain.serve.metrics import record_autotune_mutation, record_karma_to_autotune

        record_karma_to_autotune(entry.action_type, lane)
        # Also bump the lifecycle counter so "proposed" totals on the
        # autotune side include karma-driven proposals — the dashboard
        # can split via the karma_to_autotune counter.
        record_autotune_mutation("proposed")
    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass

    return idea


# Suggested benchmark pack per lane. ``recent_failures`` is the
# canonical "real failures harvested from production" pack — it's
# already declared in every lane spec, so promotion targets it
# without spec edits. ``operator_selected`` is added when the regret
# came from a deliberate user action that operators may want to flag
# specifically.
_DEFAULT_PACK_SUGGESTIONS = ("recent_failures",)


# Map karma action-type → autotune ``failure_type`` enum on
# BenchmarkCandidate. Best-effort classification; defaults to "other".
_FAILURE_TYPE_BY_ACTION: dict[str, str] = {
    "search_more": "incomplete_answer",
    "direct_answer": "bad_answer",
    "buddhi_decision": "bad_answer",
    "viveka_evaluation": "unsafe_action_block",
    "travel_query": "incomplete_answer",
    "synthesize": "bad_answer",
    "briefing_build": "incomplete_answer",
    "repl": "bad_answer",
    "prompt_response": "bad_answer",
    "travel_search": "retrieval_miss",
    "vault_query": "retrieval_miss",
    "vault_search": "retrieval_miss",
    "grounded_answer": "retrieval_miss",
    "memory_promotion": "bad_answer",
    "memory_retrieval_action": "retrieval_miss",
    "memory_search": "retrieval_miss",
    # Kernel agent runs — classify by what KarmaRecordingHooks emits.
    # "query" is the run-outcome row; failure means the agent didn't
    # produce a final output or guardrails tripped → bad_answer is the
    # closest existing failure type (a real "no_output" type would be
    # better, but bad_answer already routes through promotion paths).
    # "tool_call" rows are recorded with outcome=no_result on tool
    # failure — treat as bad_answer for now (only fired when a tool
    # returns None or raises; otherwise marked success and not a regret).
    "query": "bad_answer",
    "tool_call": "bad_answer",
}


def propose_benchmark_candidate_from_karma(
    entry: "KarmaEntry",
    *,
    store: "AutotuneStore | None" = None,
):
    """Write an autotune ``BenchmarkCandidate`` derived from a Karma regret.

    Returns the created ``BenchmarkCandidate`` on success, or ``None``
    if the bridge skipped (not a regret, no lane mapping, no usable
    input text, duplicate, or store unavailable).

    The candidate lands as ``status=pending_triage`` and
    ``origin=real_failure``. An operator (or future LLM-driven triage)
    fills in ``expected_outputs`` / ``expected_properties`` / etc.,
    then promotes it into a benchmark pack with
    ``sb autotune benchmark promote``. From that point onward it joins
    the lane's evaluation runs and autotune can demonstrate measurable
    improvement against it.

    This function is best-effort: any internal failure is logged at
    debug level and returns ``None``. It must never raise into a Karma
    write path.
    """
    if not getattr(entry, "regret", False):
        return None
    lane = lane_for_action_type(entry.action_type)
    if lane is None:
        return None
    query = (entry.input_summary or "").strip()
    if not query:
        # No probe → can't replay → no candidate. Bridge skips silently.
        return None

    if store is None:
        store = _resolve_default_store()
    if store is None:
        return None

    try:
        from brain.autotune.benchmarks import BenchmarkManager
        from brain.autotune.schemas import BenchmarkCandidate
    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None

    dedupe_key = BenchmarkManager._dedupe_key(lane=lane, query=query, expected_refs=[])

    # Reject duplicates without raising — re-running the bridge on the
    # same regret should not multiply candidates.
    try:
        existing = store.find_benchmark_candidate_by_dedupe(lane=lane, dedupe_key=dedupe_key)
    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        existing = None
    if existing is not None:
        log.debug(
            "karma_bridge: benchmark candidate already exists for lane=%s key=%s",
            lane,
            dedupe_key,
        )
        return None

    failure_type = _FAILURE_TYPE_BY_ACTION.get(entry.action_type, "other")
    lesson = (entry.lesson or "").strip()
    review_notes = (
        f"Karma regret on action_type={entry.action_type}.\nLesson: {lesson or '<none recorded>'}"
    )
    severity = _severity_from_entry(entry)

    # Pass kernel-side context (yaml path + agent name) through so the
    # candidate carries enough info to be replayed against the *right*
    # kernel agent when the kernel_agent_prompt evaluator picks it up.
    # Survives promotion to BenchmarkCase via BenchmarkCase.metadata.
    entry_metadata = getattr(entry, "metadata", None) or {}
    candidate_metadata: dict[str, Any] = {
        "karma_action_id": entry.action_id,
        "karma_action_type": entry.action_type,
        "karma_trace_id": entry.trace_id,
        "karma_outcome": entry.outcome,
        "karma_confidence": entry.confidence,
        "karma_lesson": lesson or None,
        "karma_created_at": entry.created_at.isoformat()
        if hasattr(entry.created_at, "isoformat")
        else str(entry.created_at),
    }
    candidate_tags = ["karma_regret", entry.action_type, f"karma:{entry.action_id}"]
    kernel_path = entry_metadata.get("kernel_agent_yaml_path")
    if kernel_path:
        # Same normalization the IdeaRecord path gets — if the raw karma
        # path is absolute, store the *repo-relative* form on the
        # candidate so the evaluator can join workspace_root / path
        # without escaping the autotune worktree. The raw string is
        # preserved on a separate metadata key + the tag for operator
        # traceability.
        normalized_path = _normalize_kernel_path_for_target_files(kernel_path)
        if normalized_path:
            candidate_metadata["kernel_agent_yaml_path"] = normalized_path
        # Always keep the original — diagnostics, deduplication, audit.
        candidate_metadata["kernel_agent_yaml_path_raw"] = str(kernel_path)
        candidate_tags.append(f"kernel_agent_path:{kernel_path}")
    kernel_agent_name = entry_metadata.get("kernel_agent_name")
    if kernel_agent_name:
        candidate_metadata["kernel_agent_name"] = str(kernel_agent_name)
        candidate_tags.append(f"kernel_agent_name:{kernel_agent_name}")
    kernel_tool_name = entry_metadata.get("kernel_tool_name")
    if kernel_tool_name:
        candidate_metadata["kernel_tool_name"] = str(kernel_tool_name)

    import uuid

    try:
        candidate = BenchmarkCandidate(
            candidate_id=f"bc-karma-{uuid.uuid4().hex[:10]}",
            lane=lane,
            source="karma_regret",
            source_type="other",
            source_ref=entry.action_id,
            query=query,
            user_input=query,
            normalized_input=query.strip().lower(),
            origin="real_failure",
            enrichment_status="pending",
            failure_type=failure_type,  # type: ignore[arg-type]
            failure_reason=lesson or None,
            observed_output_summary=entry.output_summary or None,
            metadata=candidate_metadata,
            severity=severity,
            difficulty_score=float(severity),
            review_notes=review_notes,
            tags=candidate_tags,
            status="pending_triage",
            dedupe_key=dedupe_key,
            pack_suggestions=list(_DEFAULT_PACK_SUGGESTIONS),
        )
        store.save_benchmark_candidate(candidate)
    except Exception:  # noqa: BLE001
        log.debug("karma_bridge: benchmark candidate write failed", exc_info=True)
        return None

    return candidate


def _severity_from_entry(entry: "KarmaEntry") -> int:
    """Map (regret, confidence) → benchmark severity 1..5.

    A regret with high confidence ("we're sure this was wrong") is more
    severe than a low-confidence regret ("this might have been off").
    Confidence is in [0,1]; severity scales inversely *for non-regrets*
    but for regrets we trust the regret flag and weight by confidence.
    """
    confidence = float(entry.confidence or 0.0)
    if confidence >= 0.9:
        return 5
    if confidence >= 0.75:
        return 4
    if confidence >= 0.5:
        return 3
    if confidence >= 0.25:
        return 2
    return 1


__all__ = [
    "KARMA_ACTION_TO_LANE",
    "lane_for_action_type",
    "propose_idea_from_karma",
    "propose_benchmark_candidate_from_karma",
]

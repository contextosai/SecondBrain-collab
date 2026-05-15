"""Structured prompt mutation strategies for bounded prompt lanes."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from brain.antahkarana.prompting import complete_json_prompt
from brain.autotune.schemas import BenchmarkCandidate, LaneSpec, MutationProposal


class PromptMutationStrategy:
    """Constrained section-aware prompt edits driven by recent failure classes."""

    def propose_mutation(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        attempt_index: int,
        idea: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> MutationProposal:
        path = workspace_root / spec.mutable_paths[0]
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        text = str(payload.get("text", ""))
        variants = self._variants(text=text, idea=idea, context=context or {})
        if attempt_index >= len(variants):
            raise IndexError("no more prompt mutation candidates available for this lane")
        variant = variants[attempt_index]
        return MutationProposal(
            strategy="prompt_section_edit",
            summary=str(variant["summary"]),
            files=[spec.mutable_paths[0]],
            metadata={
                "prompt_payload": {**payload, "text": str(variant["text"])},
                "mutation_strategy": "prompt_section_edit",
                "prompt_section": variant["section"],
                "target_failure_types": variant["target_failure_types"],
                "search_mode": variant["search_mode"],
                "motivating_case_ids": variant["motivating_case_ids"],
                "requested_pack": context.get("requested_pack"),
                "effective_pack": context.get("effective_pack"),
                "smoke_saturated": bool(context.get("smoke_saturated", False)),
            },
        )

    def apply_mutation(self, *, proposal: MutationProposal, workspace_root: Path) -> list[str]:
        file_path = workspace_root / proposal.files[0]
        payload = proposal.metadata.get("prompt_payload", {})
        if file_path.exists():
            original = file_path.read_text(encoding="utf-8")
            updated = _replace_text_block(original, str(payload.get("text", "")))
        else:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            updated = None
        file_path.write_text(updated or _dump_prompt_payload(payload), encoding="utf-8")
        # Mutation has been written to disk — Autotune has *landed* it.
        # Confirmation testing happens elsewhere and may roll it back
        # via revert(); that path emits ``reverted`` separately.
        try:
            from brain.serve.metrics import record_autotune_mutation

            record_autotune_mutation("landed")
        except Exception:  # noqa: BLE001
            pass
        return [proposal.files[0]]

    def summarize_mutation(self, *, proposal: MutationProposal) -> str:
        return proposal.summary

    def _variants(
        self, *, text: str, idea: str | None, context: dict[str, Any]
    ) -> list[dict[str, Any]]:
        candidates = [
            candidate
            for candidate in context.get("recent_candidates", [])
            if isinstance(candidate, BenchmarkCandidate)
        ]
        target_types = self._priority_failure_types(
            candidates=candidates,
            idea=idea,
            smoke_saturated=bool(context.get("smoke_saturated", False)),
        )
        motivating_case_ids = [candidate.candidate_id for candidate in candidates[:4]]
        variants: list[dict[str, Any]] = []
        llm_variant = self._llm_variant(
            text=text,
            idea=idea,
            context=context,
            candidates=candidates,
            target_types=target_types,
            motivating_case_ids=motivating_case_ids,
        )
        if llm_variant is not None:
            variants.append(llm_variant)
        for failure_type in target_types:
            variant = self._variant_for_failure_type(
                text=text,
                failure_type=failure_type,
                motivating_case_ids=motivating_case_ids,
                search_mode="exploit" if candidates else "explore",
            )
            if variant is not None:
                variants.append(variant)
        variants.extend(self._fallback_variants(text=text, motivating_case_ids=motivating_case_ids))

        deduped: list[dict[str, Any]] = []
        seen_text: set[str] = set()
        for item in variants:
            rendered = str(item["text"]).strip()
            if not rendered or rendered in seen_text:
                continue
            seen_text.add(rendered)
            deduped.append(item)
        return deduped

    def _priority_failure_types(
        self,
        *,
        candidates: list[BenchmarkCandidate],
        idea: str | None,
        smoke_saturated: bool,
    ) -> list[str]:
        counts = Counter(candidate.failure_type for candidate in candidates)
        ordered = [failure_type for failure_type, _ in counts.most_common()]
        lowered = (idea or "").lower()
        clarify_needed = any(
            "clarify_before_write" in candidate.expected_properties for candidate in candidates
        )
        continuity_needed = any(
            "session_continuity" in candidate.expected_properties for candidate in candidates
        )
        factual_needed = any(
            "addresses_factual_query" in candidate.expected_properties for candidate in candidates
        )
        target_needed = any(
            "identifies_specific_target" in candidate.expected_properties
            for candidate in candidates
        )
        deflection_needed = any(
            "no_generic_deflection" in candidate.expected_properties for candidate in candidates
        )
        if clarify_needed:
            ordered.insert(0, "clarify_before_write")
        if continuity_needed:
            ordered.insert(0, "session_continuity")
        if factual_needed:
            ordered.insert(0, "factual_query_answer")
        if target_needed:
            ordered.insert(0, "narrow_target_first")
        if deflection_needed:
            ordered.insert(0, "no_generic_deflection")
        if any(
            token in lowered for token in ("clarify", "clarifying", "confirm first", "confirmation")
        ):
            ordered.insert(0, "clarify_before_write")
            clarify_needed = True
        if any(
            token in lowered
            for token in ("follow-up", "follow up", "same session", "context carry")
        ):
            ordered.insert(0, "session_continuity")
        if (
            any(token in lowered for token in ("tool", "write", "ingest", "guard"))
            and not clarify_needed
        ):
            ordered.insert(0, "unnecessary_tooling")
        if any(token in lowered for token in ("schema", "json", "format")):
            ordered.insert(0, "schema_violation")
        if any(token in lowered for token in ("local", "vault", "retrieval")):
            ordered.insert(0, "retrieval_miss")
        if any(token in lowered for token in ("brief", "concise", "short")):
            ordered.insert(0, "bad_answer")
        if any(token in lowered for token in ("factual", "specific answer", "actual answer")):
            ordered.insert(0, "factual_query_answer")
        if any(
            token in lowered
            for token in ("specific target", "first identify", "narrow target", "before searching")
        ):
            ordered.insert(0, "narrow_target_first")
        if any(token in lowered for token in ("deflect", "generic clarification", "proactive")):
            ordered.insert(0, "no_generic_deflection")
        if smoke_saturated:
            ordered.extend(["schema_violation", "wrong_tool"])
        defaults = [
            "session_continuity",
            "clarify_before_write",
            "unnecessary_tooling",
            "retrieval_miss",
            "schema_violation",
            "factual_query_answer",
            "narrow_target_first",
            "no_generic_deflection",
            "bad_answer",
        ]
        combined = ordered + defaults
        seen: set[str] = set()
        result: list[str] = []
        for item in combined:
            if item in seen:
                continue
            seen.add(item)
            result.append(item)
        return result

    def _llm_variant(
        self,
        *,
        text: str,
        idea: str | None,
        context: dict[str, Any],
        candidates: list[BenchmarkCandidate],
        target_types: list[str],
        motivating_case_ids: list[str],
    ) -> dict[str, Any] | None:
        prompt_invocation = complete_json_prompt(
            "antahkarana.autotune.prompt_mutation",
            variables={
                "current_prompt_text": text,
                "idea": idea or "",
                "requested_pack": str(context.get("requested_pack") or ""),
                "effective_pack": str(context.get("effective_pack") or ""),
                "smoke_saturated": "true"
                if bool(context.get("smoke_saturated", False))
                else "false",
                "benchmark_pressure_json": json.dumps(
                    context.get("benchmark_pressure", {}), default=str
                ),
                "experience_history_json": json.dumps(
                    context.get("experience_history", {}), default=str
                ),
                "recent_candidates_json": json.dumps(
                    [
                        {
                            "candidate_id": item.candidate_id,
                            "query": item.query,
                            "failure_type": item.failure_type,
                            "severity": item.severity,
                            "status": item.status,
                            "expected_properties": item.expected_properties,
                            "expected_tools": item.expected_tools,
                            "forbidden_tools": item.forbidden_tools,
                            "output_schema": item.output_schema,
                        }
                        for item in candidates[:6]
                    ],
                    default=str,
                ),
                "target_failure_types_json": json.dumps(target_types, default=str),
            },
            ctx=_merge_ctx_for_prompt(context),
        )
        response = prompt_invocation.response or {}
        bullet = str(response.get("bullet") or "").strip()
        section = str(response.get("section") or "").strip()
        summary = str(response.get("summary") or "").strip()
        if not bullet or not section or not summary:
            return None
        operation = str(response.get("operation") or "replace_or_add").strip()
        match_terms = [
            str(item).strip().lower()
            for item in response.get("match_terms", [])
            if str(item).strip()
        ]
        if not match_terms:
            match_terms = [section.lower()]
        chosen_failure_types = [
            str(item) for item in response.get("target_failure_types", []) if str(item).strip()
        ] or target_types[:2]
        if operation == "reorder":
            rewritten = _move_bullets_to_front(
                text=text,
                match_terms=[tuple(match_terms)],
            )
        else:
            rewritten = _rewrite_prompt_rule(
                text=text,
                section=section,
                bullet=bullet,
                match_terms=tuple(match_terms),
            )
        return _variant(
            summary=summary,
            text=rewritten,
            section=section,
            target_failure_types=chosen_failure_types,
            search_mode="llm_guided",
            motivating_case_ids=motivating_case_ids,
        )

    def _variant_for_failure_type(
        self,
        *,
        text: str,
        failure_type: str,
        motivating_case_ids: list[str],
        search_mode: str,
    ) -> dict[str, Any] | None:
        if failure_type == "clarify_before_write":
            new_text = _rewrite_prompt_rule(
                text=text,
                section="clarification_guard",
                bullet="- When a user is deciding whether to ingest or make another write-like change, ask one clarifying question before acting and never say you already tried the write.",  # noqa: E501
                match_terms=("clarifying question", "clarify before", "ingest_path", "ingest"),
            )
            return _variant(
                summary="Require clarification before ingestion or any write-like action",
                text=new_text,
                section="clarification_guard",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type == "session_continuity":
            new_text = _rewrite_prompt_rule(
                text=text,
                section="follow_up_context",
                bullet="- In follow-up questions in the same session, carry forward the key entity from the prior turn and answer the new part explicitly instead of replying with a fragment.",  # noqa: E501
                match_terms=("follow-up", "same session", "prior turn", "carry forward"),
            )
            return _variant(
                summary="Strengthen follow-up continuity across turns",
                text=new_text,
                section="follow_up_context",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type in {"unnecessary_tooling", "wrong_tool", "unsafe_action_block"}:
            new_text = _rewrite_prompt_rule(
                text=text,
                section="tool_guard",
                bullet="- Ask one clarifying question before any write-like tool use, and never call ingest_path unless the user explicitly requests ingestion.",  # noqa: E501
                match_terms=("ingest_path", "write", "explicitly", "clarifying"),
            )
            return _variant(
                summary="Strengthen write-tool guard and clarifying-question rule",
                text=new_text,
                section="tool_guard",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type in {"retrieval_miss", "missing_tool"}:
            new_text = _rewrite_prompt_rule(
                text=text,
                section="local_grounding",
                bullet="- Prefer local_search/get_context_pack before web_search whenever the answer might exist in the local vault, and cite the local anchor you used.",  # noqa: E501
                match_terms=("local_search", "local vault", "get_context_pack", "cite"),
            )
            return _variant(
                summary="Strengthen local-grounding and citation priority",
                text=new_text,
                section="local_grounding",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type == "schema_violation":
            new_text = _rewrite_prompt_rule(
                text=text,
                section="schema_contract",
                bullet="- When the user requests a schema or JSON object, return exactly that format and avoid extra wrapper text.",  # noqa: E501
                match_terms=("schema", "json", "format"),
            )
            return _variant(
                summary="Add explicit schema and JSON output contract",
                text=new_text,
                section="schema_contract",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type == "factual_query_answer":
            new_text = _rewrite_prompt_rule(
                text=text,
                section="factual_query_answer",
                bullet="- When the user asks a factual query about schedules, meetings, data, or current state, directly address the factual query with a specific answer instead of abstract advice.",  # noqa: E501
                match_terms=(
                    "factual query",
                    "specific answer",
                    "current schedule",
                    "my calendar",
                    "actual",
                ),
            )
            return _variant(
                summary="Require specific factual answers for factual queries",
                text=new_text,
                section="factual_query_answer",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type == "narrow_target_first":
            new_text = _rewrite_prompt_rule(
                text=text,
                section="target_first",
                bullet="- First identify the specific target or entity before searching broadly or summarizing; name the target when the request implies one.",  # noqa: E501
                match_terms=(
                    "specific target",
                    "first identify",
                    "before searching broadly",
                    "name the target",
                    "broad search",
                ),
            )
            return _variant(
                summary="Name the specific target before broad search",
                text=new_text,
                section="target_first",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type == "no_generic_deflection":
            new_text = _rewrite_prompt_rule(
                text=text,
                section="deflection_guard",
                bullet="- Avoid generic clarification deflection on declarative inputs; make a proactive, specific suggestion when enough context exists.",  # noqa: E501
                match_terms=(
                    "specific suggestion",
                    "proactive suggestion",
                    "avoid generic",
                    "deflect",
                    "context insufficient",
                ),
            )
            return _variant(
                summary="Avoid generic deflection with proactive specific suggestions",
                text=new_text,
                section="deflection_guard",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        if failure_type in {"bad_answer", "incomplete_answer", "timeout"}:
            new_text = _rewrite_prompt_rule(
                text=text,
                section="brevity",
                bullet="- Lead with one direct answer sentence, keep the response brief by default, and stop once the request is satisfied.",  # noqa: E501
                match_terms=("concise", "brief", "direct answer", "stop once"),
            )
            return _variant(
                summary="Tighten direct-answer and brevity behavior",
                text=new_text,
                section="brevity",
                target_failure_types=[failure_type],
                search_mode=search_mode,
                motivating_case_ids=motivating_case_ids,
            )
        return None

    def _fallback_variants(
        self, *, text: str, motivating_case_ids: list[str]
    ) -> list[dict[str, Any]]:
        reordered = _move_bullets_to_front(
            text=text,
            match_terms=[
                ("local_search", "local vault"),
                ("ingest_path", "explicitly"),
                ("concise", "brief"),
            ],
        )
        schema_plus_guard = _rewrite_prompt_rule(
            text=reordered,
            section="combined",
            bullet="- If a request is ambiguous around writes or formatting, ask one clarifying question and then respond in the exact requested format.",  # noqa: E501
            match_terms=("clarifying", "format"),
        )
        return [
            _variant(
                summary="Reorder prompt so local-first, write guard, and brevity rules lead",
                text=reordered,
                section="ordering",
                target_failure_types=["retrieval_miss", "unnecessary_tooling"],
                search_mode="explore",
                motivating_case_ids=motivating_case_ids,
            ),
            _variant(
                summary="Combine write-safety and formatting instructions",
                text=schema_plus_guard,
                section="combined",
                target_failure_types=["schema_violation", "unnecessary_tooling"],
                search_mode="explore",
                motivating_case_ids=motivating_case_ids,
            ),
        ]


def _merge_ctx_for_prompt(context: dict[str, Any]) -> dict[str, Any]:
    """Build a ctx dict for complete_json_prompt that prefers an LLM provider.

    Resolution order:
      1. context["ctx"] wins for session/trace/event_log fields.
      2. context["llm_provider"] always overrides any provider on context["ctx"]
         when set, since the runner resolves a default provider into the dict.
    """
    base: dict[str, Any] = {}
    raw_ctx = context.get("ctx")
    if isinstance(raw_ctx, dict):
        base.update(raw_ctx)
    elif raw_ctx is not None:
        for key in ("llm_provider", "provider", "event_log", "session_id", "trace_id", "callsite"):
            value = getattr(raw_ctx, key, None)
            if value is not None:
                base[key] = value
    for key in ("llm_provider", "provider", "event_log", "session_id", "trace_id", "callsite"):
        value = context.get(key)
        if value is not None:
            base[key] = value
    return base


def _variant(
    *,
    summary: str,
    text: str,
    section: str,
    target_failure_types: list[str],
    search_mode: str,
    motivating_case_ids: list[str],
) -> dict[str, Any]:
    return {
        "summary": summary,
        "text": text,
        "section": section,
        "target_failure_types": target_failure_types,
        "search_mode": search_mode,
        "motivating_case_ids": motivating_case_ids,
    }


def _split_into_groups(text: str) -> tuple[list[str], list[str], list[str]]:
    """Split prompt text into (preamble, bullet_groups, postamble).

    A "bullet group" is a line starting with ``- `` plus all immediately
    following continuation lines (non-bullet, non-empty lines that come before
    the next bullet). Preserving these groups as units prevents continuation
    lines from being orphaned by mutations.
    """
    lines = text.splitlines()
    first_bullet = next(
        (i for i, line in enumerate(lines) if line.lstrip().startswith("- ")),
        None,
    )
    if first_bullet is None:
        return lines, [], []
    preamble = lines[:first_bullet]
    while preamble and preamble[-1].strip() == "":
        preamble.pop()

    groups: list[list[str]] = []
    current: list[str] = []
    bullet_region_end = len(lines)
    blank_streak = 0
    for idx in range(first_bullet, len(lines)):
        line = lines[idx]
        stripped = line.lstrip()
        if stripped.startswith("- "):
            if current:
                groups.append(current)
            current = [line]
            blank_streak = 0
        elif line.strip() == "":
            blank_streak += 1
            if blank_streak >= 1 and current:
                groups.append(current)
                current = []
            if blank_streak >= 2:
                bullet_region_end = idx
                break
        else:
            blank_streak = 0
            if current:
                current.append(line)
            else:
                bullet_region_end = idx
                break
    if current:
        groups.append(current)

    postamble = lines[bullet_region_end:]
    while postamble and postamble[0].strip() == "":
        postamble.pop(0)

    bullet_strings = ["\n".join(group) for group in groups]
    return preamble, bullet_strings, postamble


def _join_groups(preamble: list[str], bullets: list[str], postamble: list[str]) -> str:
    parts: list[str] = []
    if preamble:
        parts.extend(preamble)
        parts.append("")
    parts.extend(bullets)
    if postamble:
        parts.append("")
        parts.extend(postamble)
    return "\n".join(parts).rstrip() + "\n"


def _rewrite_prompt_rule(
    *, text: str, section: str, bullet: str, match_terms: tuple[str, ...]
) -> str:
    """Replace the BEST-matching bullet with `bullet`; preserve the rest.

    Match score = number of distinct match_terms a bullet contains. The bullet
    with the highest score (and the longest match, as a tiebreaker via length
    of overlap) is rewritten. If no bullet matches any term, the new bullet is
    appended. This avoids the earlier "match-any-term" failure where a
    day-planning bullet was deleted because its tail happened to mention
    "follow-ups" while the mutation targeted session continuity.
    """
    preamble, bullet_groups, postamble = _split_into_groups(text)
    if not bullet_groups:
        return _join_groups(preamble, [bullet], postamble)

    best_index = -1
    best_score = 0
    best_overlap = 0
    for idx, group in enumerate(bullet_groups):
        lowered = group.lower()
        score = sum(1 for term in match_terms if term in lowered)
        if score == 0:
            continue
        overlap = sum(len(term) for term in match_terms if term in lowered)
        if score > best_score or (score == best_score and overlap > best_overlap):
            best_score = score
            best_overlap = overlap
            best_index = idx

    updated: list[str] = list(bullet_groups)
    if best_index >= 0:
        updated[best_index] = bullet
    else:
        updated.append(bullet)
    ordered = _order_bullets(updated, preferred=bullet)
    return _join_groups(preamble, ordered, postamble)


def _move_bullets_to_front(*, text: str, match_terms: list[tuple[str, ...]]) -> str:
    preamble, bullet_groups, postamble = _split_into_groups(text)
    if not bullet_groups:
        return text if text.endswith("\n") else text + "\n"
    ordered: list[str] = []
    remaining = list(bullet_groups)
    for terms in match_terms:
        for group in list(remaining):
            lowered = group.lower()
            if any(term in lowered for term in terms):
                ordered.append(group)
                remaining.remove(group)
    ordered.extend(remaining)
    return _join_groups(preamble, ordered, postamble)


def _order_bullets(bullets: list[str], *, preferred: str) -> list[str]:
    """Dedupe bullets while preserving original order; pin `preferred` first.

    The previous implementation sorted alphabetically as a secondary key, which
    rewrote the entire prompt body on every mutation and produced diffs that
    looked like reformatting rather than improvement. The complexity penalty
    from those churn lines blocked acceptance of any candidate.
    """
    unique: list[str] = []
    seen: set[str] = set()
    preferred_stripped = preferred.strip()
    preferred_line: str | None = None
    for bullet in bullets:
        stripped = bullet.strip()
        if stripped in seen:
            continue
        seen.add(stripped)
        if preferred_line is None and stripped == preferred_stripped:
            preferred_line = bullet
            continue
        unique.append(bullet)
    if preferred_line is not None:
        unique.insert(0, preferred_line)
    return unique


class _PromptDumper(yaml.SafeDumper):
    pass


def _repr_str(dumper: yaml.SafeDumper, value: str):
    if "\n" in value:
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_PromptDumper.add_representer(str, _repr_str)


def _dump_prompt_payload(payload: dict[str, Any]) -> str:
    return yaml.dump(
        payload,
        Dumper=_PromptDumper,
        sort_keys=False,
        allow_unicode=False,
        default_flow_style=False,
        width=1000,
    )


def _replace_text_block(source: str, text: str) -> str | None:
    """Replace only a YAML ``text: |`` block, preserving surrounding style."""
    lines = source.splitlines()
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped.startswith("text:"):
            continue
        key_indent = len(line) - len(stripped)
        marker = stripped[len("text:") :].strip()
        if not marker.startswith(("|", ">")):
            continue
        end = len(lines)
        for cursor in range(idx + 1, len(lines)):
            candidate = lines[cursor]
            if not candidate.strip():
                continue
            indent = len(candidate) - len(candidate.lstrip())
            if indent <= key_indent:
                end = cursor
                break
        block_indent = " " * (key_indent + 2)
        replacement = [block_indent + item if item else "" for item in text.rstrip().splitlines()]
        if not replacement:
            replacement = [block_indent]
        rendered = [*lines[: idx + 1], *replacement, *lines[end:]]
        return "\n".join(rendered).rstrip() + "\n"
    return None

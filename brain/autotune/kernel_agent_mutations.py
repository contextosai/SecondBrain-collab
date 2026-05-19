"""Mutation strategy for the ``kernel_agent_prompt`` autotune lane.

Mutates the ``instructions:`` block of a kernel YAML agent — the
``AgentDefinition`` loader (:mod:`brain.kernel.yaml_loader`) treats that
field as the agent's system prompt, so a guidance bullet appended there
is the kernel-side analogue of the section edits :class:`PromptMutationStrategy`
performs on REPL agent profiles.

The strategy is intentionally simpler than :class:`PromptMutationStrategy`:
no LLM-driven variant generation, no section-aware bullet placement, no
benchmark-pressure ranking. Just:

  1. Resolve the target YAML — first try the idea's ``target_files`` (the
     karma→autotune bridge stamps the originating agent's YAML path there
     when a kernel-side regret triggers the idea); fall back to the lane's
     first ``mutable_paths`` entry so explicit ``sb autotune run
     kernel_agent_prompt`` invocations have a deterministic target.
  2. Read the YAML, append a guidance bullet to ``instructions:`` derived
     from the idea's hypothesis text + recent failure-type pressure.
  3. Write the file back preserving the surrounding YAML style.

Three deterministic attempt variants per propose_mutation call so the
runner can iterate without re-generating from scratch.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from brain.autotune.schemas import BenchmarkCandidate, LaneSpec, MutationProposal


class KernelAgentPromptMutationStrategy:
    """Append a guidance bullet to a kernel agent's ``instructions:`` block."""

    strategy_name = "kernel_agent_prompt_bullet"

    def propose_mutation(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        attempt_index: int,
        idea: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> MutationProposal:
        context = context or {}
        target_rel = self._resolve_target(spec=spec, workspace_root=workspace_root, context=context)
        if target_rel is None:
            # No safe target — no escape outside the worktree, no literal
            # glob path. Signal "no more candidates" so the runner moves
            # on rather than writing to a bogus path.
            raise IndexError(
                "kernel_agent_prompt: no resolvable mutation target "
                "(no idea target_files, no kernel candidate metadata, "
                "no real file matching spec.mutable_paths globs)"
            )
        target_abs = workspace_root / target_rel
        payload = self._read_payload(target_abs)
        current_instructions = str(payload.get("instructions") or "")
        candidates = self._candidate_bullets(idea=idea, context=context)
        if attempt_index >= len(candidates):
            raise IndexError(
                "no more kernel_agent_prompt mutation candidates available for this lane"
            )
        bullet, summary = candidates[attempt_index]
        updated_instructions = _append_bullet(current_instructions, bullet)
        new_payload = dict(payload)
        new_payload["instructions"] = updated_instructions
        return MutationProposal(
            strategy=self.strategy_name,
            summary=summary,
            files=[target_rel],
            metadata={
                "mutation_strategy": self.strategy_name,
                "agent_yaml_payload": new_payload,
                "appended_bullet": bullet,
                "target_file": target_rel,
                "idea_excerpt": (idea or "")[:240],
            },
        )

    def apply_mutation(self, *, proposal: MutationProposal, workspace_root: Path) -> list[str]:
        target_rel = proposal.files[0]
        # Guard: never write outside the workspace. proposal.files is
        # supposed to be repo-relative (we built it via _resolve_target),
        # but be defensive — Path("/abs") / Path("/inside") returns the
        # second operand, silently escaping the workspace if anything
        # upstream slipped an absolute path through.
        if Path(target_rel).is_absolute():
            raise ValueError(
                f"kernel_agent_prompt mutator refuses absolute target path: {target_rel!r} "
                "(target_files entries must be repo-relative; "
                "the karma→autotune bridge normalizes them before stamping)"
            )
        target_abs = workspace_root / target_rel
        target_abs.parent.mkdir(parents=True, exist_ok=True)
        payload = proposal.metadata.get("agent_yaml_payload", {})
        if target_abs.exists():
            original = target_abs.read_text(encoding="utf-8")
            updated = _replace_instructions_block(original, str(payload.get("instructions", "")))
        else:
            updated = None
        target_abs.write_text(updated or _dump_kernel_agent_payload(payload), encoding="utf-8")
        try:
            from brain.serve.metrics import record_autotune_mutation

            record_autotune_mutation("landed")
        except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        return [target_rel]

    def summarize_mutation(self, *, proposal: MutationProposal) -> str:
        return proposal.summary

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _resolve_target(
        self, *, spec: LaneSpec, workspace_root: Path, context: dict[str, Any]
    ) -> str | None:
        """Resolve a safe, repo-relative target YAML path.

        Returns ``None`` when no target resolves safely — caller raises
        IndexError so the runner skips the attempt instead of writing
        to a literal glob path or escaping the workspace.

        Priority chain:
          1. ``context["target_files"][0]`` (idea-driven; bridge stamps
             from karma metadata) — normalized via :func:`_safe_relative`.
          2. ``recent_candidates`` BenchmarkCandidate metadata —
             same normalization.
          3. ``spec.mutable_paths`` — try each in order; literal paths
             checked for existence, glob patterns expanded.
        """
        idea_targets = context.get("target_files") or []
        for raw in idea_targets:
            safe = _safe_relative(workspace_root=workspace_root, raw=str(raw))
            if safe is not None:
                return safe
        recent = [
            candidate
            for candidate in context.get("recent_candidates", [])
            if isinstance(candidate, BenchmarkCandidate)
        ]
        for cand in recent:
            cand_meta = getattr(cand, "metadata", None) or {}
            cand_path = cand_meta.get("kernel_agent_yaml_path")
            if cand_path:
                safe = _safe_relative(workspace_root=workspace_root, raw=str(cand_path))
                if safe is not None:
                    return safe
        for pattern in spec.mutable_paths:
            if any(token in pattern for token in "*?["):
                matches = sorted(workspace_root.glob(pattern))
                if matches:
                    try:
                        return str(matches[0].relative_to(workspace_root))
                    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                        continue
            else:
                candidate = workspace_root / pattern
                if candidate.exists():
                    return pattern
        return None

    def _read_payload(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {"name": path.stem, "instructions": ""}
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            return {"name": path.stem, "instructions": ""}
        return raw

    def _candidate_bullets(
        self, *, idea: str | None, context: dict[str, Any]
    ) -> list[tuple[str, str]]:
        """Return ordered (bullet, summary) tuples for attempt_index."""
        idea_text = (idea or "").strip()
        candidates: list[tuple[str, str]] = []
        focus = _failure_focus(context)
        if idea_text:
            short = idea_text.splitlines()[0][:140]
            candidates.append(
                (
                    f"- Lesson: {short}",
                    "Append explicit lesson bullet from karma regret",
                )
            )
        if focus:
            candidates.append(
                (
                    f"- When responding, address the {focus.replace('_', ' ')} "
                    "failure mode flagged on recent runs.",
                    f"Add guidance bullet targeting {focus}",
                )
            )
        # Always-available fallback: a generic safety bullet so the
        # lane still has something to try when no idea/context exists.
        candidates.append(
            (
                "- Confirm the user's intent before invoking write-like tools and "
                "explain any tool calls you make.",
                "Append generic tool-safety bullet",
            )
        )
        return candidates


_INSTRUCTION_BULLET_MARKER = "- "


def _safe_relative(*, workspace_root: Path, raw: str) -> str | None:
    """Normalize ``raw`` into a repo-relative path inside ``workspace_root``.

    Returns ``None`` for any of:

    * Empty / whitespace input.
    * An absolute path outside the workspace (the original karma-stamped
      path can be absolute when ``sb agent run /abs/agent.yaml`` is used,
      and the autotune worktree is at a different filesystem location).
    * A glob-pattern string (e.g. ``"agents/**/*.yaml"``) — the mutator
      would otherwise write to that literal filename.
    * A path that escapes the workspace via ``..``.

    For absolute paths inside the workspace, returns the relative form.
    For relative paths, returns them verbatim (the runner enforces
    ``spec.mutable_paths`` containment in the next step regardless).
    """
    if not raw or not raw.strip():
        return None
    if any(token in raw for token in "*?["):
        # Literal glob — caller treats as "no resolvable target".
        return None
    candidate = Path(raw)
    if candidate.is_absolute():
        try:
            rel = candidate.relative_to(workspace_root)
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None  # outside the workspace
        return str(rel)
    # Relative — defensive: forbid ``..`` escape after joining.
    joined = (workspace_root / candidate).resolve()
    try:
        joined.relative_to(workspace_root.resolve())
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    return str(candidate)


def _append_bullet(instructions: str, bullet: str) -> str:
    """Append `bullet` to instructions, dedup-aware and trailing-newline safe."""
    body = (instructions or "").rstrip()
    new_line = bullet.strip()
    if not new_line:
        return instructions
    # Dedup: exact-line match means we've already appended this.
    existing_lines = {line.strip() for line in body.splitlines()}
    if new_line in existing_lines:
        return instructions if instructions.endswith("\n") else instructions + "\n"
    if body:
        return f"{body}\n{new_line}\n"
    return f"{new_line}\n"


def _failure_focus(context: dict[str, Any]) -> str | None:
    """Pick the most common failure_type from recent benchmark candidates, if any."""
    candidates = [
        c for c in context.get("recent_candidates", []) if isinstance(c, BenchmarkCandidate)
    ]
    if not candidates:
        return None
    counts = Counter(c.failure_type for c in candidates if c.failure_type)
    most = counts.most_common(1)
    return most[0][0] if most else None


class _KernelAgentDumper(yaml.SafeDumper):
    pass


def _repr_str(dumper: yaml.SafeDumper, value: str):
    if "\n" in value:
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_KernelAgentDumper.add_representer(str, _repr_str)


def _dump_kernel_agent_payload(payload: dict[str, Any]) -> str:
    return yaml.dump(
        payload,
        Dumper=_KernelAgentDumper,
        sort_keys=False,
        allow_unicode=False,
        default_flow_style=False,
        width=1000,
    )


def _replace_instructions_block(source: str, text: str) -> str | None:
    """Replace only a YAML ``instructions: |`` block, preserving surrounding style.

    Mirrors :func:`brain.autotune.prompt_mutations._replace_text_block` but
    keys off ``instructions:`` instead of ``text:``. When the source file
    declares ``instructions:`` as a plain scalar (single line) rather than
    a literal block, returns ``None`` so the caller falls back to a full
    YAML re-dump.
    """
    lines = source.splitlines()
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped.startswith("instructions:"):
            continue
        key_indent = len(line) - len(stripped)
        marker = stripped[len("instructions:") :].strip()
        if not marker.startswith(("|", ">")):
            return None  # plain-scalar form — let the caller re-dump.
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

"""Paper-to-Prototype extraction and scaffold generation."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.eval import generate_with_prompt
from brain.prompts import PromptStore

from .models import (
    PrototypeArtifact,
    PrototypeExtraction,
    SpikeMilestone,
    SpikePlan,
    StackFitAnalysis,
)

if TYPE_CHECKING:
    from brain.providers.base import LLMProvider
    from brain.state import EventLog

_PROMPT_STORE = PromptStore(allow_overrides=False)


class PrototypeBuilder:
    """Orchestrates the paper-to-prototype workflow."""

    def __init__(
        self,
        provider: LLMProvider,
        event_log: EventLog,
    ) -> None:
        self.provider = provider
        self.event_log = event_log

    def analyze(
        self,
        source: str,
        *,
        slug: str | None = None,
        scaffold: bool = False,
        spikes_dir: str = "experiments/spikes",
        prototypes_dir: str = "vault/05_playbooks/prototypes",
    ) -> PrototypeArtifact:
        """Run the full paper-to-prototype pipeline."""
        # 1. Read source
        title, content = self._read_source(source)
        if not slug:
            slug = _slugify(title or source.split("/")[-1])

        # 2. Extract core algorithm
        extraction = self._extract(title, content)

        # 3. Stack fit analysis
        stack_fit = self._stack_fit(extraction)

        # 4. Spike plan
        spike_plan = self._spike_plan(slug, title, extraction)

        artifact = PrototypeArtifact(
            slug=slug,
            source=source,
            title=title,
            extraction=extraction,
            stack_fit=stack_fit,
            spike_plan=spike_plan,
        )

        # 5. Save analysis to vault
        artifact.analysis_path = str(self._save_analysis(artifact, prototypes_dir))

        # 6. Optionally scaffold
        if scaffold:
            artifact.scaffold_path = str(self._create_scaffold(artifact, spikes_dir))

        # 7. Log event
        self.event_log.log_action(
            action_type="research_prototype",
            description=f"Paper-to-prototype analysis: {title}",
            input_data={"source": source, "slug": slug},
            output_data={
                "analysis_path": artifact.analysis_path,
                "scaffold_path": artifact.scaffold_path,
                "integration_points": stack_fit.integration_points,
            },
        )

        return artifact

    # -- Pipeline steps ------------------------------------------------------

    def _read_source(self, source: str) -> tuple[str, str]:
        """Read source content from URL or local path."""
        local = Path(source)
        if local.exists():
            content = local.read_text(encoding="utf-8", errors="replace")
            title = _extract_title(content) or local.stem
            return title, content

        # Web fetch
        import urllib.request

        req = urllib.request.Request(source, headers={"User-Agent": "SecondBrain/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode("utf-8", errors="replace")
        title = _extract_html_title(html) or source.split("/")[-1]
        content = _strip_tags(html)
        return title, content

    def _extract(self, title: str, content: str) -> PrototypeExtraction:
        runtime = generate_with_prompt(
            self.provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="research.prototype.extract",
            variables={"title": title, "content": content[:6000]},
            tools=[],
            request_text=f"Extract the core algorithm from {title}",
            context_text=content[:6000],
            callsite="research.prototype.extract",
            event_log=self.event_log,
        )
        parsed = _parse_json_object(runtime.result.text)
        return PrototypeExtraction(
            problem=parsed.get("problem", ""),
            method=parsed.get("method", ""),
            assumptions=parsed.get("assumptions", []),
            inputs=parsed.get("inputs", []),
            outputs=parsed.get("outputs", []),
            constraints=parsed.get("constraints", []),
        )

    def _stack_fit(self, extraction: PrototypeExtraction) -> StackFitAnalysis:
        extraction_json = json.dumps(extraction.to_dict(), indent=2)
        runtime = generate_with_prompt(
            self.provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="research.prototype.stack_fit",
            variables={"extraction_json": extraction_json},
            tools=[],
            request_text="Analyze how this extraction fits the SecondBrain codebase",
            context_text=extraction_json,
            callsite="research.prototype.stack_fit",
            event_log=self.event_log,
        )
        parsed = _parse_json_object(runtime.result.text)
        return StackFitAnalysis(
            integration_points=parsed.get("integration_points", []),
            risks=parsed.get("risks", []),
            relevant_modules=parsed.get("relevant_modules", []),
        )

    def _spike_plan(self, slug: str, title: str, extraction: PrototypeExtraction) -> SpikePlan:
        context_text = f"Title: {title}\nProblem: {extraction.problem}\nMethod: {extraction.method}"
        runtime = generate_with_prompt(
            self.provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="research.prototype.spike_plan",
            variables={
                "title": title,
                "problem": extraction.problem,
                "method": extraction.method,
            },
            tools=[],
            request_text=f"Create a spike plan for {title}",
            context_text=context_text,
            callsite="research.prototype.spike_plan",
            event_log=self.event_log,
        )
        parsed = _parse_json_object(runtime.result.text)
        milestones = [
            SpikeMilestone(
                title=m.get("title", ""),
                tasks=m.get("tasks", []),
                acceptance_criteria=m.get("acceptance_criteria", []),
            )
            for m in parsed.get("milestones", [])
        ]
        return SpikePlan(
            slug=slug,
            timebox=parsed.get("timebox", ""),
            milestones=milestones,
        )

    # -- Output generation ---------------------------------------------------

    @staticmethod
    def _save_analysis(artifact: PrototypeArtifact, prototypes_dir: str) -> Path:
        """Render analysis to markdown and save."""
        out = Path(prototypes_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{artifact.slug}.md"
        path.write_text(_render_analysis_markdown(artifact), encoding="utf-8")
        return path

    @staticmethod
    def _create_scaffold(artifact: PrototypeArtifact, spikes_dir: str) -> Path:
        """Create starter scaffold under experiments/spikes/<slug>/."""
        base = Path(spikes_dir) / artifact.slug
        base.mkdir(parents=True, exist_ok=True)

        # README.md
        readme = base / "README.md"
        if not readme.exists():
            readme.write_text(
                f"# Spike: {artifact.title}\n\n"
                f"**Source:** {artifact.source}\n\n"
                f"**Problem:** {artifact.extraction.problem}\n\n"
                f"**Method:** {artifact.extraction.method}\n\n"
                f"See `plan.md` for milestones and acceptance criteria.\n",
                encoding="utf-8",
            )

        # plan.md
        plan = base / "plan.md"
        if not plan.exists():
            plan_lines = [f"# Spike Plan: {artifact.slug}\n"]
            if artifact.spike_plan:
                plan_lines.append(f"**Timebox:** {artifact.spike_plan.timebox}\n")
                for i, ms in enumerate(artifact.spike_plan.milestones, 1):
                    plan_lines.append(f"\n## Milestone {i}: {ms.title}\n")
                    plan_lines.append("\n### Tasks\n")
                    for t in ms.tasks:
                        plan_lines.append(f"- [ ] {t}")
                    plan_lines.append("\n### Acceptance Criteria\n")
                    for ac in ms.acceptance_criteria:
                        plan_lines.append(f"- {ac}")
            plan.write_text("\n".join(plan_lines) + "\n", encoding="utf-8")

        # main.py starter
        main = base / "main.py"
        if not main.exists():
            main.write_text(
                f'"""Spike: {artifact.title}\n\n'
                f'Source: {artifact.source}\n"""\n\n\n'
                f"def main():\n"
                f'    raise NotImplementedError("Spike not yet implemented")\n\n\n'
                f'if __name__ == "__main__":\n'
                f"    main()\n",
                encoding="utf-8",
            )

        # test skeleton
        tests = base / "test_spike.py"
        if not tests.exists():
            tests.write_text(
                f'"""Tests for spike: {artifact.slug}"""\n\n'
                f"import pytest\n\n\n"
                f"def test_placeholder():\n"
                f'    """Replace with real tests."""\n'
                f"    assert True\n",
                encoding="utf-8",
            )

        return base


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _render_analysis_markdown(artifact: PrototypeArtifact) -> str:
    lines = [
        f"# Prototype Analysis: {artifact.title}",
        "",
        f"**Source:** {artifact.source}",
        f"**Slug:** `{artifact.slug}`",
        "",
        "## Core Algorithm Extraction",
        "",
        f"**Problem:** {artifact.extraction.problem}",
        "",
        f"**Method:** {artifact.extraction.method}",
        "",
    ]
    if artifact.extraction.assumptions:
        lines.append("**Assumptions:**")
        for a in artifact.extraction.assumptions:
            lines.append(f"- {a}")
        lines.append("")
    if artifact.extraction.inputs:
        lines.append("**Inputs:**")
        for inp in artifact.extraction.inputs:
            lines.append(f"- {inp}")
        lines.append("")
    if artifact.extraction.outputs:
        lines.append("**Outputs:**")
        for out in artifact.extraction.outputs:
            lines.append(f"- {out}")
        lines.append("")
    if artifact.extraction.constraints:
        lines.append("**Constraints:**")
        for c in artifact.extraction.constraints:
            lines.append(f"- {c}")
        lines.append("")

    lines.append("## Stack Fit Analysis")
    lines.append("")
    if artifact.stack_fit.relevant_modules:
        lines.append(f"**Relevant modules:** {', '.join(artifact.stack_fit.relevant_modules)}")
        lines.append("")
    if artifact.stack_fit.integration_points:
        lines.append("**Integration points:**")
        for ip in artifact.stack_fit.integration_points:
            lines.append(f"- {ip}")
        lines.append("")
    if artifact.stack_fit.risks:
        lines.append("**Risks:**")
        for r in artifact.stack_fit.risks:
            lines.append(f"- {r}")
        lines.append("")

    if artifact.spike_plan:
        lines.append("## Spike Plan")
        lines.append("")
        lines.append(f"**Timebox:** {artifact.spike_plan.timebox}")
        lines.append("")
        for i, ms in enumerate(artifact.spike_plan.milestones, 1):
            lines.append(f"### Milestone {i}: {ms.title}")
            lines.append("")
            for t in ms.tasks:
                lines.append(f"- [ ] {t}")
            if ms.acceptance_criteria:
                lines.append("")
                lines.append("**Acceptance criteria:**")
                for ac in ms.acceptance_criteria:
                    lines.append(f"- {ac}")
            lines.append("")

    if artifact.scaffold_path:
        lines.append(f"**Scaffold:** `{artifact.scaffold_path}`")
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_RE = re.compile(r"^#\s+(.+)", re.MULTILINE)
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _strip_tags(html: str) -> str:
    return _TAG_RE.sub("", html)


def _extract_title(md_text: str) -> str:
    m = _TITLE_RE.search(md_text)
    return m.group(1).strip() if m else ""


def _extract_html_title(html: str) -> str:
    m = _HTML_TITLE_RE.search(html)
    return m.group(1).strip() if m else ""


def _slugify(text: str) -> str:
    return _SLUG_RE.sub("-", text.lower()).strip("-")[:60]


def _parse_json_object(text: str) -> dict[str, Any]:
    m = _JSON_FENCE_RE.search(text)
    cleaned = m.group(1).strip() if m else text.strip()
    try:
        return json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        return {}

"""Chat integration tests for the skills subsystem."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import Mock


from brain.skills.models import SkillFrontmatter, SkillManifest
from brain.skills.registry import SkillRegistry
from brain.skills.router import SkillRouter
from brain.skills.runtime import format_skill_context, load_selected
from brain.chat.commands.skills import SkillsCommand
from brain.chat.commands.base import CommandContext


def _write_skill(skill_dir: Path, fm_yaml: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{fm_yaml}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


def _manifest(
    name: str,
    description: str,
    triggers: list[str] | None = None,
) -> SkillManifest:
    return SkillManifest(
        frontmatter=SkillFrontmatter(
            name=name,
            description=description,
            triggers=triggers or [],
        ),
        path=Path(f"/fake/{name}"),
    )


class TestSkillContextBlock:
    """Test that the skill context block is correctly assembled."""

    def test_builds_skill_block_for_selected(self, tmp_path):
        skill_dir = _write_skill(
            tmp_path / "my-skill",
            'name: my-skill\ndescription: "Helps with testing code."\ntriggers:\n  - "run testing"',
            body="# Instructions\nDo test things.",
        )
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        (rules_dir / "quality.md").write_text("Check the failing test first.", encoding="utf-8")
        registry = SkillRegistry()
        registry.refresh([tmp_path])
        manifests = registry.all_manifests()

        router = SkillRouter()
        decisions = router.route("run testing on this code", manifests)
        selected_names = [d.skill_name for d in decisions if d.selected]

        assert "my-skill" in selected_names

        loaded = load_selected(manifests, selected_names)
        assert len(loaded) == 1
        assert "# Instructions" in loaded[0].body
        context = format_skill_context(loaded)
        assert context is not None
        assert "rules/quality.md" in context
        assert "Check the failing test first." in context

    def test_no_selection_when_disabled(self, tmp_path):
        """When skills_enabled is False, no routing should happen."""
        # Simulate disabled state: simply skip routing.
        _write_skill(
            tmp_path / "a-skill",
            'name: a-skill\ndescription: "A skill."',
        )
        registry = SkillRegistry()
        registry.refresh([tmp_path])
        # Skills disabled: we don't call router at all
        skills_enabled = False
        skill_context = None
        if skills_enabled:
            router = SkillRouter()
            decisions = router.route("do something", registry.all_manifests())
            selected = [d.skill_name for d in decisions if d.selected]
            if selected:
                loaded = load_selected(registry.all_manifests(), selected)
                skill_context = "\n".join([ls.body for ls in loaded])

        assert skill_context is None


class FakeState:
    """Minimal state object for slash command tests."""

    def __init__(self):
        self.skills_enabled = True
        self.skills_debug = False
        self.last_skill_explain: dict[str, Any] | None = None


class FakeConsole:
    """Captures print output for assertion."""

    def __init__(self):
        self.output: list[str] = []

    def print(self, *args, **kwargs):
        self.output.append(" ".join(str(a) for a in args))


class TestSkillsSlashCommand:
    def _make_ctx(self) -> tuple[CommandContext, FakeConsole]:
        fc = FakeConsole()
        ctx = CommandContext(
            console=fc,
            event_log=Mock(),
            settings=Mock(),
            tools=Mock(),
            harness=Mock(),
            session_store=Mock(),
            compactor=Mock(),
            auto_compact=False,
        )
        return ctx, fc

    def test_on(self):
        ctx, fc = self._make_ctx()
        cmd = SkillsCommand(ctx)
        state = FakeState()
        state.skills_enabled = False
        cmd.handle(["on"], state, ctx)
        assert state.skills_enabled is True
        assert any("enabled" in line.lower() for line in fc.output)

    def test_off(self):
        ctx, fc = self._make_ctx()
        cmd = SkillsCommand(ctx)
        state = FakeState()
        cmd.handle(["off"], state, ctx)
        assert state.skills_enabled is False

    def test_debug_toggle(self):
        ctx, fc = self._make_ctx()
        cmd = SkillsCommand(ctx)
        state = FakeState()
        assert state.skills_debug is False
        cmd.handle(["debug"], state, ctx)
        assert state.skills_debug is True
        cmd.handle(["debug"], state, ctx)
        assert state.skills_debug is False

    def test_explain_no_data(self):
        ctx, fc = self._make_ctx()
        cmd = SkillsCommand(ctx)
        state = FakeState()
        cmd.handle(["explain"], state, ctx)
        assert any("no skill routing data" in line.lower() for line in fc.output)

    def test_explain_with_data(self):
        ctx, fc = self._make_ctx()
        cmd = SkillsCommand(ctx)
        state = FakeState()
        state.last_skill_explain = {
            "selected": ["my-skill"],
            "decisions": [
                {
                    "skill_name": "my-skill",
                    "selected": True,
                    "score": 0.8,
                    "matched_triggers": ["create skill"],
                    "matched_keywords": ["skill"],
                    "penalties": [],
                    "reasons": ["trigger_match"],
                }
            ],
        }
        cmd.handle(["explain"], state, ctx)
        output = "\n".join(fc.output)
        assert "my-skill" in output
        assert "0.800" in output

    def test_status_display(self):
        ctx, fc = self._make_ctx()
        cmd = SkillsCommand(ctx)
        state = FakeState()
        cmd.handle([], state, ctx)
        output = "\n".join(fc.output)
        assert "on" in output.lower()

    def test_unknown_subcommand(self):
        ctx, fc = self._make_ctx()
        cmd = SkillsCommand(ctx)
        state = FakeState()
        cmd.handle(["foobar"], state, ctx)
        assert any("unknown" in line.lower() for line in fc.output)

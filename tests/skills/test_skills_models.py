"""Tests for brain.skills.models Pydantic models."""

from __future__ import annotations


import pytest
from pydantic import ValidationError

from brain.skills.models import (
    SkillFrontmatter,
    SkillManifest,
    SkillLoadState,
    SkillRouteDecision,
    SkillRouteReason,
)


class TestSkillFrontmatter:
    def test_minimal_valid(self):
        fm = SkillFrontmatter(name="my-skill", description="Does X. Use when Y.")
        assert fm.name == "my-skill"
        assert fm.version == "0.1.0"
        assert fm.triggers == []
        assert fm.allowed_tools == []

    def test_full_fields(self):
        fm = SkillFrontmatter(
            name="test-skill",
            description="Test description",
            version="2.0.0",
            triggers=["do thing"],
            negative_triggers=["not this"],
            allowed_tools=["tool_a"],
            required_tools=["tool_b"],
            trust_level="reviewed",
            safety_class="read_only",
            examples=[{"input": "do thing", "expected": "done"}],
            tests=[{"command": "pytest tests/test_demo.py"}],
            performance={"success_rate": 0.9},
            metadata={"author": "test"},
        )
        assert fm.triggers == ["do thing"]
        assert fm.negative_triggers == ["not this"]
        assert fm.required_tools == ["tool_b"]
        assert fm.trust_level == "reviewed"
        assert fm.safety_class == "read_only"
        assert fm.performance == {"success_rate": 0.9}
        assert fm.metadata == {"author": "test"}

    def test_missing_name_raises(self):
        with pytest.raises(ValidationError):
            SkillFrontmatter(name="", description="desc")

    def test_missing_description_raises(self):
        with pytest.raises(ValidationError):
            SkillFrontmatter(name="ok", description="")

    def test_name_max_length(self):
        with pytest.raises(ValidationError):
            SkillFrontmatter(name="a" * 129, description="desc")

    def test_description_max_length(self):
        with pytest.raises(ValidationError):
            SkillFrontmatter(name="ok", description="d" * 1025)


class TestSkillManifest:
    def test_properties(self, tmp_path):
        fm = SkillFrontmatter(name="test", description="desc")
        m = SkillManifest(frontmatter=fm, path=tmp_path)
        assert m.name == "test"
        assert m.description == "desc"
        assert m.trust_level == "local"
        assert m.safety_class == "standard"

    def test_content_hash_default(self, tmp_path):
        fm = SkillFrontmatter(name="test", description="desc")
        m = SkillManifest(frontmatter=fm, path=tmp_path)
        assert m.content_hash == ""

    def test_required_tools_merges_allowed_tools(self, tmp_path):
        fm = SkillFrontmatter(
            name="tool-skill",
            description="desc",
            allowed_tools=["shell"],
            required_tools=["browser"],
        )
        m = SkillManifest(frontmatter=fm, path=tmp_path)
        assert m.required_tools == ["browser", "shell"]


class TestSkillLoadState:
    def test_name_property(self, tmp_path):
        fm = SkillFrontmatter(name="loaded", description="desc")
        manifest = SkillManifest(frontmatter=fm, path=tmp_path)
        state = SkillLoadState(manifest=manifest, body="# Hello")
        assert state.name == "loaded"
        assert state.body == "# Hello"


class TestSkillRouteDecision:
    def test_selected(self):
        d = SkillRouteDecision(
            skill_name="my-skill",
            selected=True,
            score=0.8,
            reasons=[SkillRouteReason.TRIGGER_MATCH],
            matched_triggers=["create a skill"],
        )
        assert d.selected is True
        assert SkillRouteReason.TRIGGER_MATCH in d.reasons

    def test_rejected(self):
        d = SkillRouteDecision(
            skill_name="bad",
            selected=False,
            score=0.1,
            reasons=[SkillRouteReason.BELOW_THRESHOLD],
        )
        assert d.selected is False

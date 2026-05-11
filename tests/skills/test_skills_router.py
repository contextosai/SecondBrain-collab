"""Tests for brain.skills.router heuristic skill routing and explainability."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.skills.models import SkillFrontmatter, SkillManifest, SkillRouteReason
from brain.skills.router import SkillRouter


def _manifest(
    name: str,
    description: str,
    triggers: list[str] | None = None,
    negative_triggers: list[str] | None = None,
) -> SkillManifest:
    return SkillManifest(
        frontmatter=SkillFrontmatter(
            name=name,
            description=description,
            triggers=triggers or [],
            negative_triggers=negative_triggers or [],
        ),
        path=Path(f"/fake/{name}"),
    )


class TestSkillRouter:
    def test_trigger_match_selects(self):
        router = SkillRouter()
        m = _manifest("skill-creator", "Create skills.", triggers=["create a skill"])
        decisions = router.route("I want to create a skill", [m])
        assert len(decisions) == 1
        assert decisions[0].selected is True
        assert SkillRouteReason.TRIGGER_MATCH in decisions[0].reasons
        assert "create a skill" in decisions[0].matched_triggers

    def test_keyword_overlap_selects(self):
        router = SkillRouter()
        m = _manifest("doc-writer", "Write project documentation and README files.")
        decisions = router.route("help me write documentation for my project", [m])
        assert len(decisions) == 1
        assert decisions[0].selected is True
        assert SkillRouteReason.KEYWORD_OVERLAP in decisions[0].reasons

    def test_negative_trigger_rejects(self):
        router = SkillRouter()
        m = _manifest(
            "skill-creator",
            "Create skills.",
            triggers=["create a skill"],
            negative_triggers=["delete skill"],
        )
        decisions = router.route("delete skill please", [m])
        assert decisions[0].selected is False
        assert SkillRouteReason.NEGATIVE_TRIGGER in decisions[0].reasons

    def test_below_threshold(self):
        router = SkillRouter(score_threshold=0.5)
        m = _manifest("unrelated", "Completely unrelated skill about cooking.")
        decisions = router.route("write some python code", [m])
        assert decisions[0].selected is False
        assert SkillRouteReason.BELOW_THRESHOLD in decisions[0].reasons

    def test_max_selected_cap(self):
        router = SkillRouter(max_selected=1)
        manifests = [
            _manifest("a", "Alpha skill for testing.", triggers=["test alpha"]),
            _manifest("b", "Beta skill for testing.", triggers=["test beta"]),
        ]
        decisions = router.route("test alpha and test beta", manifests)
        selected = [d for d in decisions if d.selected]
        assert len(selected) == 1

    def test_use_when_boost(self):
        router = SkillRouter()
        m = _manifest(
            "boosted",
            "Helps with deployment. Use when deploying to production servers.",
        )
        decisions = router.route("I need to deploy to production servers", [m])
        assert decisions[0].selected is True
        assert SkillRouteReason.USE_WHEN_BOOST in decisions[0].reasons

    def test_sorted_by_score_descending(self):
        router = SkillRouter()
        manifests = [
            _manifest("low", "Something about weather."),
            _manifest("high", "Create skills.", triggers=["create a skill"]),
        ]
        decisions = router.route("I want to create a skill", manifests)
        assert decisions[0].skill_name == "high"
        assert decisions[0].score > decisions[1].score

    def test_empty_manifests(self):
        router = SkillRouter()
        decisions = router.route("anything", [])
        assert decisions == []

    def test_explainability_fields(self):
        router = SkillRouter()
        m = _manifest(
            "expl",
            "Test explanation output. Use when testing.",
            triggers=["run tests"],
            negative_triggers=["skip tests"],
        )
        decisions = router.route("run tests for this code", [m])
        d = decisions[0]
        assert d.skill_name == "expl"
        assert isinstance(d.score, float)
        assert isinstance(d.reasons, list)
        assert isinstance(d.matched_triggers, list)
        assert isinstance(d.matched_keywords, list)

    def test_score_never_negative(self):
        router = SkillRouter()
        m = _manifest(
            "neg",
            "Something.",
            negative_triggers=["bad phrase", "another bad"],
        )
        decisions = router.route("bad phrase and another bad thing", [m])
        assert decisions[0].score >= 0.0


class TestTriggerCorpora:
    """Trigger corpus tests: should-trigger vs should-not-trigger."""

    SKILL_CREATOR = _manifest(
        "skill-creator",
        "Create new SecondBrain skills. Use when the user wants to create, build, or scaffold a skill.",  # noqa: E501
        triggers=["create a skill", "new skill", "build a skill", "scaffold skill"],
        negative_triggers=["delete skill", "remove skill"],
    )

    DOC_WRITER = _manifest(
        "doc-writer",
        "Write project documentation. Use when the user wants to write docs, update README, or create guides.",  # noqa: E501
        triggers=["write documentation", "update the README", "create a user guide"],
        negative_triggers=["delete docs"],
    )

    @pytest.mark.parametrize(
        "utterance",
        [
            "I want to create a skill for deployment",
            "help me build a skill",
            "scaffold a new skill pack",
            "create a new skill called migration-helper",
        ],
    )
    def test_skill_creator_should_trigger(self, utterance: str):
        router = SkillRouter()
        decisions = router.route(utterance, [self.SKILL_CREATOR, self.DOC_WRITER])
        creator = next(d for d in decisions if d.skill_name == "skill-creator")
        assert creator.selected is True

    @pytest.mark.parametrize(
        "utterance",
        [
            "what is the weather today",
            "run the test suite",
            "please delete skill from the system",
        ],
    )
    def test_skill_creator_should_not_trigger(self, utterance: str):
        router = SkillRouter()
        decisions = router.route(utterance, [self.SKILL_CREATOR, self.DOC_WRITER])
        creator = next(d for d in decisions if d.skill_name == "skill-creator")
        assert creator.selected is False

    @pytest.mark.parametrize(
        "utterance",
        [
            "help me write documentation for the API",
            "update the README with new commands",
            "create a user guide for onboarding",
        ],
    )
    def test_doc_writer_should_trigger(self, utterance: str):
        router = SkillRouter()
        decisions = router.route(utterance, [self.SKILL_CREATOR, self.DOC_WRITER])
        doc = next(d for d in decisions if d.skill_name == "doc-writer")
        assert doc.selected is True

    @pytest.mark.parametrize(
        "utterance",
        [
            "deploy the application",
            "fix the database migration",
            "delete docs folder",
        ],
    )
    def test_doc_writer_should_not_trigger(self, utterance: str):
        router = SkillRouter()
        decisions = router.route(utterance, [self.SKILL_CREATOR, self.DOC_WRITER])
        doc = next(d for d in decisions if d.skill_name == "doc-writer")
        assert doc.selected is False

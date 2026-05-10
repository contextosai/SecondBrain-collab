from __future__ import annotations

from unittest.mock import MagicMock

from brain.agent.delegation import (
    normalize_delegated_work_definition,
    render_child_delegation_context,
)
from brain.agent.prompts import PromptBuilder
from brain.agent.subagent import SubAgentConfig, SubAgentRegistry, SubAgentStatus
from brain.agent.tools import AgentToolRegistry
from brain.config import Settings
from brain.policies import PermissionMode


class _TurnResult:
    def __init__(self, text: str):
        self.text = text


class _ContextCapturingHarness:
    def __init__(self) -> None:
        self.skill_context: str | None = None

    def run_turn(
        self,
        session_id: str,
        history,
        user_message: str,
        top_k: int,
        web_mode: str,
        show_citations: bool,
        skill_context: str | None = None,
    ) -> _TurnResult:
        _ = (session_id, history, top_k, web_mode, show_citations)
        self.skill_context = skill_context
        return _TurnResult(user_message)


def test_normalize_delegated_work_definition_carries_coordination_metadata():
    payload = normalize_delegated_work_definition(
        task="Inspect the prompt builder",
        name="prompt-inspector",
        agent_type="researcher",
        ownership_scope=("path:brain/agent/prompts.py",),
        delegation_pattern="orchestrator_worker",
        work_definition={
            "deliverable": "File-level recommendation.",
            "shared_context": ["Parent already checked docs/INDEX.md."],
            "coordination_notes": ["Do not edit files."],
            "verification": ["Cite exact paths."],
            "exclusions": ["Do not inspect frontend files."],
        },
    )

    assert payload["schema_version"] == "delegated_work.v1"
    assert payload["objective"] == "Inspect the prompt builder"
    assert payload["deliverable"] == "File-level recommendation."
    assert payload["ownership_scope"] == ["path:brain/agent/prompts.py"]
    assert payload["shared_context"] == ["Parent already checked docs/INDEX.md."]
    assert payload["coordination_notes"] == ["Do not edit files."]
    assert payload["verification"] == ["Cite exact paths."]
    assert payload["exclusions"] == ["Do not inspect frontend files."]


def test_child_delegation_context_renders_boundaries_and_output_contract():
    config = SubAgentConfig(
        name="worker",
        task="Patch the prompt builder",
        agent_type="coder",
        ownership_scope=("path:brain/agent/prompts.py",),
        worktree_id="worktree:worker",
        mailbox_id="mailbox:worker",
        cancel_token="cancel:worker",
        synthesis_trace_id="synthesis:worker",
        work_definition={
            "deliverable": "Patch plus test summary.",
            "shared_context": ["Sibling agent is reviewing workforce docs."],
            "coordination_notes": ["Do not change CLI schema."],
            "verification": ["Run prompt tests."],
        },
    )

    rendered = render_child_delegation_context(config)

    assert "[Delegated work contract]" in rendered
    assert "Patch plus test summary." in rendered
    assert "path:brain/agent/prompts.py" in rendered
    assert "Sibling agent is reviewing workforce docs." in rendered
    assert "Do not revert, overwrite, or erase" in rendered
    assert "subagent.result.v1" in rendered


def test_subagent_registry_injects_delegation_context_when_supported():
    registry = SubAgentRegistry(max_concurrent=2)
    harness = _ContextCapturingHarness()
    try:
        handle = registry.spawn(
            SubAgentConfig(
                name="worker",
                task="inspect",
                agent_type="researcher",
                ownership_scope=("path:brain/agent/delegation.py",),
                work_definition={
                    "deliverable": "Concise findings.",
                    "shared_context": ["Parent owns final synthesis."],
                },
            ),
            harness_factory=lambda _config: harness,
        )

        result = registry.wait(handle.agent_id, timeout=5.0)

        assert result.status == SubAgentStatus.COMPLETED
        assert result.output == "inspect"
        assert harness.skill_context is not None
        assert "[Delegated work contract]" in harness.skill_context
        assert "Parent owns final synthesis." in harness.skill_context
        assert "path:brain/agent/delegation.py" in harness.skill_context
    finally:
        registry.shutdown()


def test_prompt_builder_adds_parent_delegation_guidance_when_subagents_are_enabled(tmp_path):
    settings = Settings()
    tools = MagicMock()
    tools.vector_store = MagicMock()
    tools.vector_store.count.return_value = 0
    tools.describe_tools.return_value = []
    tools._subagent_registry = object()

    builder = PromptBuilder(settings=settings, tools_registry=tools, db_path=tmp_path / "test.db")

    rendered = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)

    assert "[Delegation orchestration]" in rendered
    assert "Decide the immediate critical-path work you should do locally." in rendered
    assert "ownership_scope" in rendered
    assert "normalized_result" in rendered


def test_spawn_tool_args_extract_work_definition_fields():
    payload = AgentToolRegistry._subagent_work_definition_from_args(
        {
            "deliverable": "Focused answer.",
            "parent_plan": "Parent continues implementation.",
            "shared_context": ["Tests live under tests/agent."],
            "coordination_notes": ["Explorer is read-only."],
            "verification": ["Run targeted tests."],
            "exclusions": [],
        }
    )

    assert payload == {
        "deliverable": "Focused answer.",
        "parent_plan": "Parent continues implementation.",
        "shared_context": ["Tests live under tests/agent."],
        "coordination_notes": ["Explorer is read-only."],
        "verification": ["Run targeted tests."],
    }

"""Tests for the grounded reasoning subsystem."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from brain.grounded.evals.judges.citations import grade_citations
from brain.grounded.evals.judges.nuggets import grade_nuggets
from brain.grounded.evals.suite import load_eval_tasks
from brain.grounded.evals.tasks import Nugget, TaskFamily
from brain.grounded.harness.agent import GroundedAgent
from brain.grounded.harness.strategy import DefaultStrategy
from brain.grounded.harness.trajectory import (
    Citation,
    CompressionEvent,
    RetrievalEvent,
    StepKind,
    Trajectory,
)
from brain.grounded.observability.metrics import compute_suite_metrics, compute_trajectory_metrics
from brain.grounded.plugins.budgets import StepBudgetPlugin, TerminationPlugin, ToolBudgetPlugin
from brain.grounded.plugins.citations import CitationEnforcementPlugin
from brain.grounded.plugins.compression import CompressionPlugin
from brain.grounded.retrieval.contracts import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievedChunk,
)
from brain.grounded.retrieval.index_manifest import CorpusManifest, IndexManifest
from brain.grounded.rewards.base import CompositeReward
from brain.grounded.rewards.citation import CitationReward
from brain.grounded.rewards.efficiency import EfficiencyReward
from brain.grounded.rewards.nugget import NuggetReward
from brain.grounded.serving.aggregator import aggregate_answers
from brain.grounded.store.rollouts import RolloutStore
from brain.grounded.synthesis.dedup import dedup_qa_pairs
from brain.grounded.synthesis.qa_generator import SyntheticQA
from brain.grounded.synthesis.quality_filter import filter_rollouts
from brain.grounded.synthesis.solver_rollouts import RolloutResult
from brain.grounded.training.export import export_jsonl, export_reward_labeled, export_supervised
from brain.providers.base import ProviderResult

pytestmark = [pytest.mark.integration]


# ---- Trajectory model tests ----


class TestTrajectory:
    def test_create_empty(self):
        t = Trajectory(prompt="test question")
        assert t.prompt == "test question"
        assert t.steps == []
        assert t.trajectory_id.startswith("traj_")

    def test_add_steps(self):
        t = Trajectory(prompt="q")
        s1 = t.add_step(StepKind.THINK, content="thinking...")
        s2 = t.add_step(StepKind.RETRIEVE, content="searching")
        assert s1.step_index == 0
        assert s2.step_index == 1
        assert len(t.steps) == 2

    def test_retrieval_events(self):
        t = Trajectory(prompt="q")
        t.add_step(StepKind.THINK, content="t")
        t.add_step(
            StepKind.RETRIEVE,
            content="r",
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1", "c2"], scores=[0.9, 0.8]),
        )
        assert t.search_count() == 1
        assert t.unique_chunk_ids() == {"c1", "c2"}

    def test_finalize(self):
        t = Trajectory(prompt="q")
        t.finalize("answer text", "completed")
        assert t.final_answer == "answer text"
        assert t.termination_reason == "completed"
        assert t.finished_at > 0

    def test_compression_events(self):
        t = Trajectory(prompt="q")
        t.add_step(
            StepKind.COMPRESS,
            content="compressed",
            compression=CompressionEvent(
                original_token_count=1000,
                compressed_token_count=200,
                spans_compressed=3,
            ),
        )
        assert len(t.compression_events()) == 1


class TestRetrievalContracts:
    def test_request_defaults(self):
        r = RetrievalRequest(query="test")
        assert r.corpus_id == "default"
        assert r.top_k == 5
        assert r.token_budget == 0

    def test_response_methods(self):
        resp = RetrievalResponse(
            chunks=[
                RetrievedChunk(
                    chunk_id="c1",
                    content="hello world",
                    source_path="a.md",
                    score=0.95,
                    token_estimate=3,
                ),
                RetrievedChunk(
                    chunk_id="c2",
                    content="foo bar",
                    source_path="b.md",
                    score=0.85,
                    token_estimate=2,
                ),
            ],
            total_token_estimate=5,
        )
        assert resp.chunk_ids() == ["c1", "c2"]
        assert set(resp.source_paths()) == {"a.md", "b.md"}
        assert "hello world" in resp.text_block()


class TestPlugins:
    def test_step_budget(self):
        plugin = StepBudgetPlugin(max_steps=3)
        t = Trajectory(prompt="q")
        assert plugin.should_terminate(t) is None
        for _ in range(3):
            t.add_step(StepKind.THINK, content="x")
        assert plugin.should_terminate(t) is not None

    def test_tool_budget(self):
        plugin = ToolBudgetPlugin(max_retrievals=2)
        t = Trajectory(prompt="q")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q1", chunk_ids=["c1"], scores=[0.9]),
        )
        assert plugin.should_terminate(t) is None
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q2", chunk_ids=["c2"], scores=[0.8]),
        )
        assert plugin.should_terminate(t) is not None

    def test_compression_triggers(self):
        plugin = CompressionPlugin(token_threshold=100, preserve_recent=1)
        t = Trajectory(prompt="q")
        # Add enough content to exceed threshold
        for _ in range(5):
            t.add_step(StepKind.THINK, content="x " * 50)
        plugin.after_step(t, t.steps[-1])
        # Should have added a compression step
        compress_steps = [s for s in t.steps if s.kind == StepKind.COMPRESS]
        assert len(compress_steps) >= 1
        assert compress_steps[0].compression is not None

    def test_compression_below_threshold(self):
        plugin = CompressionPlugin(token_threshold=10000)
        t = Trajectory(prompt="q")
        t.add_step(StepKind.THINK, content="short")
        plugin.after_step(t, t.steps[-1])
        compress_steps = [s for s in t.steps if s.kind == StepKind.COMPRESS]
        assert len(compress_steps) == 0

    def test_citation_enforcement(self):
        plugin = CitationEnforcementPlugin()
        t = Trajectory(prompt="q")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1", "c2"], scores=[0.9, 0.8]),
        )
        answer_step = t.add_step(
            StepKind.ANSWER,
            content="The answer is [c1] correct but [fake_id] not found.",
        )
        plugin.after_step(t, answer_step)
        assert "c1" in plugin.valid_citations
        assert "fake_id" in plugin.invalid_citations

    def test_termination_composite(self):
        plugin = TerminationPlugin(max_steps=5, max_retrievals=2, max_tokens=1000)
        t = Trajectory(prompt="q")
        assert plugin.should_terminate(t) is None
        t.total_input_tokens = 1000
        assert "max_tokens" in plugin.should_terminate(t)


class TestNuggetGrading:
    def test_all_nuggets_found(self):
        nuggets = [
            Nugget(nugget_id="n1", text="local-first", importance=1.0),
            Nugget(nugget_id="n2", text="knowledge", importance=0.5),
        ]
        result = grade_nuggets("SecondBrain is a local-first knowledge system", nuggets)
        assert result["completeness"] == 1.0
        assert result["total_score"] == 1.0

    def test_partial_nuggets(self):
        nuggets = [
            Nugget(nugget_id="n1", text="local-first", importance=1.0),
            Nugget(nugget_id="n2", text="blockchain", importance=1.0),
        ]
        result = grade_nuggets("It is local-first", nuggets)
        assert result["completeness"] == 0.5
        assert result["total_score"] == 0.5

    def test_required_nugget_missing(self):
        nuggets = [
            Nugget(nugget_id="n1", text="critical fact", importance=1.0, required=True),
        ]
        result = grade_nuggets("No relevant info here", nuggets)
        assert result["required_met"] is False
        assert result["total_score"] == 0.0

    def test_empty_nuggets(self):
        result = grade_nuggets("any answer", [])
        assert result["total_score"] == 1.0


class TestCitationGrading:
    def test_all_valid(self):
        result = grade_citations(
            "The answer is [c1] and [c2].",
            {"c1", "c2", "c3"},
        )
        assert result["precision"] == 1.0
        assert len(result["valid_citations"]) == 2

    def test_some_invalid(self):
        result = grade_citations(
            "See [c1] and [unknown].",
            {"c1", "c2"},
        )
        assert result["precision"] == 0.5
        assert "unknown" in result["invalid_citations"]

    def test_recall(self):
        result = grade_citations(
            "See [c1].",
            {"c1", "c2"},
            expected_evidence_ids=["c1", "c2"],
        )
        assert result["recall"] == 0.5


class TestEvalTasks:
    def test_load_from_jsonl(self, tmp_path):
        task_data = {
            "id": "t1",
            "task_family": "entity_search",
            "prompt": "What is X?",
            "reference_answer": "X is Y",
            "nuggets": [{"nugget_id": "n1", "text": "Y", "importance": 1.0}],
        }
        (tmp_path / "tasks.jsonl").write_text(json.dumps(task_data) + "\n")
        tasks = load_eval_tasks(tmp_path)
        assert len(tasks) == 1
        assert tasks[0].id == "t1"
        assert tasks[0].task_family == TaskFamily.ENTITY_SEARCH

    def test_load_empty_dir(self, tmp_path):
        tasks = load_eval_tasks(tmp_path)
        assert tasks == []


class _SimpleGroundedProvider:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)

    def generate(self, messages, tools):
        _ = (messages, tools)
        return ProviderResult(text=self._responses.pop(0))


class TestGroundedPromptRuntime:
    def test_llm_think_and_answer_accept_simple_provider_signature(self):
        agent = GroundedAgent(provider_name=None, event_log=None)
        agent._provider = _SimpleGroundedProvider(["search for release date", "Answer [c1]"])
        agent._provider_resolved = True

        trajectory = Trajectory(prompt="When was it released?")
        trajectory.add_step(StepKind.OBSERVE, content="[c1] notes.md\nReleased in 2024.")

        think_text = agent._llm_think(trajectory)
        answer_text = agent._llm_answer(trajectory, "When was it released?")

        assert "search" in think_text
        assert "Answer" in answer_text

    def test_parallel_aggregate_accepts_simple_provider_signature(self):
        class AgentStub:
            event_log = None

            def __init__(self):
                self.provider = _SimpleGroundedProvider(["Merged answer [c1]"])

            def _get_provider(self):
                return self.provider

        first = Trajectory(prompt="Q")
        first.finalize("First answer [c1]", "completed")
        first.citations = [Citation(chunk_id="c1", source_path="a.md", score=0.9)]

        second = Trajectory(prompt="Q")
        second.finalize("Second answer [c2]", "completed")
        second.citations = [Citation(chunk_id="c2", source_path="b.md", score=0.8)]

        merged = aggregate_answers("Q", [first, second], agent=AgentStub())

        assert merged.final_answer == "Merged answer [c1]"
        assert merged.termination_reason == "parallel_aggregated"


class TestRolloutStore:
    def test_save_and_load(self, tmp_path):
        store = RolloutStore(tmp_path / "test.db")
        t = Trajectory(prompt="test q", corpus_id="default")
        t.add_step(StepKind.THINK, content="thinking")
        t.finalize("answer", "completed")
        store.save(t, score=0.75)

        loaded = store.load(t.trajectory_id)
        assert loaded is not None
        assert loaded.prompt == "test q"
        assert loaded.final_answer == "answer"

    def test_list(self, tmp_path):
        store = RolloutStore(tmp_path / "test.db")
        for i in range(3):
            t = Trajectory(prompt=f"q{i}", task_family="entity_search")
            t.finalize(f"a{i}", "completed")
            store.save(t)
        rows = store.list_trajectories(limit=10)
        assert len(rows) == 3

    def test_count(self, tmp_path):
        store = RolloutStore(tmp_path / "test.db")
        assert store.count() == 0
        t = Trajectory(prompt="q")
        t.finalize("a", "done")
        store.save(t)
        assert store.count() == 1


class TestMetrics:
    def test_basic_metrics(self):
        t = Trajectory(prompt="q")
        t.add_step(StepKind.THINK, content="thinking")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1", "c2"], scores=[0.9, 0.8]),
        )
        t.finalize("answer", "completed")
        m = compute_trajectory_metrics(t)
        assert m["step_count"] == 2
        assert m["search_count"] == 1
        assert m["unique_chunks"] == 2

    def test_suite_metrics(self):
        trajs = []
        for i in range(3):
            t = Trajectory(prompt=f"q{i}")
            t.add_step(StepKind.THINK, content="t")
            t.finalize("a", "done")
            trajs.append(t)
        m = compute_suite_metrics(trajs)
        assert m["count"] == 3
        assert m["avg_step_count"] == 1.0


class TestRewards:
    def test_nugget_reward(self):
        t = Trajectory(prompt="q")
        t.finalize("The answer is local-first", "done")
        ref = {"nuggets": [{"nugget_id": "n1", "text": "local-first", "importance": 1.0}]}
        r = NuggetReward()
        assert r.score(t, ref) == 1.0

    def test_citation_reward(self):
        t = Trajectory(prompt="q")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1"], scores=[0.9]),
        )
        t.finalize("See [c1] for details.", "done")
        r = CitationReward()
        assert r.score(t) == 1.0

    def test_efficiency_reward(self):
        t = Trajectory(prompt="q")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q1", chunk_ids=["c1"], scores=[0.9]),
        )
        t.finalize("done", "done")
        r = EfficiencyReward(max_wasted=2)
        assert r.score(t) == 1.0

    def test_composite_reward(self):
        t = Trajectory(prompt="q")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1"], scores=[0.9]),
        )
        t.finalize("local-first system [c1]", "done")
        ref = {"nuggets": [{"nugget_id": "n1", "text": "local-first", "importance": 1.0}]}
        composite = CompositeReward([NuggetReward(), CitationReward(), EfficiencyReward()])
        result = composite.score(t, ref)
        assert "components" in result
        assert result["normalized"] > 0


class TestStrategy:
    def test_should_retrieve_after_think(self):
        s = DefaultStrategy(max_searches=3)
        t = Trajectory(prompt="q")
        t.add_step(StepKind.THINK, content="need to find info")
        assert s.should_retrieve(t) is not None

    def test_should_not_retrieve_after_max(self):
        s = DefaultStrategy(max_searches=1)
        t = Trajectory(prompt="q")
        t.add_step(StepKind.THINK, content="x")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1"], scores=[0.9]),
        )
        assert s.should_retrieve(t) is None

    def test_should_answer_after_evidence(self):
        s = DefaultStrategy(max_searches=3)
        t = Trajectory(prompt="q")
        t.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1"], scores=[0.9]),
        )
        t.add_step(StepKind.OBSERVE, content="evidence")
        assert s.should_answer(t) is True


class TestIndexManifest:
    def test_register_and_get(self):
        m = IndexManifest()
        m.register(CorpusManifest(corpus_id="test", description="Test corpus"))
        assert m.get("test") is not None
        assert m.get("missing") is None
        assert m.list_ids() == ["test"]


class TestDedup:
    def test_dedup_by_hash(self):
        pairs = [
            SyntheticQA(question="q1", answer="a1", content_hash="h1"),
            SyntheticQA(question="q2", answer="a2", content_hash="h1"),
            SyntheticQA(question="q3", answer="a3", content_hash="h2"),
        ]
        result = dedup_qa_pairs(pairs)
        assert len(result) == 2

    def test_dedup_with_existing(self):
        pairs = [
            SyntheticQA(question="q1", answer="a1", content_hash="h1"),
        ]
        result = dedup_qa_pairs(pairs, existing_hashes={"h1"})
        assert len(result) == 0


class TestQualityFilter:
    def test_filter_too_easy(self):
        qa = SyntheticQA(question="q", answer="a", evidence_chunk_ids=["c1"])
        rr = RolloutResult(qa=qa, trajectories=[], scores=[1.0, 1.0, 1.0])
        filtered = filter_rollouts([rr], max_pass_rate=0.9)
        assert len(filtered) == 0

    def test_filter_keeps_moderate(self):
        qa = SyntheticQA(question="q", answer="a", evidence_chunk_ids=["c1"])
        rr = RolloutResult(qa=qa, trajectories=[], scores=[1.0, 0.0, 0.5])
        filtered = filter_rollouts([rr])
        assert len(filtered) == 1


class TestTrainingExport:
    def test_export_jsonl(self, tmp_path):
        data = [{"prompt": "q1", "answer": "a1"}, {"prompt": "q2", "answer": "a2"}]
        path = tmp_path / "test.jsonl"
        count = export_jsonl(data, path)
        assert count == 2
        assert path.exists()
        lines = path.read_text().strip().splitlines()
        assert len(lines) == 2

    def test_export_supervised(self, tmp_path):
        data = [
            {"prompt": "q1", "final_answer": "a1", "score": 0.9, "task_family": "entity_search"},
            {"prompt": "q2", "final_answer": "a2", "score": 0.2, "task_family": "entity_search"},
        ]
        path = tmp_path / "supervised.jsonl"
        count = export_supervised(data, path, min_score=0.5)
        assert count == 1

    def test_export_reward_labeled(self, tmp_path):
        data = [
            {
                "prompt": "q1",
                "final_answer": "a1",
                "score": 0.9,
                "task_family": "x",
                "search_count": 2,
            },
        ]
        path = tmp_path / "reward.jsonl"
        count = export_reward_labeled(data, path)
        assert count == 1


# ---- Integration: Environment multi-step test ----


class TestEnvironmentIntegration:
    def test_full_loop_deterministic(self):
        """Test a full grounded reasoning loop with a mock vector store."""
        from brain.grounded.harness.environment import GroundedEnvironment
        from brain.grounded.tools.vector_search import GroundedVectorSearch

        mock_search = MagicMock(spec=GroundedVectorSearch)
        mock_search.search.return_value = RetrievalResponse(
            corpus_id="default",
            query="test",
            chunks=[
                RetrievedChunk(
                    chunk_id="c1",
                    content="SecondBrain is a local-first knowledge system.",
                    source_path="vault/README.md",
                    score=0.95,
                    token_estimate=10,
                ),
            ],
            total_token_estimate=10,
        )

        env = GroundedEnvironment(
            search_tool=mock_search,
            max_steps=10,
        )

        traj = env.run(prompt="What is SecondBrain?")

        assert traj.final_answer
        assert traj.termination_reason in ("completed", "max_steps")
        assert len(traj.steps) >= 1
        assert traj.search_count() >= 1

    def test_compression_fires_during_long_context(self):
        """Test that compression plugin fires during extended reasoning."""
        from brain.grounded.harness.environment import GroundedEnvironment
        from brain.grounded.tools.vector_search import GroundedVectorSearch

        mock_search = MagicMock(spec=GroundedVectorSearch)
        mock_search.search.return_value = RetrievalResponse(
            corpus_id="default",
            query="test",
            chunks=[
                RetrievedChunk(
                    chunk_id=f"c{i}",
                    content="x " * 200,
                    source_path="doc.md",
                    score=0.9,
                    token_estimate=100,
                )
                for i in range(3)
            ],
            total_token_estimate=300,
        )

        compression_plugin = CompressionPlugin(token_threshold=200, preserve_recent=1)

        env = GroundedEnvironment(
            search_tool=mock_search,
            plugins=[compression_plugin],
            max_steps=10,
        )

        traj = env.run(prompt="Long context test")
        compress_steps = [s for s in traj.steps if s.kind == StepKind.COMPRESS]
        # Compression should have fired at least once due to large observe content
        assert len(compress_steps) >= 1


# ---- Parallel thinking test ----


class TestParallelThinking:
    def test_parallel_answer(self):
        from brain.grounded.serving.parallel_thinking import parallel_answer

        mock_agent = MagicMock()
        mock_traj = Trajectory(prompt="q")
        mock_traj.add_step(StepKind.THINK, content="t")
        mock_traj.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(query="q", chunk_ids=["c1"], scores=[0.9]),
        )
        mock_traj.finalize("answer text", "completed")
        mock_traj.citations = [Citation(chunk_id="c1", source_path="a.md", score=0.9)]
        mock_agent.answer.return_value = mock_traj
        mock_agent._get_provider.return_value = None

        result = parallel_answer("q", mock_agent, n_rollouts=3)
        assert result.final_answer
        assert mock_agent.answer.call_count == 3


# ---- Citation density gate ----


class TestCitationGate:
    def _make_search(self, chunks: list[RetrievedChunk]):
        from brain.grounded.tools.vector_search import GroundedVectorSearch

        mock_search = MagicMock(spec=GroundedVectorSearch)
        mock_search.search.return_value = RetrievalResponse(
            corpus_id="default",
            query="q",
            chunks=chunks,
            total_token_estimate=sum(c.token_estimate for c in chunks),
        )
        return mock_search

    def test_gate_passes_when_min_citations_met(self):
        from brain.grounded.harness.environment import GroundedEnvironment

        env = GroundedEnvironment(
            search_tool=self._make_search(
                [
                    RetrievedChunk(
                        chunk_id="c1",
                        content="evidence",
                        source_path="a.md",
                        score=0.9,
                        token_estimate=5,
                    )
                ]
            ),
            max_steps=4,
            min_citations=1,
        )
        traj = env.run(prompt="q")
        gate = traj.metadata.get("citation_gate")
        assert gate is not None
        assert gate["passed"] is True
        assert gate["actual_citations"] >= 1
        assert traj.termination_reason != "citation_gate_failed"

    def test_gate_fails_when_no_retrievals(self):
        from brain.grounded.harness.environment import GroundedEnvironment

        env = GroundedEnvironment(
            search_tool=self._make_search([]),
            max_steps=4,
            min_citations=1,
        )
        traj = env.run(prompt="q")
        gate = traj.metadata["citation_gate"]
        assert gate["passed"] is False
        assert gate["actual_citations"] == 0
        assert "[citation_gate:insufficient_evidence]" in traj.final_answer
        assert traj.termination_reason == "citation_gate_failed"

    def test_gate_fails_on_invalid_inline_citation(self):
        from brain.grounded.harness.environment import GroundedEnvironment

        def fake_answer(traj, prompt):
            return "The answer cites [c1] and also [made_up_id] which was not retrieved."

        env = GroundedEnvironment(
            search_tool=self._make_search(
                [
                    RetrievedChunk(
                        chunk_id="c1",
                        content="evidence",
                        source_path="a.md",
                        score=0.9,
                        token_estimate=5,
                    )
                ]
            ),
            max_steps=4,
            min_citations=1,
        )
        traj = env.run(prompt="q", answer_fn=fake_answer)
        gate = traj.metadata["citation_gate"]
        assert gate["passed"] is False
        assert "made_up_id" in gate["invalid_inline"]
        assert traj.termination_reason == "citation_gate_failed"

    def test_gate_can_be_disabled(self):
        from brain.grounded.harness.environment import GroundedEnvironment

        env = GroundedEnvironment(
            search_tool=self._make_search([]),
            max_steps=4,
            enforce_citations=False,
        )
        traj = env.run(prompt="q")
        assert "citation_gate" not in traj.metadata
        assert traj.termination_reason != "citation_gate_failed"

    def test_caller_supplied_plugin_is_not_overridden(self):
        from brain.grounded.harness.environment import GroundedEnvironment

        custom = CitationEnforcementPlugin(strict=False, min_citations=99)
        env = GroundedEnvironment(
            search_tool=self._make_search(
                [
                    RetrievedChunk(
                        chunk_id="c1",
                        content="evidence",
                        source_path="a.md",
                        score=0.9,
                        token_estimate=5,
                    )
                ]
            ),
            plugins=[custom],
            max_steps=4,
        )
        traj = env.run(prompt="q")
        gate = traj.metadata["citation_gate"]
        assert gate["min_citations"] == 99
        assert gate["passed"] is False
        assert gate["strict"] is False
        assert traj.termination_reason != "citation_gate_failed"

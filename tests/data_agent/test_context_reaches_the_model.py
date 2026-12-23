"""What the vault search finds has to reach the model.

Only about ten items fit in the prompt. They used to be filled one kind at a time
with memories first, so once ten facts had been ingested the model was given
nothing else. ``sb ask`` answered from whichever memories came up, however
irrelevant, while the passage that answered the question was found and dropped.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.context.models import RetrievalQuery
from brain.context_packs.schema_v2 import DecisionRef, DurableFactV2, RelevantFactV2
from brain.data_agent import retrieval

QUESTION = "What are the action items from the product sync?"
ANSWER = "- Alice to rewrite the quickstart"
SLOTS = 10


def _memories(count: int) -> list[DurableFactV2]:
    return [
        DurableFactV2(memory_id=f"m{n}", category="fact", text=f"Unrelated fact {n}", score=0.01)
        for n in range(count)
    ]


def _passage(text: str = ANSWER) -> RelevantFactV2:
    return RelevantFactV2(
        path="vault/sync.md", anchor="#a", text=text, score=0.9, provenance="retrieval_hit"
    )


def _as_relevant(memory: DurableFactV2) -> RelevantFactV2:
    return RelevantFactV2(
        path=f"memory://{memory.memory_id}",
        anchor=memory.category,
        text=memory.text,
        score=memory.score,
        provenance="memory_record",
    )


@pytest.fixture
def context_for(monkeypatch):
    """Run the selection on a given pack. Returns the chosen texts, in order."""
    seen: dict[str, object] = {}

    def run(*, memories=(), evidence=(), relevant=(), decisions=(), open_loops=()):
        pack = SimpleNamespace(
            durable_facts=list(memories),
            relevant_facts=[*map(_as_relevant, memories), *relevant],
            evidence=list(evidence),
            prior_decisions=list(decisions),
            open_loops=list(open_loops),
            pack_strategy="memory_first",
        )

        def service(**kwargs):
            seen.update(kwargs)
            return SimpleNamespace(build=lambda **_kwargs: pack)

        monkeypatch.setattr("brain.context_packs.service.ContextPackService", service)
        pipeline = retrieval.ContextPipeline(
            settings=SimpleNamespace(
                context=SimpleNamespace(prefer_promoted_knowledge=True),
                paths=SimpleNamespace(state_dir=Path("state"), vault=Path("vault")),
            ),
            event_log=None,
            context_retriever=None,
            vector_store=None,
            db_path=Path("db"),
            top_k=SLOTS,
            token_budget=3600,
            hybrid_retriever=object(),
        )
        result = pipeline._refined_context(query=RetrievalQuery(query=QUESTION), intent=QUESTION)
        run.service_arguments = seen
        return [item.body for item in result.items]

    return run


def test_a_found_passage_is_not_crowded_out_by_memories(context_for):
    bodies = context_for(memories=_memories(30), evidence=[_passage()])
    assert ANSWER in bodies
    assert len(bodies) == SLOTS


def test_each_kind_puts_its_best_item_forward(context_for):
    decision = DecisionRef(decision_id="d", title="Scope", rationale="Keep it small")
    bodies = context_for(memories=_memories(30), evidence=[_passage()], decisions=[decision])
    assert bodies[:3] == ["Unrelated fact 0", ANSWER, "Keep it small"]


def test_passages_the_pack_trimmed_from_evidence_are_still_used(context_for):
    """The pack counts memories twice against its budget and cuts evidence first."""
    assert ANSWER in context_for(memories=_memories(30), relevant=[_passage()], evidence=[])


def test_memories_are_not_listed_twice(context_for):
    bodies = context_for(memories=_memories(3), evidence=[_passage()])
    assert len(bodies) == len(set(bodies)) == 4


def test_unrelated_open_loops_only_fill_what_is_left(context_for):
    unrelated = [f"Open loop: renew certificate {n}" for n in range(15)]
    related = "Open loop: confirm the product sync notes"
    bodies = context_for(
        memories=_memories(4), evidence=[_passage()], open_loops=[*unrelated, related]
    )
    assert bodies.index(related) < bodies.index(unrelated[0])
    assert ANSWER in bodies


def test_the_pack_is_built_for_the_agents_own_budget(context_for):
    """It fell back to a default of 800 tokens while the agent had 3600 to fill."""
    context_for(evidence=[_passage()])
    assert context_for.service_arguments["token_budget"] == 3600

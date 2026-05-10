"""SEPL tests — variables, operators, evolutionary loop."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.autogenesis.rspl.entity import (
    EntityType,
    ResourceEntity,
    ResourceRecord,
)
from brain.autogenesis.rspl.manager import SimpleContextManager
from brain.autogenesis.rspl.registry import ResourceRegistry
from brain.autogenesis.sepl.loop import EvolutionaryLoop
from brain.autogenesis.sepl.operators import (
    CallableEvaluator,
    CommitOp,
    NoOpImprove,
    ReflectOp,
    SelectOp,
)
from brain.autogenesis.sepl.optimizers import DeterministicOptimizer
from brain.autogenesis.sepl.spaces import (
    Evaluation,
    Hypothesis,
    HypothesisTarget,
    Modification,
    Objective,
    Trace,
    VariableEdit,
)
from brain.autogenesis.sepl.variables import (
    EvolvableVariable,
    VariableLifting,
    VariableSet,
)


@pytest.fixture
def registry(tmp_path: Path) -> ResourceRegistry:
    reg = ResourceRegistry(tmp_path / "agp.db")
    mgr = SimpleContextManager(EntityType.MEM, reg.version_manager)
    reg.bind(mgr)
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.MEM, name="cfg", trainable=True),
            version="v1.0.0",
            impl_descriptor="mem",
            exported_schemas={"x": 1},
        )
    )
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.MEM, name="fixed", trainable=False),
            version="v1.0.0",
            impl_descriptor="mem",
            exported_schemas={"y": 99},
        )
    )
    return reg


# ── Variables & Lifting ───────────────────────────────────────────────────────


def test_variable_lifting_respects_trainable(registry: ResourceRegistry) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    assert len(lifted) == 2
    names = {v.name for v in lifted.trainable()}
    assert names == {"cfg"}  # 'fixed' is non-trainable


def test_variable_with_payload_is_immutable() -> None:
    v = EvolvableVariable(type=EntityType.MEM, name="m", version="v1", payload={"a": 1})
    v2 = v.with_payload({"a": 2})
    assert v.payload == {"a": 1}
    assert v2.payload == {"a": 2}


def test_variable_set_find(registry: ResourceRegistry) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    assert lifted.find(EntityType.MEM, "cfg") is not None
    assert lifted.find(EntityType.MEM, "missing") is None


# ── Spaces & Modification application ─────────────────────────────────────────


def test_modification_apply_only_touches_target_variables() -> None:
    a = EvolvableVariable(type=EntityType.MEM, name="a", version="v1", payload={"x": 1})
    b = EvolvableVariable(type=EntityType.MEM, name="b", version="v1", payload={"y": 2})
    vs = VariableSet(variables=[a, b])
    mod = Modification(edits=[VariableEdit(type=EntityType.MEM, name="a", payload={"x": 9})])
    result = mod.apply_to(vs)
    assert result.find(EntityType.MEM, "a").payload == {"x": 9}
    assert result.find(EntityType.MEM, "b").payload == {"y": 2}


# ── Operators ─────────────────────────────────────────────────────────────────


def test_reflect_default_targets_all_trainable(registry: ResourceRegistry) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    hyp = ReflectOp()(lifted, Trace(run_id="t"))
    assert len(hyp.targets) == 1  # only 'cfg' is trainable
    assert hyp.targets[0].name == "cfg"


def test_select_filters_by_hypothesis(registry: ResourceRegistry) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    hyp = Hypothesis(targets=[HypothesisTarget(type=EntityType.MEM, name="cfg", reason="test")])
    selected = SelectOp()(hyp, lifted)
    assert len(selected) == 1
    assert selected.variables[0].name == "cfg"


def test_select_never_picks_non_trainable(registry: ResourceRegistry) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    hyp = Hypothesis(targets=[HypothesisTarget(type=EntityType.MEM, name="fixed", reason="try")])
    selected = SelectOp()(hyp, lifted)
    assert len(selected) == 0  # 'fixed' is trainable=False


def test_select_empty_hypothesis_falls_back_to_trainable(
    registry: ResourceRegistry,
) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    selected = SelectOp()(Hypothesis(), lifted)
    assert {v.name for v in selected.variables} == {"cfg"}


def test_deterministic_optimizer_transforms(registry: ResourceRegistry) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    opt = DeterministicOptimizer(lambda p: {**p, "x": p["x"] + 10})
    mod = opt(VariableSet(variables=list(lifted.trainable())), Trace(run_id="t"), Hypothesis())
    assert len(mod.edits) == 1
    assert mod.edits[0].payload == {"x": 11}


def test_deterministic_optimizer_skips_identity_transforms(
    registry: ResourceRegistry,
) -> None:
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    opt = DeterministicOptimizer(lambda p: dict(p))  # identity
    mod = opt(VariableSet(variables=list(lifted.trainable())), Trace(run_id="t"), Hypothesis())
    assert mod.edits == []


def test_callable_evaluator_wraps_float() -> None:
    ev = CallableEvaluator(lambda c, o: 0.75, accept_threshold=0.5)
    result = ev(VariableSet(), Objective(task="t"))
    assert result.score == 0.75
    assert result.passed is True


def test_commit_op_requires_strict_improvement(registry: ResourceRegistry) -> None:
    commit = CommitOp(registry, strict_improvement=True)
    mod = Modification(edits=[VariableEdit(type=EntityType.MEM, name="cfg", payload={"x": 5})])
    # Passing but not beating baseline → no commit
    evaluation = Evaluation(score=1.0, passed=True)
    baseline = Evaluation(score=1.0)
    committed = commit(evaluation, mod, baseline=baseline)
    assert committed == []


def test_commit_op_writes_new_version_on_improvement(
    registry: ResourceRegistry,
) -> None:
    commit = CommitOp(registry)
    mod = Modification(edits=[VariableEdit(type=EntityType.MEM, name="cfg", payload={"x": 42})])
    committed = commit(Evaluation(score=2.0, passed=True), mod, baseline=Evaluation(score=1.0))
    assert len(committed) == 1
    assert committed[0].version == "v1.1.0"
    assert committed[0].exported_schemas == {"x": 42}


def test_commit_op_rejects_failing_eval(registry: ResourceRegistry) -> None:
    commit = CommitOp(registry)
    mod = Modification(edits=[VariableEdit(type=EntityType.MEM, name="cfg", payload={"x": 99})])
    committed = commit(Evaluation(score=5.0, passed=False), mod)
    assert committed == []


# ── EvolutionaryLoop ──────────────────────────────────────────────────────────


def test_loop_runs_end_to_end_and_commits(registry: ResourceRegistry) -> None:
    opt = DeterministicOptimizer(lambda p: {**p, "x": p["x"] + 5})
    # Score = payload['x'] so improvement beats baseline
    ev = CallableEvaluator(
        lambda cand, obj: float(
            (
                cand.find(EntityType.MEM, "cfg")
                or EvolvableVariable(
                    type=EntityType.MEM, name="cfg", version="v1", payload={"x": 0}
                )
            ).payload.get("x", 0)
        ),
        accept_threshold=0.0,
    )
    loop = EvolutionaryLoop(
        registry,
        improve=opt,
        evaluate=ev,
    )
    report = loop.run(
        objective=Objective(task="maximise x"),
        trace=Trace(run_id="r1"),
        scope_types=[EntityType.MEM],
    )
    assert report.status == "ok"
    assert report.delta > 0
    assert len(report.committed) == 1
    latest = registry.version_manager.latest(EntityType.MEM, "cfg")
    assert latest is not None and latest.exported_schemas == {"x": 6}


def test_loop_rejects_when_no_improvement(registry: ResourceRegistry) -> None:
    opt = NoOpImprove()  # identity → no real improvement
    ev = CallableEvaluator(lambda c, o: 1.0, accept_threshold=0.0)
    loop = EvolutionaryLoop(registry, improve=opt, evaluate=ev)
    report = loop.run(
        objective=Objective(task="x"),
        trace=Trace(run_id="r"),
        scope_types=[EntityType.MEM],
    )
    # NoOp edits + same score as baseline → strict improvement gate rejects
    assert report.status == "rejected"
    assert report.committed == []


def test_loop_scope_names_narrows_lifted_variables(
    registry: ResourceRegistry,
) -> None:
    captured: dict[str, VariableSet] = {}

    class CaptureImprove(NoOpImprove):
        def __call__(self, selected, trace, hypothesis):
            captured["selected"] = selected
            return super().__call__(selected, trace, hypothesis)

    loop = EvolutionaryLoop(
        registry,
        improve=CaptureImprove(),
        evaluate=CallableEvaluator(lambda c, o: 0.0),
    )
    loop.run(
        objective=Objective(task="t"),
        trace=Trace(run_id="r"),
        scope_names=[(EntityType.MEM, "cfg")],
    )
    assert "selected" in captured
    assert {v.name for v in captured["selected"].variables} == {"cfg"}

"""Lane spec and evaluator registry for autotune."""

from __future__ import annotations

from pathlib import Path

import yaml

from brain.autotune.evaluators import (
    AntahkaranaEvaluator,
    AutoDataEvaluator,
    MemoryRetrievalEvaluator,
    PromptEvaluator,
    RetrievalEvaluator,
    RouterEvaluator,
    SuperpowerWorkerEvaluator,
)
from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
from brain.autotune.schemas import LaneSpec


class LaneRegistry:
    """Load autotune lane specs and resolve their evaluators."""

    def __init__(self, specs_dir: Path | None = None):
        self.specs_dir = specs_dir or (Path(__file__).resolve().parent / "specs")
        self._cache: dict[str, LaneSpec] | None = None
        self._evaluators = {
            "antahkarana.loop": AntahkaranaEvaluator,
            "autodata.synth": AutoDataEvaluator,
            "memory.retrieval": MemoryRetrievalEvaluator,
            "retrieval.vault": RetrievalEvaluator,
            "prompt.repl": PromptEvaluator,
            "router.default": RouterEvaluator,
            "superpower.worker": SuperpowerWorkerEvaluator,
            "kernel.agent_eval": KernelAgentEvaluator,
        }

    def list(self) -> list[LaneSpec]:
        self._ensure_loaded()
        assert self._cache is not None
        return [self._cache[name] for name in sorted(self._cache)]

    def get(self, lane: str) -> LaneSpec:
        self._ensure_loaded()
        assert self._cache is not None
        try:
            return self._cache[lane]
        except KeyError as exc:
            raise KeyError(f"Unknown autotune lane: {lane}") from exc

    def evaluator_exists(self, name: str) -> bool:
        return name in self._evaluators

    def evaluator_for(self, spec: LaneSpec):
        evaluator_cls = self._evaluators.get(spec.evaluator)
        if evaluator_cls is None:
            raise KeyError(f"Evaluator is not registered: {spec.evaluator}")
        return evaluator_cls()

    def _ensure_loaded(self) -> None:
        if self._cache is not None:
            return
        self._cache = {}
        if not self.specs_dir.exists():
            return
        for path in sorted(self.specs_dir.glob("*.yaml")):
            payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            spec = LaneSpec.model_validate(payload)
            self._cache[spec.name] = spec

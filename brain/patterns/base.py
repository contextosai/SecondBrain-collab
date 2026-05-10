"""Base types shared by all agent patterns."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

# A tool is any callable: (input_str) -> output_str
Tool = Callable[[str], str]


@dataclass
class Step:
    """One iteration step recorded during a pattern run."""

    index: int
    thought: str = ""
    action: str = ""  # tool name or sub-task label
    action_input: str = ""
    observation: str = ""
    text: str = ""  # raw LLM output for this step


@dataclass
class PatternResult:
    """Unified result returned by every pattern."""

    answer: str
    steps: list[Step] = field(default_factory=list)
    iterations: int = 0
    ok: bool = True
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    # Convenience
    def __bool__(self) -> bool:
        return self.ok

    def summary(self) -> str:
        lines = [f"Answer: {self.answer}", f"Steps: {self.iterations}"]
        if self.error:
            lines.append(f"Error: {self.error}")
        return "\n".join(lines)


class BasePattern:
    """Minimal interface every pattern must satisfy."""

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        raise NotImplementedError

    # Allow use as a context manager (no-op by default)
    def __enter__(self) -> "BasePattern":
        return self

    def __exit__(self, *_: Any) -> None:
        pass

"""Backend protocol for prompt rendering."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BasePromptBackend(ABC):
    name = "base"

    @abstractmethod
    def render_text(self, template: str, variables: dict[str, Any]) -> str:
        raise NotImplementedError

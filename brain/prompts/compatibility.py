"""Compatibility helpers for legacy inline prompts."""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass

from .models import PromptTemplate

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LegacyPromptUsage:
    source: str
    suggested_prompt_id: str | None = None


def legacy_prompt_template(
    text: str,
    *,
    source: str,
    suggested_prompt_id: str | None = None,
) -> PromptTemplate:
    message = f"Legacy inline prompt used from {source}. " + (
        f"Migrate to {suggested_prompt_id}." if suggested_prompt_id else "Migrate into PromptStore."
    )
    warnings.warn(message, DeprecationWarning, stacklevel=2)
    logger.warning(message, extra={"source": source, "suggested_prompt_id": suggested_prompt_id})
    return PromptTemplate(
        prompt_id=suggested_prompt_id or f"legacy::{source}",
        version="legacy",
        text=text,
        source=f"legacy:{source}",
        tags=frozenset({"legacy-inline"}),
        status="deprecated",
        deprecation_message=message,
    )

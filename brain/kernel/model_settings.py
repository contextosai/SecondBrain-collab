"""Typed wrapper for per-call model invocation knobs.

Every provider's chat/completion API has roughly the same set of
sampling controls — temperature, top_p, top_k, max_tokens, seed, stop
sequences, presence/frequency penalty, parallel tool calls — plus
provider-specific extras (response_format, reasoning_effort, custom
headers). Threading them through code as positional args or as a
provider-specific dict makes runtimes brittle.

:class:`ModelSettings` is the typed bag agents pass to model adapters.
All fields default to ``None`` so missing fields mean "use the
provider default"; explicit values override. :meth:`merge` returns a
new :class:`ModelSettings` with non-``None`` fields from the override
taking precedence — handy when run config wants to override an agent's
defaults for one call.

The dict-shaped tail (``extra_headers``, ``extra_body``,
``provider_metadata``) is for things this module doesn't know about;
adapters can read them when they need to. ``merge`` shallow-merges
those dicts with override winning.

Example::

    base = ModelSettings(temperature=0.7, max_tokens=512)
    override = ModelSettings(temperature=0.0, parallel_tool_calls=False)
    final = base.merge(override)
    assert final.temperature == 0.0
    assert final.max_tokens == 512
    assert final.parallel_tool_calls is False
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any, Literal

__all__ = ["ModelSettings", "ResponseFormat"]


ResponseFormat = Literal["text", "json_object", "json_schema"]


@dataclass
class ModelSettings:
    """Provider-neutral per-call settings.

    None means "inherit the provider default"; set a value to override.
    """

    # Sampling
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    max_tokens: int | None = None
    seed: int | None = None
    stop: Sequence[str] | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None

    # Tool-call behaviour
    parallel_tool_calls: bool | None = None
    tool_choice: str | None = None  # "auto" | "required" | "none" | tool_name

    # Structured output
    response_format: ResponseFormat | None = None

    # Provider-specific
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    extra_body: dict[str, Any] = field(default_factory=dict)
    provider_metadata: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Merging
    # ------------------------------------------------------------------

    def merge(self, override: "ModelSettings | None") -> "ModelSettings":
        """Return a new :class:`ModelSettings` with *override* applied.

        Non-``None`` scalar fields on *override* win. ``extra_headers``,
        ``extra_body``, and ``provider_metadata`` are shallow-merged
        (override keys win). ``override=None`` returns a copy of self.
        """
        if override is None:
            return self._copy()

        merged: dict[str, Any] = {}
        for f in fields(self):
            base_value = getattr(self, f.name)
            override_value = getattr(override, f.name)
            if f.name in {"extra_headers", "extra_body", "provider_metadata"}:
                merged_dict = dict(base_value or {})
                merged_dict.update(override_value or {})
                merged[f.name] = merged_dict
                continue
            merged[f.name] = override_value if override_value is not None else base_value
        return ModelSettings(**merged)

    def with_overrides(self, **kwargs: Any) -> "ModelSettings":
        """Convenience: merge a kwargs dict of overrides."""
        override = ModelSettings()
        for key, value in kwargs.items():
            if not hasattr(override, key):
                raise AttributeError(f"unknown ModelSettings field: {key!r}")
            setattr(override, key, value)
        return self.merge(override)

    def _copy(self) -> "ModelSettings":
        return ModelSettings(
            **{
                f.name: (
                    dict(getattr(self, f.name))
                    if f.name in {"extra_headers", "extra_body", "provider_metadata"}
                    else getattr(self, f.name)
                )
                for f in fields(self)
            }
        )

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self, *, drop_none: bool = True) -> dict[str, Any]:
        """Serialise to a dict; ``drop_none=True`` (default) hides unset fields."""
        out: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if drop_none and value is None:
                continue
            if f.name in {"extra_headers", "extra_body", "provider_metadata"}:
                if drop_none and not value:
                    continue
                out[f.name] = dict(value)
                continue
            if isinstance(value, Sequence) and not isinstance(value, str | bytes):
                out[f.name] = list(value)
                continue
            out[f.name] = value
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ModelSettings":
        valid_names = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in valid_names}
        return cls(**kwargs)

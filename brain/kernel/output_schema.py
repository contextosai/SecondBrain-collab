"""Structured-output schema for agents.

Wraps a Python type into a JSON schema the model can target plus a
validator that parses the model's JSON reply back into the type. Two
nice ergonomic touches:

1. **Transparent wrapping.** JSON Schema can only describe an object
   at the top level for many providers' structured-output modes. So
   if the output type is ``int``, ``list[str]``, a Pydantic model
   alone, or anything else not naturally an object, the schema is
   produced as ``{"response": <inner>}`` and :meth:`validate_json`
   unwraps the inner value transparently. Callers see their declared
   type either way.
2. **Plain-text fast path.** When the output type is ``str`` (or
   ``None``), no JSON schema is built and :meth:`is_plain_text`
   returns ``True`` so the runtime can skip structured-output mode.

The schema is run through
:func:`brain.kernel.strict_schema.ensure_strict_json_schema` by
default. Pass ``strict_json_schema=False`` to opt out.

Example::

    from brain.kernel.output_schema import AgentOutputSchema
    from pydantic import BaseModel

    class Answer(BaseModel):
        text: str
        confidence: float

    schema = AgentOutputSchema(Answer)
    # → schema.json_schema() is a strict object schema
    parsed = schema.validate_json('{"text": "hi", "confidence": 0.8}')
    assert isinstance(parsed, Answer)

    list_schema = AgentOutputSchema(list[str])
    # → wraps as {"response": [...]}
    parsed = list_schema.validate_json('{"response": ["a", "b"]}')
    assert parsed == ["a", "b"]
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, get_args, get_origin

from pydantic import BaseModel, TypeAdapter, ValidationError
from typing_extensions import TypedDict

from brain.kernel.strict_schema import StrictSchemaError, ensure_strict_json_schema

__all__ = [
    "AgentOutputSchema",
    "AgentOutputSchemaBase",
    "OutputValidationError",
    "WRAPPER_KEY",
]


WRAPPER_KEY = "response"


class OutputValidationError(ValueError):
    """Raised when an LLM-emitted JSON payload fails the output schema."""


class AgentOutputSchemaBase(ABC):
    """The minimum surface a custom output schema must implement."""

    @abstractmethod
    def is_plain_text(self) -> bool: ...

    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def json_schema(self) -> dict[str, Any]: ...

    @abstractmethod
    def is_strict_json_schema(self) -> bool: ...

    @abstractmethod
    def validate_json(self, payload: str) -> Any: ...


def _is_object_like(t: Any) -> bool:
    """True when *t* is naturally a JSON object at top level."""
    origin = get_origin(t)
    if origin is not None:
        return isinstance(origin, type) and issubclass(origin, BaseModel | dict)
    if not isinstance(t, type):
        return False
    return issubclass(t, BaseModel | dict)


def _type_name(t: Any) -> str:
    origin = get_origin(t)
    args = get_args(t)
    if origin is None:
        return getattr(t, "__name__", repr(t))
    args_str = ", ".join(_type_name(a) for a in args)
    origin_name = getattr(origin, "__name__", str(origin))
    return f"{origin_name}[{args_str}]" if args else str(origin)


class AgentOutputSchema(AgentOutputSchemaBase):
    """Concrete schema backed by Pydantic's TypeAdapter.

    Construct with the desired Python type; for ``str`` or ``None`` the
    schema is in plain-text mode (no JSON schema, no validation). For
    anything else the schema is generated and made strict by default.
    """

    def __init__(self, output_type: Any, *, strict_json_schema: bool = True) -> None:
        self.output_type = output_type
        self._strict_json_schema = strict_json_schema
        self._is_wrapped = False
        self._adapter: TypeAdapter[Any] | None = None
        self._schema: dict[str, Any] | None = None

        if output_type is None or output_type is str:
            return

        if _is_object_like(output_type):
            self._adapter = TypeAdapter(output_type)
            self._schema = self._adapter.json_schema()
        else:
            self._is_wrapped = True
            wrapper = TypedDict("OutputWrapper", {WRAPPER_KEY: output_type})  # type: ignore[misc]
            self._adapter = TypeAdapter(wrapper)
            self._schema = self._adapter.json_schema()

        if self._strict_json_schema:
            try:
                self._schema = ensure_strict_json_schema(self._schema)
            except StrictSchemaError as exc:
                raise OutputValidationError(
                    f"Cannot build strict JSON schema for {_type_name(output_type)}; "
                    "pass strict_json_schema=False or use a Pydantic model."
                ) from exc

    # AgentOutputSchemaBase ------------------------------------------------

    def is_plain_text(self) -> bool:
        return self.output_type is None or self.output_type is str

    def is_strict_json_schema(self) -> bool:
        return self._strict_json_schema

    def name(self) -> str:
        return _type_name(self.output_type) if self.output_type is not None else "None"

    def json_schema(self) -> dict[str, Any]:
        if self.is_plain_text() or self._schema is None:
            raise OutputValidationError(
                f"{self.name()} is a plain-text output; no JSON schema available"
            )
        return self._schema

    def validate_json(self, payload: str) -> Any:
        if self.is_plain_text():
            # Plain text — pass through as-is; payload is whatever the
            # model emitted (possibly already a stringified JSON).
            return payload
        assert self._adapter is not None  # narrowing for type-checkers
        try:
            parsed = self._adapter.validate_json(payload)
        except (ValidationError, json.JSONDecodeError) as exc:
            raise OutputValidationError(
                f"Output for {self.name()} failed validation: {exc}"
            ) from exc
        if not self._is_wrapped:
            return parsed
        # Wrapped case: unwrap the dict.
        if isinstance(parsed, dict):
            if WRAPPER_KEY not in parsed:
                raise OutputValidationError(
                    f"Wrapped output missing required key {WRAPPER_KEY!r}: {payload!r}"
                )
            return parsed[WRAPPER_KEY]
        # Mapping-but-not-dict (e.g. TypedDict at runtime) — still indexable.
        try:
            return parsed[WRAPPER_KEY]  # type: ignore[index]
        except (KeyError, TypeError) as exc:
            raise OutputValidationError(
                f"Wrapped output of {type(parsed).__name__} missing {WRAPPER_KEY!r}"
            ) from exc

    @property
    def is_wrapped(self) -> bool:
        """Whether the schema wraps the type in ``{"response": ...}``."""
        return self._is_wrapped

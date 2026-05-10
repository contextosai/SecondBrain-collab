"""Pydantic models for prompt specs and rendered prompts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

PromptStatus = Literal["active", "deprecated", "experimental"]
PromptKind = Literal["chat", "text", "router", "grader", "extractor", "messages"]
PromptEngine = Literal["minimal", "jinja2"]
PromptVariableType = Literal[
    "str",
    "int",
    "float",
    "bool",
    "json",
    "list[str]",
    "list[int]",
    "list[float]",
    "list[bool]",
]
PromptRole = Literal["system", "developer", "user", "assistant"]
PromptJudgeInput = Literal[
    "request_text",
    "response_text",
    "context_text",
    "rendered_prompt_text",
    "callsite",
    "session_id",
    "trace_id",
]


class PromptVariableSpec(BaseModel):
    name: str
    type: PromptVariableType = "str"
    required: bool = True
    default: Any = None
    description: str = ""
    allowed_values: list[Any] = Field(default_factory=list)
    secret: bool = False
    max_length: int | None = Field(default=None, ge=1)


class PromptMessageSpec(BaseModel):
    role: PromptRole
    content: str


class PromptIncludeSpec(BaseModel):
    prompt: str
    version: str | None = None
    when: str | None = None
    role: PromptRole | None = None


class PromptJudgeSpec(BaseModel):
    prompt: str
    version: str | None = None
    when_inputs_present: list[PromptJudgeInput] = Field(min_length=1)


class PromptSpec(BaseModel):
    id: str
    version: str
    status: PromptStatus = "active"
    kind: PromptKind = "text"
    engine: PromptEngine = "minimal"
    description: str = ""
    owner: str | None = None
    tags: list[str] = Field(default_factory=list)
    variables: list[PromptVariableSpec] = Field(default_factory=list)
    defaults: dict[str, Any] = Field(default_factory=dict)
    messages: list[PromptMessageSpec] = Field(default_factory=list)
    text: str | None = None
    includes: list[PromptIncludeSpec] = Field(default_factory=list)
    judges: list[PromptJudgeSpec] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    output_schema_ref: str | None = None
    aliases: list[str] = Field(default_factory=list)
    deprecation_message: str | None = None

    @model_validator(mode="after")
    def _validate_shape(self) -> "PromptSpec":
        if self.text is None and not self.messages:
            raise ValueError("Prompt spec must define either text or messages")
        if self.text is not None and self.messages:
            raise ValueError("Prompt spec cannot define both text and messages")
        return self


@dataclass(frozen=True)
class PromptTemplate:
    prompt_id: str
    version: str
    text: str = ""
    source: str = "builtin"
    tags: frozenset[str] = frozenset()
    engine: str = "minimal"
    kind: str = "text"
    status: str = "active"
    description: str = ""
    messages: tuple[PromptMessageSpec, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    output_schema_ref: str | None = None
    aliases: tuple[str, ...] = ()
    deprecation_message: str | None = None
    variables: tuple[PromptVariableSpec, ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)
    judges: tuple[PromptJudgeSpec, ...] = ()


@dataclass(frozen=True)
class RenderedPrompt:
    prompt_id: str
    version: str
    engine: str
    rendered_text: str | None = None
    rendered_messages: tuple[dict[str, str], ...] = ()
    variables_used: tuple[str, ...] = ()
    variables_missing: tuple[str, ...] = ()
    render_hash: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    output_schema_ref: str | None = None
    judges: tuple[PromptJudgeSpec, ...] = ()

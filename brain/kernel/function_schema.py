"""Convert a Python function into a JSON schema usable as a tool spec.

Walks ``inspect.signature`` plus ``typing.get_type_hints``, parses the
docstring for parameter descriptions, and builds a Pydantic v2 model that
mirrors the function signature. The resulting JSON schema is then run
through :func:`brain.kernel.strict_schema.ensure_strict_json_schema` so it
is safe to register as a tool input schema.

Two ergonomic features worth knowing:

1. **Context injection.** If the first parameter is annotated as
   :class:`brain.kernel.run_context.RunContext` it is *not* exposed in the
   schema; instead :attr:`FuncSchema.takes_context` is set so callers know
   to inject the live context when invoking the function.
2. **Docstring extraction.** Google-, NumPy-, and Sphinx-style parameter
   sections are recognised by a small lexical scanner — no extra
   dependency. The free-form description above the parameter section
   becomes the tool description; per-parameter blurbs become field
   descriptions.

Example::

    from brain.kernel.function_schema import function_schema
    from brain.kernel.run_context import RunContext

    def add(ctx: RunContext, a: int, b: int = 1) -> int:
        '''Add two integers.

        Args:
            a: First operand.
            b: Second operand, defaults to 1.
        '''
        return a + b

    spec = function_schema(add)
    assert spec.takes_context is True
    assert spec.params_json_schema["properties"]["a"]["description"] == "First operand."
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, get_args, get_origin, get_type_hints

from pydantic import BaseModel, Field, create_model

from brain.kernel.run_context import RunContext
from brain.kernel.strict_schema import ensure_strict_json_schema

__all__ = [
    "DocstringStyle",
    "FuncDocumentation",
    "FuncSchema",
    "function_schema",
    "parse_docstring",
]


DocstringStyle = Literal["google", "numpy", "sphinx"]


@dataclass
class FuncDocumentation:
    """Parsed docstring metadata."""

    description: str | None
    param_descriptions: dict[str, str] = field(default_factory=dict)


@dataclass
class FuncSchema:
    """Result of :func:`function_schema`.

    Use :meth:`build_call_args` to convert validated Pydantic data back
    into ``(args, kwargs)`` matching the original signature, honouring
    ``VAR_POSITIONAL`` (``*args``) and ``VAR_KEYWORD`` (``**kwargs``).
    """

    name: str
    description: str | None
    params_pydantic_model: type[BaseModel]
    params_json_schema: dict[str, Any]
    signature: inspect.Signature
    takes_context: bool = False
    strict_json_schema: bool = True

    def build_call_args(self, data: BaseModel) -> tuple[list[Any], dict[str, Any]]:
        positional: list[Any] = []
        keyword: dict[str, Any] = {}
        seen_var_positional = False

        for idx, (name, param) in enumerate(self.signature.parameters.items()):
            if self.takes_context and idx == 0:
                continue
            value = getattr(data, name, None)
            if param.kind is param.VAR_POSITIONAL:
                positional.extend(value or [])
                seen_var_positional = True
            elif param.kind is param.VAR_KEYWORD:
                keyword.update(value or {})
            elif param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
                if seen_var_positional:
                    keyword[name] = value
                else:
                    positional.append(value)
            else:
                keyword[name] = value
        return positional, keyword


# ---------------------------------------------------------------------------
# Docstring parsing — small lexer that handles the three common styles.
# ---------------------------------------------------------------------------


_GOOGLE_HEADER = re.compile(r"^(Args|Arguments|Parameters)\s*:\s*$")
_GOOGLE_OTHER_HEADER = re.compile(
    r"^(Returns|Yields|Raises|Examples?|Notes?|Warnings?|See Also|References)\s*:\s*$"
)
_NUMPY_HEADER = re.compile(r"^(Parameters|Args)\s*$")
_NUMPY_OTHER_HEADER = re.compile(
    r"^(Returns|Yields|Raises|Examples?|Notes?|Warnings?|See Also|References)\s*$"
)
_NUMPY_UNDERLINE = re.compile(r"^-{3,}\s*$")
_SPHINX_PARAM = re.compile(r"^:param\s+([\w*]+)\s*:\s*(.*)$")
_GOOGLE_PARAM = re.compile(r"^([\w*]+)\s*(?:\([^)]*\))?\s*:\s*(.*)$")


def _detect_style(doc: str) -> DocstringStyle:
    if re.search(r"^:param\s", doc, re.MULTILINE):
        return "sphinx"
    lines = doc.splitlines()
    for i, line in enumerate(lines[:-1]):
        if _NUMPY_HEADER.match(line.strip()) and _NUMPY_UNDERLINE.match(lines[i + 1].strip()):
            return "numpy"
    return "google"


def _strip_indent(lines: list[str]) -> list[str]:
    stripped = [ln for ln in lines if ln.strip()]
    if not stripped:
        return lines
    indent = min(len(ln) - len(ln.lstrip(" ")) for ln in stripped)
    return [ln[indent:] if len(ln) >= indent else ln for ln in lines]


def parse_docstring(doc: str | None, style: DocstringStyle | None = None) -> FuncDocumentation:
    """Parse a docstring into a description + per-parameter descriptions."""
    if not doc:
        return FuncDocumentation(description=None)
    doc = inspect.cleandoc(doc)
    style = style or _detect_style(doc)
    lines = doc.splitlines()

    description_lines: list[str] = []
    param_descs: dict[str, str] = {}

    if style == "sphinx":
        for raw in lines:
            match = _SPHINX_PARAM.match(raw.strip())
            if match:
                param_descs[match.group(1).lstrip("*")] = match.group(2).strip()
            elif not raw.strip().startswith(":"):
                description_lines.append(raw)
        return FuncDocumentation(
            description="\n".join(description_lines).strip() or None,
            param_descriptions=param_descs,
        )

    in_params = False
    body: list[str] = []
    section: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if style == "google" and _GOOGLE_HEADER.match(stripped):
            in_params = True
            i += 1
            continue
        if (
            style == "numpy"
            and _NUMPY_HEADER.match(stripped)
            and i + 1 < len(lines)
            and _NUMPY_UNDERLINE.match(lines[i + 1].strip())
        ):
            in_params = True
            i += 2
            continue
        if in_params and style == "google" and stripped and not line.startswith(" "):
            # New top-level section header (e.g. "Returns:") — end of params block.
            if _GOOGLE_OTHER_HEADER.match(stripped) or _GOOGLE_HEADER.match(stripped):
                in_params = False
                continue  # re-process this line in the next iteration
        if (
            in_params
            and style == "numpy"
            and _NUMPY_OTHER_HEADER.match(stripped)
            and i + 1 < len(lines)
            and _NUMPY_UNDERLINE.match(lines[i + 1].strip())
        ):
            in_params = False
            i += 2
            continue
        if in_params:
            section.append(line)
        else:
            body.append(line)
        i += 1

    if section:
        cleaned = _strip_indent(section)
        current_name: str | None = None
        current_desc: list[str] = []
        for line in cleaned:
            stripped = line.strip()
            if not stripped:
                if current_name is not None:
                    current_desc.append("")
                continue
            if not line.startswith(" "):
                match = _GOOGLE_PARAM.match(stripped)
                if match:
                    if current_name is not None:
                        param_descs[current_name] = " ".join(
                            s for s in (ln.strip() for ln in current_desc) if s
                        ).strip()
                    current_name = match.group(1).lstrip("*")
                    current_desc = [match.group(2)]
                    continue
            current_desc.append(stripped)
        if current_name is not None:
            param_descs[current_name] = " ".join(
                s for s in (ln.strip() for ln in current_desc) if s
            ).strip()

    description = "\n".join(body).strip() or None
    return FuncDocumentation(description=description, param_descriptions=param_descs)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def function_schema(
    func: Callable[..., Any],
    *,
    name_override: str | None = None,
    description_override: str | None = None,
    docstring_style: DocstringStyle | None = None,
    use_docstring_info: bool = True,
    strict_json_schema: bool = True,
) -> FuncSchema:
    """Build a :class:`FuncSchema` from a plain Python function."""
    doc_info = (
        parse_docstring(inspect.getdoc(func), docstring_style)
        if use_docstring_info
        else FuncDocumentation(description=None)
    )

    try:
        hints = get_type_hints(func, include_extras=False)
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        # Stringified annotations referencing names not in scope: fall back
        # to raw __annotations__ and treat them as Any.
        hints = {}

    sig = inspect.signature(func)
    parameters = list(sig.parameters.items())
    takes_context = False
    field_params: list[tuple[str, inspect.Parameter]] = []

    if parameters:
        first_name, first_param = parameters[0]
        annotation = hints.get(first_name, first_param.annotation)
        if annotation is not inspect.Parameter.empty:
            origin = get_origin(annotation) or annotation
            if origin is RunContext:
                takes_context = True
            else:
                field_params.append((first_name, first_param))
        else:
            field_params.append((first_name, first_param))

    for name, param in parameters[1:]:
        annotation = hints.get(name, param.annotation)
        if annotation is not inspect.Parameter.empty:
            origin = get_origin(annotation) or annotation
            if origin is RunContext:
                raise ValueError(
                    f"RunContext parameter must come first in {func.__name__!r} "
                    f"(found at position {parameters.index((name, param))})"
                )
        field_params.append((name, param))

    fields: dict[str, tuple[Any, Any]] = {}
    for name, param in field_params:
        annotation = hints.get(name, param.annotation)
        if annotation is inspect.Parameter.empty:
            annotation = Any
        description = doc_info.param_descriptions.get(name)

        if param.kind is param.VAR_POSITIONAL:
            inner = annotation
            if get_origin(annotation) is tuple:
                args = get_args(annotation)
                if len(args) == 2 and args[1] is Ellipsis:
                    inner = args[0]
                else:
                    inner = Any
            fields[name] = (
                list[inner],  # type: ignore[valid-type]
                Field(default_factory=list, description=description),
            )
            continue

        if param.kind is param.VAR_KEYWORD:
            inner = annotation
            if get_origin(annotation) is dict:
                args = get_args(annotation)
                if len(args) == 2:
                    inner = args[1]
                else:
                    inner = Any
            fields[name] = (
                dict[str, inner],  # type: ignore[valid-type]
                Field(default_factory=dict, description=description),
            )
            continue

        if param.default is inspect.Parameter.empty:
            fields[name] = (annotation, Field(..., description=description))
        else:
            fields[name] = (annotation, Field(default=param.default, description=description))

    func_name = name_override or func.__name__
    model = create_model(f"{func_name}_args", __base__=BaseModel, **fields)
    schema = model.model_json_schema()
    if strict_json_schema:
        schema = ensure_strict_json_schema(schema)

    description = description_override if description_override is not None else doc_info.description

    return FuncSchema(
        name=func_name,
        description=description,
        params_pydantic_model=model,
        params_json_schema=schema,
        signature=sig,
        takes_context=takes_context,
        strict_json_schema=strict_json_schema,
    )

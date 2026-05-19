"""Strict-mode JSON Schema normaliser for tool/output schemas.

Many provider structured-output APIs (Anthropic tools, OpenAI responses
with ``strict: true``, Gemini's grammar mode) reject schemas that allow
unspecified properties, leave ``$ref`` mixed with peers, or use
``oneOf`` in nested positions. This module mutates a Pydantic-generated
schema in place to make it conform:

* every ``"type": "object"`` block gets ``"additionalProperties": false``
* the ``required`` array is rebuilt from ``properties`` (so every key is
  required — make a field optional by making it ``Field(default=None)``
  or wrapping it in ``Optional[...]``)
* ``items``, ``anyOf``, and ``allOf`` branches are walked recursively
* ``oneOf`` is fused into ``anyOf`` (semantically equivalent for
  discriminated unions but accepted in more contexts)
* a single-entry ``allOf`` is inlined
* ``"default": null`` is stripped (nullable schemas don't need it)
* a ``$ref`` that coexists with other keys (e.g. a per-call description)
  is resolved and inlined so the merged object is still strict

A pre-normalised empty schema (``{}``) is returned as a sentinel empty
object so callers always get something the provider will accept.

Example::

    from brain.kernel.strict_schema import ensure_strict_json_schema

    schema = MyPydanticModel.model_json_schema()
    strict = ensure_strict_json_schema(schema)
    # `strict` is safe to pass as `input_schema` to Anthropic tools.
"""

from __future__ import annotations

import copy
from typing import Any, TypeGuard

__all__ = [
    "StrictSchemaError",
    "ensure_strict_json_schema",
    "resolve_ref",
]


_EMPTY_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "required": [],
    "additionalProperties": False,
}


class StrictSchemaError(ValueError):
    """Raised when a schema can't be made strict (e.g. unresolvable $ref)."""


def ensure_strict_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a strict-mode copy of *schema* without mutating the input.

    The function deep-copies the input so callers can keep using the
    original Pydantic-generated dict. Pass an empty dict to receive the
    canonical empty-object schema.
    """
    if schema == {}:
        return copy.deepcopy(_EMPTY_OBJECT_SCHEMA)
    cloned = copy.deepcopy(schema)
    return _walk(cloned, path=(), root=cloned)


def _walk(node: Any, *, path: tuple[str, ...], root: dict[str, Any]) -> dict[str, Any]:
    if not _is_dict(node):
        raise StrictSchemaError(
            f"expected dict at {'/'.join(path) or '<root>'}, got {type(node).__name__}"
        )

    defs = node.get("$defs")
    if _is_dict(defs):
        for key, sub in defs.items():
            _walk(sub, path=(*path, "$defs", str(key)), root=root)

    definitions = node.get("definitions")
    if _is_dict(definitions):
        for key, sub in definitions.items():
            _walk(sub, path=(*path, "definitions", str(key)), root=root)

    typ = node.get("type")
    if typ == "object" and "additionalProperties" not in node:
        node["additionalProperties"] = False
    elif typ == "object" and node.get("additionalProperties") is True:
        raise StrictSchemaError(
            f"strict schemas may not allow additional properties (at {'/'.join(path) or '<root>'})"
        )

    properties = node.get("properties")
    if _is_dict(properties):
        node["required"] = list(properties.keys())
        node["properties"] = {
            key: _walk(prop, path=(*path, "properties", key), root=root)
            for key, prop in properties.items()
        }

    items = node.get("items")
    if _is_dict(items):
        node["items"] = _walk(items, path=(*path, "items"), root=root)

    any_of = node.get("anyOf")
    if _is_list(any_of):
        node["anyOf"] = [
            _walk(variant, path=(*path, "anyOf", str(i)), root=root)
            for i, variant in enumerate(any_of)
        ]

    one_of = node.get("oneOf")
    if _is_list(one_of):
        existing = node.get("anyOf", [])
        if not _is_list(existing):
            existing = []
        node["anyOf"] = list(existing) + [
            _walk(variant, path=(*path, "oneOf", str(i)), root=root)
            for i, variant in enumerate(one_of)
        ]
        node.pop("oneOf", None)

    all_of = node.get("allOf")
    if _is_list(all_of):
        if len(all_of) == 1:
            inlined = _walk(all_of[0], path=(*path, "allOf", "0"), root=root)
            node.update(inlined)
            node.pop("allOf", None)
        else:
            node["allOf"] = [
                _walk(entry, path=(*path, "allOf", str(i)), root=root)
                for i, entry in enumerate(all_of)
            ]

    if "default" in node and node["default"] is None:
        node.pop("default", None)

    ref = node.get("$ref")
    if ref and len(node) > 1:
        if not isinstance(ref, str):
            raise StrictSchemaError(f"$ref must be a string at {'/'.join(path) or '<root>'}")
        resolved = resolve_ref(root=root, ref=ref)
        if not _is_dict(resolved):
            raise StrictSchemaError(f"$ref {ref!r} did not resolve to an object")
        node.pop("$ref", None)
        # local keys win over inlined ones
        merged = {**resolved, **node}
        node.clear()
        node.update(merged)
        return _walk(node, path=path, root=root)

    return node


def resolve_ref(*, root: dict[str, Any], ref: str) -> Any:
    """Resolve an internal JSON-pointer ``$ref`` against *root*."""
    if not ref.startswith("#/"):
        raise StrictSchemaError(f"only internal #/ refs are supported, got {ref!r}")
    cursor: Any = root
    for segment in ref[2:].split("/"):
        if not _is_dict(cursor):
            raise StrictSchemaError(f"path traversal hit non-object resolving {ref!r}")
        cursor = cursor[segment]
    return cursor


def _is_dict(value: Any) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def _is_list(value: Any) -> TypeGuard[list[Any]]:
    return isinstance(value, list)

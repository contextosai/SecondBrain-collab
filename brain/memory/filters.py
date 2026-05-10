"""Portable operator syntax for filtering long-term memories.

Callers (CLI, MCP tools, agentic planners) pass filter dicts using a small
canonical vocabulary instead of writing SQL by hand:

    {"category": "preference"}
    {"importance": {"gte": 0.7}}
    {"content": {"icontains": "vegetarian"}}
    {"AND": [{"category": "habit"}, {"is_static": True}]}
    {"OR": [{"category": "habit"}, {"importance": {"gt": 0.8}}]}
    {"NOT": {"status": "deprecated"}}
    {"entities": {"in": ["python", "pytest"]}}

Supported leaf operators:
    eq, ne, gt, gte, lt, lte, in, nin, contains, icontains

Supported logical operators (case-insensitive keys):
    AND, OR, NOT  — keys are at the top level of the dict; values are dicts
    or lists of dicts.

Whitelisted columns map directly to ``long_term_memories`` columns; everything
else is rejected to keep this from becoming a SQL injection foothold.
``entities`` is special-cased: stored as JSON, matched via JSON-substring.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

_ALLOWED_COLUMNS: Final = frozenset(
    {
        "memory_id",
        "status",
        "category",
        "content",
        "importance",
        "access_count",
        "pinned",
        "source_type",
        "is_static",
        "is_forgotten",
        "is_latest",
        "parent_memory_id",
        "root_memory_id",
        "created_at",
        "updated_at",
        "last_accessed_at",
        "forget_after",
        "entities",
    }
)
_JSON_COLUMNS: Final = frozenset({"entities"})

_LEAF_OPS: Final = frozenset(
    {"eq", "ne", "gt", "gte", "lt", "lte", "in", "nin", "contains", "icontains"}
)
_LOGICAL_KEYS: Final = frozenset({"and", "or", "not"})


class FilterParseError(ValueError):
    """Raised when a filter dict can't be turned into a safe WHERE fragment."""


@dataclass(frozen=True)
class CompiledFilter:
    """SQL fragment + bound parameter list, ready to splice into a query."""

    sql: str
    params: tuple[Any, ...]

    def is_empty(self) -> bool:
        return not self.sql.strip()


def compile_filter(spec: dict[str, Any] | None) -> CompiledFilter:
    """Compile a filter spec into a parameterized SQL fragment.

    Returns an empty fragment when spec is ``None`` or empty so callers can
    splice ``WHERE {sql}`` only when ``not result.is_empty()``.
    """
    if not spec:
        return CompiledFilter(sql="", params=())
    if not isinstance(spec, dict):
        raise FilterParseError(f"filter spec must be a dict, got {type(spec).__name__}")
    sql, params = _compile_node(spec)
    return CompiledFilter(sql=sql, params=tuple(params))


def _compile_node(node: dict[str, Any]) -> tuple[str, list[Any]]:
    if not node:
        return "", []

    fragments: list[str] = []
    params: list[Any] = []

    for raw_key, value in node.items():
        key = str(raw_key)
        lkey = key.lower()
        if lkey in _LOGICAL_KEYS:
            sql, p = _compile_logical(lkey, value)
        else:
            if key not in _ALLOWED_COLUMNS:
                raise FilterParseError(f"unknown filter column: {key!r}")
            sql, p = _compile_leaf(key, value)
        if sql:
            fragments.append(sql)
            params.extend(p)

    if not fragments:
        return "", []
    if len(fragments) == 1:
        return fragments[0], params
    return "(" + " AND ".join(fragments) + ")", params


def _compile_logical(op: str, value: Any) -> tuple[str, list[Any]]:
    if op == "not":
        if not isinstance(value, dict):
            raise FilterParseError("NOT expects a single filter dict")
        sql, params = _compile_node(value)
        if not sql:
            return "", []
        return f"NOT {sql}", params

    if not isinstance(value, list) or not value:
        raise FilterParseError(f"{op.upper()} expects a non-empty list of filter dicts")

    fragments: list[str] = []
    params: list[Any] = []
    for child in value:
        if not isinstance(child, dict):
            raise FilterParseError(f"{op.upper()} children must be dicts")
        sql, p = _compile_node(child)
        if sql:
            fragments.append(sql)
            params.extend(p)
    if not fragments:
        return "", []
    if len(fragments) == 1:
        return fragments[0], params
    joiner = " AND " if op == "and" else " OR "
    return "(" + joiner.join(fragments) + ")", params


def _compile_leaf(column: str, spec: Any) -> tuple[str, list[Any]]:
    is_json = column in _JSON_COLUMNS
    column_expr = _column_expr(column, is_json=is_json)

    if isinstance(spec, dict):
        fragments: list[str] = []
        params: list[Any] = []
        for raw_op, operand in spec.items():
            op = str(raw_op).lower()
            if op not in _LEAF_OPS:
                raise FilterParseError(f"unknown operator on {column!r}: {raw_op!r}")
            sql, p = _operator_clause(column_expr, op, operand)
            fragments.append(sql)
            params.extend(p)
        if len(fragments) == 1:
            return fragments[0], params
        return "(" + " AND ".join(fragments) + ")", params

    # Bare scalar → eq, with json-wrapping for JSON columns.
    return _operator_clause(column_expr, "eq", spec)


def _column_expr(column: str, *, is_json: bool) -> str:
    # Raw identifier; column has already been whitelisted.
    return column


def _operator_clause(column: str, op: str, value: Any) -> tuple[str, list[Any]]:
    is_json = column in _JSON_COLUMNS

    if op in {"in", "nin"}:
        if not isinstance(value, (list, tuple)) or not value:
            raise FilterParseError(f"{op} expects a non-empty list")
        if is_json:
            # Match if any of the values appears in the JSON-encoded list.
            placeholders = " OR ".join([f"{column} LIKE ?"] * len(value))
            params = [f'%"{v}"%' for v in value]
            sql = f"({placeholders})"
            if op == "nin":
                sql = f"NOT {sql}"
            return sql, params
        placeholders = ",".join(["?"] * len(value))
        sql = f"{column} {'IN' if op == 'in' else 'NOT IN'} ({placeholders})"
        return sql, list(value)

    if op in {"contains", "icontains"}:
        if not isinstance(value, str):
            raise FilterParseError(f"{op} expects a string operand")
        like_value = f"%{value}%"
        if op == "icontains":
            return f"LOWER({column}) LIKE LOWER(?)", [like_value]
        return f"{column} LIKE ?", [like_value]

    if is_json and op == "eq":
        # Element-equality on JSON arrays.
        return f"{column} LIKE ?", [f'%"{value}"%']
    if is_json and op == "ne":
        return f"({column} IS NULL OR {column} NOT LIKE ?)", [f'%"{value}"%']

    sql_op = {
        "eq": "=",
        "ne": "!=",
        "gt": ">",
        "gte": ">=",
        "lt": "<",
        "lte": "<=",
    }[op]

    if isinstance(value, bool):
        # SQLite stores booleans as 0/1 in this schema.
        return f"{column} {sql_op} ?", [1 if value else 0]
    return f"{column} {sql_op} ?", [value]


__all__ = [
    "CompiledFilter",
    "FilterParseError",
    "compile_filter",
]

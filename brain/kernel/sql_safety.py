"""AST-based SQL safety checks for read-only execution paths.

The data agent runs LLM-generated SQL against SQLite. SQLite already enforces
``PRAGMA query_only = ON`` at execute time, but two problems remain:

* Multi-statement input slips past ``query_only`` because each statement is
  classified independently — a ``DROP TABLE`` in statement 2 is rejected only
  *after* statement 1 ran. We want to refuse the whole batch up front.
* DDL/DML errors surface as opaque ``sqlite3.Error``, so callers cannot
  distinguish "the SQL was structurally unsafe" from "the table didn't exist".
  The execution guard's anomaly-recovery loop should not waste an attempt
  rewriting a query that was never read-only.

This module gives the kernel a pure, dependency-light primitive built on the
:mod:`sqlparse` token tree (already a transitive dependency). It exposes one
inspection entry point and two thin convenience wrappers around it.

Three principles shaped the design:

* **One entry point.** :func:`inspect_sql` is the single source of truth. The
  ``is_read_only_sql`` and ``extract_table_refs`` helpers delegate to it so
  callers can never get a verdict and a table list that disagree about whether
  parsing succeeded.
* **Failures must reach a decision-maker.** The verdict separates ``ok`` (the
  SQL is provably read-only) from ``verifiable`` (parsing produced enough
  structure to make a confident judgement). A caller that drops one of these
  silently is asking for the bug we just prevented.
* **No I/O, no provider knowledge.** Pure token walking. Safe to import from
  kernel-leaf positions and to call inside hot paths.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import sqlparse
from sqlparse import tokens as T
from sqlparse.sql import (
    Function,
    Identifier,
    IdentifierList,
    Parenthesis,
    Statement,
    TokenList,
    Where,
)

__all__ = [
    "TableRef",
    "SqlVerdict",
    "SqlShape",
    "SqlInspection",
    "QueryTimedOut",
    "inspect_sql",
    "is_read_only_sql",
    "extract_table_refs",
    "primary_table_name",
    "extract_sql_shape",
    "query_deadline",
]


# Statement-level classifications produced by ``Statement.get_type()`` that we
# treat as read-only. ``UNKNOWN`` covers PRAGMA / EXPLAIN / WITH-led queries
# that sqlparse does not categorise but whose first significant keyword we
# inspect explicitly below.
_READ_ONLY_TYPES = frozenset({"SELECT", "UNKNOWN"})

# Keyword forms that may legitimately introduce a read-only statement when
# ``Statement.get_type()`` returns ``UNKNOWN``.
_READ_ONLY_LEADING_KEYWORDS = frozenset({"WITH", "EXPLAIN", "PRAGMA", "VALUES"})

# Pragmas that only read database metadata. Anything else is rejected — even
# ``PRAGMA query_only = ON`` is a setter and would let callers turn safety off.
_READ_ONLY_PRAGMAS = frozenset(
    {
        "table_info",
        "table_list",
        "index_info",
        "index_list",
        "foreign_key_list",
        "database_list",
        "compile_options",
        "schema_version",
        "user_version",
        "page_count",
        "page_size",
        "freelist_count",
        "integrity_check",
        "quick_check",
        "wal_checkpoint",
    }
)

# Anywhere these keywords appear in the token stream, the statement is
# unsafe — they cover SQL injection vectors that hide inside subqueries,
# CTE bodies, or trailing statements.
_REJECT_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "MERGE",
        "REPLACE",
        "TRUNCATE",
        "CREATE",
        "DROP",
        "ALTER",
        "ATTACH",
        "DETACH",
        "VACUUM",
        "REINDEX",
        "GRANT",
        "REVOKE",
        "ROLLBACK",
        "COMMIT",
        "SAVEPOINT",
        "RELEASE",
    }
)

_JOIN_KEYWORDS = frozenset(
    {
        "FROM",
        "JOIN",
        "INNER JOIN",
        "LEFT JOIN",
        "RIGHT JOIN",
        "FULL JOIN",
        "FULL OUTER JOIN",
        "LEFT OUTER JOIN",
        "RIGHT OUTER JOIN",
        "CROSS JOIN",
        "STRAIGHT_JOIN",
        "NATURAL JOIN",
    }
)


@dataclass(frozen=True)
class TableRef:
    """One table referenced in a FROM/JOIN clause.

    ``schema`` is the dotted qualifier when present (e.g. ``runtime_db`` in
    ``runtime_db.events``) — SQLite uses these for attached databases. ``raw``
    preserves the exact spelling as parsed, including any quoting, so callers
    that need to round-trip the identifier into another query can do so safely.
    """

    name: str
    schema: str | None = None
    raw: str = ""

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name


@dataclass(frozen=True)
class SqlVerdict:
    """Structured outcome of an SQL safety inspection.

    ``ok`` and ``verifiable`` together encode three distinct states:

    * ``ok=True, verifiable=True``    — provably read-only, safe to execute.
    * ``ok=False, verifiable=True``   — confirmed unsafe; ``reason`` explains.
    * ``ok=*,  verifiable=False``     — parsing did not produce enough
      structure to be sure. Callers MUST treat this as unsafe and surface the
      ``reason`` (e.g. an empty string, a parser error, an unclassified
      statement).

    ``ok`` defaults to ``False`` so a caller that forgets to check
    ``verifiable`` still fails closed.
    """

    ok: bool
    verifiable: bool
    reason: str = ""
    statement_count: int = 0
    root_keyword: str = ""

    @property
    def safe(self) -> bool:
        return self.ok and self.verifiable


@dataclass(frozen=True)
class SqlShape:
    """Columns referenced by each clause of a single SELECT statement.

    Built by walking the top-level tokens of the statement once: a SELECT
    projection appears in :attr:`select`, conditions inside ``WHERE`` appear
    in :attr:`where`, ``ON`` predicates in :attr:`join_on`, and so on.

    Useful for transparency ("this query filtered on `created_at` and
    `status`") and for narrowing schema introspection ("the WHERE clause
    references columns I should validate against the catalog first").

    Each tuple holds bare column names — schema qualifiers and table
    aliases are dropped, so ``u.name`` becomes ``name``. Function names like
    ``SUM`` and ``COUNT`` are stripped too; only the arguments survive.

    Order within a clause is preserved as parsed; duplicates are kept so a
    caller can distinguish ``WHERE a = 1 AND a > 0`` from ``WHERE a = 1``
    without re-parsing.
    """

    select: tuple[str, ...] = ()
    where: tuple[str, ...] = ()
    join_on: tuple[str, ...] = ()
    group_by: tuple[str, ...] = ()
    having: tuple[str, ...] = ()
    order_by: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not (
            self.select
            or self.where
            or self.join_on
            or self.group_by
            or self.having
            or self.order_by
        )

    def to_dict(self) -> dict[str, list[str]]:
        """Return a plain-dict view, omitting empty clauses.

        Convenient for log lines and JSON-bound result payloads.
        """
        result: dict[str, list[str]] = {}
        for clause in ("select", "where", "join_on", "group_by", "having", "order_by"):
            values = getattr(self, clause)
            if values:
                result[clause] = list(values)
        return result


@dataclass(frozen=True)
class SqlInspection:
    """Combined inspection result.

    ``tables`` lists every FROM/JOIN target reachable from the statement,
    including those inside CTE bodies and subqueries — useful for "what does
    this query touch overall?".

    ``outer_tables`` is the narrower subset that appears at the top of the
    statement (after any leading WITH ... AS (...) definitions). This is the
    "primary FROM": the table the user is querying as they see it. Use it
    when the answer to "which table is this question really about?" must
    point at the user-facing alias, not the underlying source inside a CTE.

    ``cte_names`` lists the CTE aliases the parser stripped from ``tables``.

    All three are best-effort: when ``verdict.verifiable`` is ``False`` they
    may be empty even if the input contained identifiers. Use the verdict to
    decide whether to trust them.
    """

    verdict: SqlVerdict
    tables: tuple[TableRef, ...] = ()
    outer_tables: tuple[TableRef, ...] = ()
    cte_names: frozenset[str] = field(default_factory=frozenset)
    shape: SqlShape = field(default_factory=SqlShape)

    @property
    def primary_table(self) -> TableRef | None:
        """The first outer FROM target, if any.

        ``None`` when the statement has no FROM (e.g. ``SELECT 1``), when only
        CTE-body tables exist, or when the verdict was unverifiable.
        """
        return self.outer_tables[0] if self.outer_tables else None


def inspect_sql(sql: str, *, allow_multi: bool = False) -> SqlInspection:
    """Inspect ``sql`` and return a verdict plus extracted identifiers.

    The default ``allow_multi=False`` rejects any input with more than one
    statement. SQLite executes only the first statement per call, but accepting
    multi-statement strings widens the surface for prompt-injection — the
    ``query_only`` PRAGMA does not help once the first statement has run.
    """
    text = (sql or "").strip()
    if not text:
        return SqlInspection(
            verdict=SqlVerdict(
                ok=False,
                verifiable=True,
                reason="empty SQL",
                statement_count=0,
            )
        )

    try:
        statements = [s for s in sqlparse.parse(text) if _has_content(s)]
    except Exception as exc:  # sqlparse rarely raises, but cover the path
        return SqlInspection(
            verdict=SqlVerdict(
                ok=False,
                verifiable=False,
                reason=f"parser error: {exc}",
            )
        )

    if not statements:
        return SqlInspection(
            verdict=SqlVerdict(
                ok=False,
                verifiable=True,
                reason="no statements found",
            )
        )

    if not allow_multi and len(statements) > 1:
        return SqlInspection(
            verdict=SqlVerdict(
                ok=False,
                verifiable=True,
                reason=(
                    f"multi-statement input ({len(statements)} statements) is rejected; "
                    "pass allow_multi=True to opt in"
                ),
                statement_count=len(statements),
            )
        )

    refs: list[TableRef] = []
    outer_refs: list[TableRef] = []
    cte_names: set[str] = set()
    root_keyword = ""

    for index, stmt in enumerate(statements):
        first = stmt.token_first(skip_ws=True, skip_cm=True)
        leading = ""
        if first is not None:
            # ``first`` may be a wrapped group (Identifier, Function, …) whose
            # ``.normalized`` echoes the whole statement. Use just the first
            # word so the allowlist check stays meaningful.
            leading = first.normalized.split(None, 1)[0].upper() if first.normalized else ""
        if index == 0:
            root_keyword = leading

        kind = stmt.get_type()
        if kind not in _READ_ONLY_TYPES:
            return SqlInspection(
                verdict=SqlVerdict(
                    ok=False,
                    verifiable=True,
                    reason=f"statement {index + 1} is {kind}, not a read-only query",
                    statement_count=len(statements),
                    root_keyword=root_keyword,
                )
            )

        if kind == "UNKNOWN":
            if leading == "PRAGMA":
                pragma_name = _first_pragma_name(stmt)
                if pragma_name is None or pragma_name.lower() not in _READ_ONLY_PRAGMAS:
                    return SqlInspection(
                        verdict=SqlVerdict(
                            ok=False,
                            verifiable=True,
                            reason=(
                                f"PRAGMA '{pragma_name}' is not on the read-only allowlist"
                                if pragma_name
                                else "PRAGMA without a recognised name"
                            ),
                            statement_count=len(statements),
                            root_keyword=root_keyword,
                        )
                    )
            elif leading not in _READ_ONLY_LEADING_KEYWORDS:
                return SqlInspection(
                    verdict=SqlVerdict(
                        ok=False,
                        verifiable=True,
                        reason=f"leading keyword '{leading}' is not on the read-only allowlist",
                        statement_count=len(statements),
                        root_keyword=root_keyword,
                    )
                )

        # Even a SELECT-typed statement can hide an INSERT/DROP inside a
        # subquery body via dialects we don't recognise. Walk the tokens once
        # and refuse on any reject keyword anywhere.
        reject = _find_reject_keyword(stmt)
        if reject is not None:
            return SqlInspection(
                verdict=SqlVerdict(
                    ok=False,
                    verifiable=True,
                    reason=f"statement contains forbidden keyword '{reject}'",
                    statement_count=len(statements),
                    root_keyword=root_keyword,
                )
            )

        _walk_for_refs(stmt, refs, cte_names)
        _collect_outer_refs(stmt, outer_refs)

    filtered = tuple(ref for ref in refs if ref.name.lower() not in cte_names)
    # Shape comes from the last statement: when allow_multi=True is on, the
    # earlier statements are typically setup pragmas; the last is what the
    # caller is actually answering with.
    shape = _shape_from_statement(statements[-1]) if statements else SqlShape()
    return SqlInspection(
        verdict=SqlVerdict(
            ok=True,
            verifiable=True,
            reason="",
            statement_count=len(statements),
            root_keyword=root_keyword,
        ),
        tables=filtered,
        outer_tables=tuple(outer_refs),
        cte_names=frozenset(cte_names),
        shape=shape,
    )


def is_read_only_sql(sql: str, *, allow_multi: bool = False) -> SqlVerdict:
    """Return just the verdict — convenience for callers that don't need tables."""
    return inspect_sql(sql, allow_multi=allow_multi).verdict


def extract_table_refs(sql: str) -> list[TableRef]:
    """Return tables referenced by FROM/JOIN clauses, excluding CTE aliases.

    Best-effort: returns ``[]`` on parse failure, matching the contract of the
    regex helper this replaces. Callers that need a hard pass/fail signal
    should use :func:`inspect_sql` and read ``verdict.verifiable``.
    """
    return list(inspect_sql(sql, allow_multi=True).tables)


def extract_sql_shape(sql: str) -> SqlShape:
    """Return per-clause column references for the outer SELECT.

    Best-effort: returns an empty :class:`SqlShape` when the statement is
    unparseable or contains no clauses we recognise. Wrap this with
    :func:`inspect_sql` if you need a verifiable verdict alongside.
    """
    return inspect_sql(sql, allow_multi=True).shape


def primary_table_name(sql: str) -> str | None:
    """Return the unqualified name of the outer-most FROM target, or ``None``.

    Skips CTE bodies and subqueries: for ``WITH x AS (SELECT * FROM emps)
    SELECT * FROM users``, the answer is ``users``, not ``emps`` — that
    matches what callers naming "the primary table" actually need.
    """
    ref = inspect_sql(sql, allow_multi=True).primary_table
    return ref.name if ref is not None else None


# ──────────────────────────────────────────────────────────────────────────────
# Query deadlines
# ──────────────────────────────────────────────────────────────────────────────


class QueryTimedOut(sqlite3.OperationalError):
    """Raised when a query exceeded its :func:`query_deadline` budget.

    Inherits ``sqlite3.OperationalError`` so callers that already catch
    SQLite operational errors keep working; new callers that want to react
    specifically to a timeout (vs. a missing column, a locked database, or
    any other operational error) can pin to this subtype.
    """

    def __init__(self, elapsed_s: float, limit_s: float) -> None:
        super().__init__(
            f"query exceeded deadline: {elapsed_s:.3f}s elapsed (limit {limit_s:.3f}s)"
        )
        self.elapsed_s = elapsed_s
        self.limit_s = limit_s


@contextmanager
def query_deadline(
    conn: sqlite3.Connection,
    timeout_s: float,
    *,
    check_every: int = 1000,
) -> Iterator[None]:
    """Cancel a SQL query that exceeds ``timeout_s`` wall-clock seconds.

    Wraps the connection in a SQLite progress handler that fires every
    ``check_every`` VDBE instructions (~microseconds) and aborts execution
    once the deadline passes. The current ``execute()`` raises
    :class:`sqlite3.OperationalError("interrupted")`, which this context
    manager re-raises as :class:`QueryTimedOut` carrying the actual elapsed
    time so callers can log and report it precisely.

    SQLite's ``busy_timeout`` PRAGMA bounds *lock waits*; it does NOT bound
    *query runtime*. A runaway query — a Cartesian join, a recursive CTE
    with a wrong termination predicate, an unindexed scan over a huge
    table — would otherwise consume the process until interrupt.

    Why a progress handler and not a thread + ``conn.interrupt()``? The
    progress handler runs in the same thread as the query, so it interacts
    cleanly with WAL mode, doesn't need a watchdog goroutine, and the
    cleanup is a single ``set_progress_handler(None, 0)`` in ``finally``.

    Validates ``timeout_s > 0`` to fail loudly on a misconfigured zero
    deadline (which would otherwise abort every query before it ran).
    """
    if timeout_s <= 0:
        raise ValueError(f"timeout_s must be > 0, got {timeout_s!r}")
    if check_every < 1:
        raise ValueError(f"check_every must be >= 1, got {check_every!r}")

    start = time.monotonic()
    deadline = start + timeout_s

    def _abort_if_overdue() -> int:
        return 1 if time.monotonic() >= deadline else 0

    conn.set_progress_handler(_abort_if_overdue, check_every)
    try:
        yield
    except sqlite3.OperationalError as exc:
        # ``interrupted`` is the message SQLite emits when a progress
        # handler returns nonzero. Re-raise as the timed-out subtype only
        # when the deadline has actually passed — otherwise an unrelated
        # interrupt (e.g. ``conn.interrupt()`` from another thread) keeps
        # its original error.
        elapsed = time.monotonic() - start
        if "interrupt" in str(exc).lower() and elapsed >= timeout_s:
            raise QueryTimedOut(elapsed, timeout_s) from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)


# ──────────────────────────────────────────────────────────────────────────────
# Internals
# ──────────────────────────────────────────────────────────────────────────────


def _has_content(stmt: Statement) -> bool:
    first = stmt.token_first(skip_ws=True, skip_cm=True)
    return first is not None


def _first_pragma_name(stmt: Statement) -> str | None:
    """Return the pragma name token that follows the leading PRAGMA keyword.

    sqlparse classifies ``PRAGMA`` itself as ``Token.Name`` rather than a
    keyword, so we match by spelling rather than ttype and then walk past
    whitespace/punctuation to the next significant token.
    """
    seen_pragma = False
    for tok in _flat_iter(stmt):
        text = tok.value
        if not seen_pragma:
            if text and text.upper() == "PRAGMA":
                seen_pragma = True
            continue
        if tok.ttype is T.Whitespace or tok.ttype is T.Punctuation:
            continue
        return text.strip().strip('"').strip("'")
    return None


def _find_reject_keyword(node: TokenList) -> str | None:
    for tok in _flat_iter(node):
        if tok.ttype is None:
            continue
        if tok.ttype in (T.Keyword, T.Keyword.DML, T.Keyword.DDL, T.Keyword.CTE):
            upper = tok.normalized.upper()
            if upper in _REJECT_KEYWORDS:
                return upper
    return None


def _flat_iter(node: TokenList) -> Iterator:
    """Yield every leaf token below ``node`` once."""
    if not hasattr(node, "tokens"):
        yield node
        return
    for tok in node.tokens:
        if hasattr(tok, "tokens"):
            yield from _flat_iter(tok)
        else:
            yield tok


def _record_target(target, refs: list[TableRef]) -> None:
    """Extract one or more table refs from the token that follows FROM/JOIN."""
    if isinstance(target, IdentifierList):
        for ident in target.get_identifiers():
            _record_target(ident, refs)
        return
    if isinstance(target, Identifier):
        real = target.get_real_name()
        schema = target.get_parent_name()
        if real:
            refs.append(TableRef(name=real, schema=schema, raw=target.value))
        return
    if isinstance(target, Parenthesis):
        # Sub-select after FROM/JOIN — the recursive walk will pick up its
        # inner tables; nothing to record at this level.
        return
    ttype = getattr(target, "ttype", None)
    if ttype is None:
        return
    if ttype in T.Keyword or ttype is T.Name:
        name = target.value.strip().strip('"').strip("`")
        if name:
            refs.append(TableRef(name=name, schema=None, raw=target.value))


def _column_leaves(node) -> Iterator[str]:
    """Yield bare column names below ``node``.

    Skips:
      * the table alias half of ``alias.column`` (the parent of an Identifier)
      * function names (``SUM`` in ``SUM(amount)``)
      * string / numeric literals and keywords

    Yields the head identifier of ``Identifier`` groups via ``get_real_name``,
    descends into ``Function`` parentheses, and walks any other ``TokenList``
    recursively. Bare ``Token.Name`` leaves yield their value.
    """
    if isinstance(node, Identifier):
        real = node.get_real_name()
        if real:
            yield real
        return
    if isinstance(node, Function):
        # ``Function`` = name Identifier + Parenthesis(args). Skip the name.
        for sub in node.tokens:
            if isinstance(sub, Parenthesis):
                yield from _column_leaves(sub)
        return
    if isinstance(node, IdentifierList):
        for sub in node.get_identifiers():
            yield from _column_leaves(sub)
        return
    if hasattr(node, "tokens"):
        for sub in node.tokens:
            yield from _column_leaves(sub)
        return
    if node.ttype is T.Name:
        yield node.value


def _shape_from_statement(stmt: Statement) -> SqlShape:
    """Walk top-level tokens of ``stmt`` and assign columns to clauses.

    Only the outermost SELECT contributes — subqueries and CTE bodies are
    skipped at this layer so the shape reflects the user-facing query, not
    its hidden internals.
    """
    select: list[str] = []
    where: list[str] = []
    join_on: list[str] = []
    group_by: list[str] = []
    having: list[str] = []
    order_by: list[str] = []

    state: str | None = None
    for tok in stmt.tokens:
        if tok.is_whitespace:
            continue
        upper = (tok.normalized or "").upper() if isinstance(tok.normalized, str) else ""
        if tok.ttype is T.Keyword.DML and upper == "SELECT":
            state = "select"
            continue
        if tok.ttype is T.Keyword:
            if upper == "FROM":
                state = None
                continue
            if upper in _JOIN_KEYWORDS:
                state = None
                continue
            if upper == "ON":
                state = "join_on"
                continue
            if upper.startswith("GROUP BY"):
                state = "group_by"
                continue
            if upper == "HAVING":
                state = "having"
                continue
            if upper.startswith("ORDER BY"):
                state = "order_by"
                continue
        if isinstance(tok, Where):
            where.extend(_column_leaves(tok))
            continue
        if state is None:
            continue
        bucket = {
            "select": select,
            "join_on": join_on,
            "group_by": group_by,
            "having": having,
            "order_by": order_by,
        }.get(state)
        if bucket is not None:
            bucket.extend(_column_leaves(tok))
            state = None  # next clause keyword reopens collection

    return SqlShape(
        select=tuple(select),
        where=tuple(where),
        join_on=tuple(join_on),
        group_by=tuple(group_by),
        having=tuple(having),
        order_by=tuple(order_by),
    )


def _collect_outer_refs(stmt: Statement, refs: list[TableRef]) -> None:
    """Collect FROM/JOIN targets from the statement's top level only.

    Skips Parenthesis groups (CTE bodies and subqueries) so the result is the
    user-facing primary table set. Token children of the top-level Statement
    are walked once, in order.
    """
    items = list(stmt.tokens)
    i = 0
    expect_cte_ident = False
    while i < len(items):
        tok = items[i]

        if tok.ttype is T.Keyword.CTE and tok.normalized.upper() == "WITH":
            expect_cte_ident = True
            i += 1
            continue

        if expect_cte_ident:
            # Step past the CTE definition list without descending into bodies.
            if isinstance(tok, (Identifier, IdentifierList)) or (
                tok.ttype is T.Whitespace
                or tok.ttype is T.Punctuation
                or (tok.ttype is T.Keyword and tok.normalized.upper() == "AS")
            ):
                i += 1
                continue
            # Anything else means the CTE list is finished (typically SELECT).
            expect_cte_ident = False

        if tok.ttype is T.Keyword and tok.normalized.upper() in _JOIN_KEYWORDS:
            j = i + 1
            while j < len(items) and (
                items[j].ttype is T.Whitespace or items[j].ttype is T.Punctuation
            ):
                j += 1
            if j < len(items) and not isinstance(items[j], Parenthesis):
                _record_target(items[j], refs)
            i = j + 1
            continue

        i += 1


def _walk_for_refs(node: TokenList, refs: list[TableRef], cte_names: set[str]) -> None:
    items = list(node.tokens) if hasattr(node, "tokens") else []
    i = 0
    expect_cte_ident = False
    while i < len(items):
        tok = items[i]

        if tok.ttype is T.Keyword.CTE and tok.normalized.upper() == "WITH":
            expect_cte_ident = True
            i += 1
            continue

        if expect_cte_ident:
            if isinstance(tok, IdentifierList):
                for ident in tok.get_identifiers():
                    if isinstance(ident, Identifier):
                        name = ident.get_name()
                        if name:
                            cte_names.add(name.lower())
                        for sub in ident.tokens:
                            if isinstance(sub, Parenthesis):
                                _walk_for_refs(sub, refs, cte_names)
                expect_cte_ident = False
                i += 1
                continue
            if isinstance(tok, Identifier):
                name = tok.get_name()
                if name:
                    cte_names.add(name.lower())
                for sub in tok.tokens:
                    if isinstance(sub, Parenthesis):
                        _walk_for_refs(sub, refs, cte_names)
                expect_cte_ident = False
                i += 1
                continue
            if (
                tok.ttype is T.Whitespace
                or tok.ttype is T.Punctuation
                or (tok.ttype is T.Keyword and tok.normalized.upper() == "AS")
            ):
                i += 1
                continue
            # Whatever this is, the CTE list is over.
            expect_cte_ident = False

        if tok.ttype is T.Keyword and tok.normalized.upper() in _JOIN_KEYWORDS:
            j = i + 1
            while j < len(items) and (
                items[j].ttype is T.Whitespace or items[j].ttype is T.Punctuation
            ):
                j += 1
            if j < len(items):
                _record_target(items[j], refs)
                if isinstance(items[j], Parenthesis):
                    _walk_for_refs(items[j], refs, cte_names)
            i = j + 1
            continue

        if isinstance(tok, (Parenthesis, Where, Identifier, IdentifierList)):
            _walk_for_refs(tok, refs, cte_names)

        i += 1

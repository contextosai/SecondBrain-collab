"""ExecPolicy DSL — declarative prefix-rule engine for tool and network gating.

Replaces the hardcoded ``_DANGEROUS_COMMAND_PATTERNS`` blocklist that
:class:`brain.kernel.hooks.DestructiveCommandBlockerHook` carried previously
with a declarative, validated rule file.

The DSL is intentionally tiny: every rule is one of two constructor calls
(``tool_rule(...)`` or ``network_rule(...)``) emitting a frozen dataclass.
Rule files are pure Python expressions evaluated under a *restricted*
namespace via :func:`compile` + :func:`exec` with ``__builtins__`` stripped
and only the two rule constructors exposed. No imports, no function
definitions, no comprehensions calling user code — just literal data plus
the two whitelisted calls.

Surface:

* Three-valued :class:`Decision` (``ALLOW`` < ``PROMPT`` < ``FORBIDDEN``);
  ``strictest`` aggregation rule.
* Prefix-style :class:`ToolRule` patterns with alternative tokens
  (``("git", ("reset", "push"))``), single-token wildcards (``"*"``), and
  trailing prefix wildcards on tool names (``"vault.*"``).
* Host-glob :class:`NetworkRule` with optional protocol scope.
* Per-rule ``match=[]`` / ``not_match=[]`` examples validated at
  policy-load time — if any example contradicts the pattern it claims to
  exercise, the entire load fails with :class:`PolicyValidationError`.
* Heuristic-fallback closure for tools with no matching rule, consulted
  via :class:`ToolCapabilities`.
* Overlay merge (``base.merge_overlay(extras)``) and runtime amendment
  (``append_tool_rule`` / ``append_network_rule``).
"""

from __future__ import annotations

import ast
import fnmatch
import os
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

from brain.kernel.contracts import ToolCapabilities

__all__ = [
    "Decision",
    "ExecPolicy",
    "HeuristicsFallback",
    "MatchedRule",
    "NetworkRule",
    "PolicyDecision",
    "PolicyValidationError",
    "ToolRule",
    "default_heuristics",
    "default_policy_path",
    "get_default_policy",
    "reset_default_policy",
]


# ---------------------------------------------------------------------------
# Decision aggregation
# ---------------------------------------------------------------------------


class Decision(StrEnum):
    """Three-valued enforcement verdict. Strictness order: ``FORBIDDEN`` >
    ``PROMPT`` > ``ALLOW``."""

    ALLOW = "allow"
    PROMPT = "prompt"
    FORBIDDEN = "forbidden"

    @classmethod
    def strictest(cls, decisions: Iterable[Decision]) -> Decision:
        """Return the strictest decision in *decisions*. Empty input → ``ALLOW``.

        Aggregation order is ``ALLOW`` < ``PROMPT`` < ``FORBIDDEN``; the
        worst decision wins. Aggregation happens once per ``check_*`` call
        after all matching rules contribute their verdicts.
        """
        rank = {cls.ALLOW: 0, cls.PROMPT: 1, cls.FORBIDDEN: 2}
        worst = cls.ALLOW
        seen = False
        for decision in decisions:
            seen = True
            if rank[decision] > rank[worst]:
                worst = decision
        return worst if seen else cls.ALLOW


def _coerce_decision(raw: Any) -> Decision:
    """Convert *raw* (str or Decision) into a :class:`Decision`. Raises
    :class:`ValueError` on unknown values so loader surfaces the offending
    rule."""
    if isinstance(raw, Decision):
        return raw
    if isinstance(raw, str):
        try:
            return Decision(raw.lower())
        except ValueError as exc:  # pragma: no cover — re-raised with context
            raise ValueError(
                f"decision must be one of {[d.value for d in Decision]!r}, got {raw!r}"
            ) from exc
    raise TypeError(f"decision must be str|Decision, got {type(raw).__name__}")


# ---------------------------------------------------------------------------
# Pattern matching
# ---------------------------------------------------------------------------


_WildcardLiteral = Literal["*"]
PatternToken = str | tuple[str, ...]
"""A single pattern position. Three shapes:

* exact string (``"rm"``)
* wildcard (``"*"`` — matches any single token)
* prefix wildcard (``"vault.*"`` — matches token starting with ``"vault."``)
* nested tuple of alternatives (``("reset", "push")``)

The trailing ``"*"`` convention also serves as the *tool-name* wildcard at
the head of a tool-rule pattern.
"""


def _match_pattern_token(pattern: PatternToken, token: str) -> bool:
    """Return True if *token* satisfies *pattern* at one positional slot."""
    if isinstance(pattern, str):
        if pattern == "*":
            return True
        if pattern.endswith(".*"):
            return token.startswith(pattern[:-1])
        return pattern == token
    if isinstance(pattern, tuple):
        return any(_match_pattern_token(alt, token) for alt in pattern)
    raise TypeError(f"unsupported pattern element {pattern!r}")


def _normalize_pattern(raw: Any) -> tuple[PatternToken, ...]:
    """Coerce a user-supplied pattern into a frozen tuple.

    Accepts list or tuple at the top level; nested alternatives normalised
    to tuples too. Strings stay strings.
    """
    if isinstance(raw, str):
        raise TypeError("pattern must be a tuple/list of tokens, got bare string")
    if not isinstance(raw, list | tuple):
        raise TypeError(f"pattern must be tuple/list, got {type(raw).__name__}")
    if len(raw) == 0:
        raise ValueError("pattern must contain at least one token")
    out: list[PatternToken] = []
    for slot in raw:
        if isinstance(slot, str):
            out.append(slot)
        elif isinstance(slot, list | tuple):
            alts = tuple(slot)
            if not alts:
                raise ValueError("pattern alternative tuple cannot be empty")
            if not all(isinstance(alt, str) for alt in alts):
                raise TypeError("pattern alternatives must be strings")
            out.append(alts)
        else:
            raise TypeError(
                f"pattern slot must be string or tuple of strings, got {type(slot).__name__}"
            )
    return tuple(out)


def _normalize_examples(raw: Any, *, field_name: str) -> tuple[tuple[str, ...], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list | tuple):
        raise TypeError(f"{field_name} must be a list of token tuples")
    out: list[tuple[str, ...]] = []
    for example in raw:
        if not isinstance(example, list | tuple):
            raise TypeError(f"{field_name} entries must be tuples of strings")
        tokens = tuple(example)
        if not all(isinstance(t, str) for t in tokens):
            raise TypeError(f"{field_name} entries must contain only strings")
        out.append(tokens)
    return tuple(out)


# ---------------------------------------------------------------------------
# Rule dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolRule:
    """Declarative gate over a tool invocation token sequence.

    A rule matches when ``len(pattern) <= len(tokens)`` and every pattern
    slot matches the corresponding token (prefix match; trailing tokens may
    be anything). A rule with a *single-element* pattern matches the bare
    tool name; a rule with multiple elements expects the second-and-beyond
    tokens to come from the tool's argument decomposition.

    Examples are validated at policy-load time — every entry in ``match``
    must satisfy :meth:`matches`, every entry in ``not_match`` must not.
    """

    pattern: tuple[PatternToken, ...]
    decision: Decision
    justification: str
    match: tuple[tuple[str, ...], ...] = ()
    not_match: tuple[tuple[str, ...], ...] = ()
    name: str | None = None

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        return "tool:" + " ".join(self._render_token(p) for p in self.pattern)

    @staticmethod
    def _render_token(token: PatternToken) -> str:
        if isinstance(token, str):
            return token
        return "(" + "|".join(token) + ")"

    def matches(self, tokens: Sequence[str]) -> bool:
        """Return True iff *tokens* satisfies this rule's pattern as a prefix."""
        if len(tokens) < len(self.pattern):
            return False
        for pat, tok in zip(self.pattern, tokens, strict=False):
            if not _match_pattern_token(pat, tok):
                return False
        return True


@dataclass(frozen=True, slots=True)
class NetworkRule:
    """Declarative gate over outbound network endpoints.

    ``host`` accepts an :func:`fnmatch`-style glob (e.g. ``"*.anthropic.com"``,
    ``"api.openai.com"``, ``"*"``). ``protocol`` may be one of ``"http"``,
    ``"https"``, or ``"*"`` (wildcard, default).

    Network rules do not carry examples — there is no second axis to
    validate against. Empty ``justification`` is forbidden by the loader
    to keep audit output meaningful.
    """

    host: str
    protocol: Literal["http", "https", "*"] = "*"
    decision: Decision = Decision.ALLOW
    justification: str = ""
    name: str | None = None

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        return f"net:{self.protocol}://{self.host}"

    def matches(self, host: str, protocol: str) -> bool:
        if not fnmatch.fnmatchcase(host.lower(), self.host.lower()):
            return False
        if self.protocol == "*":
            return True
        return self.protocol.lower() == protocol.lower()


@dataclass(frozen=True, slots=True)
class MatchedRule:
    """A rule that contributed a verdict to a :class:`PolicyDecision`."""

    rule_name: str
    decision: Decision
    justification: str


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Aggregated verdict from :meth:`ExecPolicy.check_tool` or
    :meth:`ExecPolicy.check_network`.

    ``decision`` is the strictest verdict among ``matched_rules`` (plus the
    heuristic fallback if no rules matched). ``heuristic_applied`` is True
    when the verdict came from :func:`HeuristicsFallback` rather than an
    explicit rule. ``capabilities_fallback`` carries the
    :class:`ToolCapabilities` the heuristic consulted (or None).
    """

    decision: Decision
    matched_rules: tuple[MatchedRule, ...] = ()
    heuristic_applied: bool = False
    capabilities_fallback: ToolCapabilities | None = None


# ---------------------------------------------------------------------------
# Heuristic fallback
# ---------------------------------------------------------------------------


class HeuristicsFallback(Protocol):
    """Closure that classifies an unmatched tool from its capabilities."""

    def __call__(self, tool_name: str, capabilities: ToolCapabilities | None) -> Decision: ...


def default_heuristics(tool_name: str, capabilities: ToolCapabilities | None) -> Decision:
    """Conservative default fallback.

    * ``is_destructive`` → ``PROMPT`` (destructive tools surface for
      confirmation rather than silent block — block belongs to an explicit
      rule).
    * ``is_read_only`` → ``ALLOW`` (idempotent reads are safe defaults).
    * Anything else → ``PROMPT`` (fail-safe: unknown tools surface for review).

    When *capabilities* is ``None`` (rare — most tools have at least
    ``ToolCapabilities()``), defaults to ``PROMPT``. Tool name is accepted
    so downstream policies can specialise without subclassing.
    """
    del tool_name  # default ignores name; users may override
    if capabilities is None:
        return Decision.PROMPT
    if capabilities.is_destructive:
        return Decision.PROMPT
    if capabilities.is_read_only and not capabilities.is_destructive:
        return Decision.ALLOW
    return Decision.PROMPT


# ---------------------------------------------------------------------------
# Validation error
# ---------------------------------------------------------------------------


class PolicyValidationError(ValueError):
    """Raised when a rule file's own ``match`` / ``not_match`` examples
    contradict the rule pattern, or when a required field is missing.

    Aggregates *all* failures into a single exception so operators see
    every problem in one pass rather than fixing one and re-running.
    """

    def __init__(self, path: Path | None, failures: list[str]) -> None:
        self.path = path
        self.failures = list(failures)
        location = f" ({path})" if path is not None else ""
        body = "\n  - ".join(failures)
        super().__init__(f"Policy validation failed{location}:\n  - {body}")


# ---------------------------------------------------------------------------
# Rule-file parser (restricted Python literal evaluator)
# ---------------------------------------------------------------------------


class _RuleFileLoader:
    """Evaluates a ``.rules`` file under a restricted namespace.

    Only two callables (``tool_rule`` and ``network_rule``) and the
    ``True``/``False``/``None`` literals are exposed. The file is parsed
    with :func:`ast.parse` and walked to reject anything that isn't a
    bare expression statement of one of the allowed calls. Arguments are
    evaluated with :func:`ast.literal_eval` per node.

    This is safer than ``exec(... , {'__builtins__': {}}, ns)`` because
    ``literal_eval`` rejects function calls, attribute access, lambdas,
    comprehensions, and `__import__` outright at the AST layer — there
    is no Python code path from a rule file to arbitrary I/O.
    """

    _ALLOWED_CALLS = frozenset({"tool_rule", "network_rule"})

    def __init__(self) -> None:
        self.tool_rules: list[ToolRule] = []
        self.network_rules: list[NetworkRule] = []

    def load_text(self, source: str, *, path: Path | None = None) -> None:
        try:
            tree = ast.parse(source, filename=str(path) if path else "<rules>")
        except SyntaxError as exc:
            raise PolicyValidationError(
                path, [f"syntax error: {exc.msg} (line {exc.lineno})"]
            ) from exc
        for node in tree.body:
            if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
                raise PolicyValidationError(
                    path,
                    [
                        f"only tool_rule(...) / network_rule(...) calls are allowed "
                        f"(line {node.lineno})"
                    ],
                )
            call = node.value
            if not isinstance(call.func, ast.Name) or call.func.id not in self._ALLOWED_CALLS:
                raise PolicyValidationError(
                    path,
                    [f"only tool_rule/network_rule are allowed (line {node.lineno})"],
                )
            if call.args:
                raise PolicyValidationError(
                    path,
                    [f"rule constructors require keyword args only (line {node.lineno})"],
                )
            kwargs: dict[str, Any] = {}
            for kw in call.keywords:
                if kw.arg is None:
                    raise PolicyValidationError(
                        path, [f"**kwargs unpacking not allowed (line {node.lineno})"]
                    )
                try:
                    kwargs[kw.arg] = ast.literal_eval(kw.value)
                except ValueError as exc:
                    raise PolicyValidationError(
                        path,
                        [
                            f"{call.func.id} argument {kw.arg!r} must be a literal "
                            f"(line {node.lineno}): {exc}"
                        ],
                    ) from exc
            if call.func.id == "tool_rule":
                self.tool_rules.append(_build_tool_rule(kwargs, line=node.lineno, path=path))
            else:
                self.network_rules.append(_build_network_rule(kwargs, line=node.lineno, path=path))


def _build_tool_rule(kwargs: dict[str, Any], *, line: int, path: Path | None) -> ToolRule:
    try:
        pattern = _normalize_pattern(kwargs.pop("pattern"))
        decision = _coerce_decision(kwargs.pop("decision"))
        justification = kwargs.pop("justification", "")
        if not isinstance(justification, str) or not justification.strip():
            raise ValueError("justification is required and must be a non-empty string")
        match = _normalize_examples(kwargs.pop("match", None), field_name="match")
        not_match = _normalize_examples(kwargs.pop("not_match", None), field_name="not_match")
        name = kwargs.pop("name", None)
        if name is not None and not isinstance(name, str):
            raise TypeError("name must be a string or None")
        if kwargs:
            raise TypeError(f"unexpected tool_rule kwargs: {sorted(kwargs.keys())!r}")
        return ToolRule(
            pattern=pattern,
            decision=decision,
            justification=justification.strip(),
            match=match,
            not_match=not_match,
            name=name,
        )
    except (TypeError, ValueError) as exc:
        raise PolicyValidationError(path, [f"tool_rule on line {line}: {exc}"]) from exc


def _build_network_rule(kwargs: dict[str, Any], *, line: int, path: Path | None) -> NetworkRule:
    try:
        host = kwargs.pop("host")
        if not isinstance(host, str) or not host:
            raise TypeError("host must be a non-empty string")
        protocol_raw = kwargs.pop("protocol", "*")
        if protocol_raw not in ("http", "https", "*"):
            raise ValueError(f"protocol must be one of 'http'|'https'|'*', got {protocol_raw!r}")
        decision = _coerce_decision(kwargs.pop("decision", "allow"))
        justification = kwargs.pop("justification", "")
        if not isinstance(justification, str) or not justification.strip():
            raise ValueError("justification is required and must be a non-empty string")
        name = kwargs.pop("name", None)
        if name is not None and not isinstance(name, str):
            raise TypeError("name must be a string or None")
        if kwargs:
            raise TypeError(f"unexpected network_rule kwargs: {sorted(kwargs.keys())!r}")
        return NetworkRule(
            host=host,
            protocol=protocol_raw,
            decision=decision,
            justification=justification.strip(),
            name=name,
        )
    except (TypeError, ValueError) as exc:
        raise PolicyValidationError(path, [f"network_rule on line {line}: {exc}"]) from exc


# ---------------------------------------------------------------------------
# ExecPolicy
# ---------------------------------------------------------------------------


# Tool names whose first argument set should be tokenised as a shell command
# (i.e. ``shell.exec`` / ``bash.run``-style tools where args carry the actual
# program + flags). These plug into :meth:`ExecPolicy._tokens_for_call`.
_SHELL_LIKE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "shell.exec",
        "shell.run",
        "bash.exec",
        "bash.run",
        "exec",
        "shell",
    }
)


class ExecPolicy:
    """Loaded rule set with tool + network check helpers.

    Construction is decoupled from disk I/O: pass ``tool_rules``/``network_rules``
    iterables directly, or load from a ``.rules`` file via :meth:`load`.
    Validation (the match/not-match examples self-check) happens at
    :meth:`load` time, not on every :meth:`check_*` call.

    Concurrency: append helpers are guarded by an internal lock so runtime
    amendments (e.g. an operator unlocking a tool from the CLI) cannot
    race with in-flight ``check_*`` calls. The check methods take a
    snapshot of the rule lists at entry; rules added concurrently apply
    to subsequent calls.
    """

    def __init__(
        self,
        *,
        tool_rules: Iterable[ToolRule] = (),
        network_rules: Iterable[NetworkRule] = (),
        heuristics: HeuristicsFallback | None = None,
    ) -> None:
        self._tool_rules: list[ToolRule] = list(tool_rules)
        self._network_rules: list[NetworkRule] = list(network_rules)
        self._heuristics: HeuristicsFallback = heuristics or default_heuristics
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    @classmethod
    def load(
        cls,
        path: Path,
        *,
        heuristics: HeuristicsFallback | None = None,
    ) -> ExecPolicy:
        """Load *path* and validate every ``match``/``not_match`` example.

        Raises :class:`PolicyValidationError` on the first batch of failures
        (parse errors, missing kwargs, type errors, *and* example
        mismatches are surfaced together in one exception).
        """
        path = Path(path)
        source = path.read_text(encoding="utf-8")
        loader = _RuleFileLoader()
        loader.load_text(source, path=path)
        cls._validate_examples(loader.tool_rules, path=path)
        return cls(
            tool_rules=loader.tool_rules,
            network_rules=loader.network_rules,
            heuristics=heuristics,
        )

    @classmethod
    def load_text(
        cls,
        source: str,
        *,
        heuristics: HeuristicsFallback | None = None,
        path: Path | None = None,
    ) -> ExecPolicy:
        """Load policy from in-memory text (test-friendly wrapper)."""
        loader = _RuleFileLoader()
        loader.load_text(source, path=path)
        cls._validate_examples(loader.tool_rules, path=path)
        return cls(
            tool_rules=loader.tool_rules,
            network_rules=loader.network_rules,
            heuristics=heuristics,
        )

    @staticmethod
    def _validate_examples(rules: list[ToolRule], *, path: Path | None) -> None:
        failures: list[str] = []
        for rule in rules:
            for example in rule.match:
                if not rule.matches(example):
                    failures.append(
                        f"rule {rule.display_name!r}: match example {list(example)!r} "
                        f"does not match its own pattern {list(rule.pattern)!r}"
                    )
            for example in rule.not_match:
                if rule.matches(example):
                    failures.append(
                        f"rule {rule.display_name!r}: not_match example {list(example)!r} "
                        f"unexpectedly matches its pattern {list(rule.pattern)!r}"
                    )
        if failures:
            raise PolicyValidationError(path, failures)

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------

    def tool_rules(self) -> tuple[ToolRule, ...]:
        with self._lock:
            return tuple(self._tool_rules)

    def network_rules(self) -> tuple[NetworkRule, ...]:
        with self._lock:
            return tuple(self._network_rules)

    @property
    def heuristics(self) -> HeuristicsFallback:
        return self._heuristics

    # ------------------------------------------------------------------
    # Tool checks
    # ------------------------------------------------------------------

    @staticmethod
    def _tokens_for_call(tool_name: str, arguments: dict | None) -> tuple[str, ...]:
        """Decompose *tool_name* + *arguments* into a flat token tuple.

        Mirrors how :class:`DestructiveCommandBlockerHook` flattens args today
        (see ``_flatten_args``) — values join into a whitespace string, then
        split. For shell-like tools, the ``command`` or ``argv`` argument is
        treated as the actual program tokens and prepended to the tool name
        so a ``shell.exec`` rule can match the inner command directly.
        """
        tokens: list[str] = [tool_name]
        args = arguments or {}
        if tool_name in _SHELL_LIKE_TOOL_NAMES:
            cmd = args.get("command") or args.get("argv") or args.get("cmd")
            tokens.extend(_argv_tokens(cmd))
            # Also surface other args as trailing tokens so a rule like
            # ("shell.exec", "rm", "-rf") matches whether the operator
            # passed them as a single command string or split.
            for key, value in args.items():
                if key in ("command", "argv", "cmd"):
                    continue
                tokens.extend(_value_tokens(value))
        else:
            for value in args.values():
                tokens.extend(_value_tokens(value))
        return tuple(t for t in tokens if t)

    def check_tool(
        self,
        tool_name: str,
        arguments: dict | None = None,
        *,
        capabilities: ToolCapabilities | None = None,
    ) -> PolicyDecision:
        """Evaluate *tool_name* + *arguments* against the loaded tool rules.

        Returns a :class:`PolicyDecision` whose ``decision`` is the
        strictest verdict among matched rules, falling back to
        :attr:`heuristics` when no rule matches. ``matched_rules`` is in
        rule-registration order (stable for explain output).
        """
        tokens = self._tokens_for_call(tool_name, arguments)
        with self._lock:
            rules_snapshot = tuple(self._tool_rules)
        matched: list[MatchedRule] = []
        for rule in rules_snapshot:
            if rule.matches(tokens):
                matched.append(
                    MatchedRule(
                        rule_name=rule.display_name,
                        decision=rule.decision,
                        justification=rule.justification,
                    )
                )
        if matched:
            return PolicyDecision(
                decision=Decision.strictest(m.decision for m in matched),
                matched_rules=tuple(matched),
                heuristic_applied=False,
                capabilities_fallback=capabilities,
            )
        verdict = self._heuristics(tool_name, capabilities)
        return PolicyDecision(
            decision=verdict,
            matched_rules=(),
            heuristic_applied=True,
            capabilities_fallback=capabilities,
        )

    # ------------------------------------------------------------------
    # Network checks
    # ------------------------------------------------------------------

    def check_network(
        self,
        *,
        host: str,
        protocol: str = "https",
    ) -> PolicyDecision:
        """Evaluate ``protocol://host`` against the loaded network rules.

        Network rules have no heuristic fallback — an unmatched endpoint
        defaults to ``ALLOW``. The network rule list is treated as an
        allow/deny *modifier*, not the sole gate; harder enforcement lives
        in :mod:`brain.kernel.sandbox` and the network policy filter.
        """
        with self._lock:
            rules_snapshot = tuple(self._network_rules)
        matched: list[MatchedRule] = []
        for rule in rules_snapshot:
            if rule.matches(host, protocol):
                matched.append(
                    MatchedRule(
                        rule_name=rule.display_name,
                        decision=rule.decision,
                        justification=rule.justification,
                    )
                )
        if matched:
            return PolicyDecision(
                decision=Decision.strictest(m.decision for m in matched),
                matched_rules=tuple(matched),
                heuristic_applied=False,
            )
        return PolicyDecision(decision=Decision.ALLOW, heuristic_applied=False)

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def append_tool_rule(self, rule: ToolRule) -> None:
        """Append *rule* at the end of the rule list (runtime amendment).

        The rule's own examples are not re-validated — callers building
        rules programmatically own their correctness; rules coming from disk
        already went through :meth:`load`.
        """
        if not isinstance(rule, ToolRule):
            raise TypeError(f"expected ToolRule, got {type(rule).__name__}")
        with self._lock:
            self._tool_rules.append(rule)

    def append_network_rule(self, rule: NetworkRule) -> None:
        if not isinstance(rule, NetworkRule):
            raise TypeError(f"expected NetworkRule, got {type(rule).__name__}")
        with self._lock:
            self._network_rules.append(rule)

    def merge_overlay(self, other: ExecPolicy) -> ExecPolicy:
        """Return a new policy with *other*'s rules appended after this one's.

        Tool rules: union with order preserved. A later rule with the *exact
        same pattern + alternatives* as an earlier one supersedes it (the
        earlier rule is dropped) — last-wins by pattern key, ordering
        preserved for unrelated rules. Network rules: union; per
        ``(host, protocol)`` pair the strictest decision wins.
        """
        if not isinstance(other, ExecPolicy):
            raise TypeError(f"expected ExecPolicy, got {type(other).__name__}")
        with self._lock:
            base_tool = list(self._tool_rules)
            base_net = list(self._network_rules)
        with other._lock:
            overlay_tool = list(other._tool_rules)
            overlay_net = list(other._network_rules)
        merged_tool = _merge_tool_rules(base_tool, overlay_tool)
        merged_net = _merge_network_rules(base_net, overlay_net)
        return ExecPolicy(
            tool_rules=merged_tool,
            network_rules=merged_net,
            heuristics=self._heuristics,
        )

    # ------------------------------------------------------------------
    # Explain
    # ------------------------------------------------------------------

    def explain(
        self,
        tool_name: str,
        arguments: dict | None = None,
        *,
        capabilities: ToolCapabilities | None = None,
    ) -> dict[str, Any]:
        """Return a JSON-serialisable explanation of the verdict for
        *tool_name*.

        Walks every loaded tool rule, records which matched, and surfaces
        the strictest decision + heuristic-fallback reason if applied.
        Designed for ``sb policy explain`` and audit-trail output.
        """
        tokens = self._tokens_for_call(tool_name, arguments)
        tested: list[dict[str, Any]] = []
        matched: list[MatchedRule] = []
        for rule in self.tool_rules():
            hit = rule.matches(tokens)
            tested.append(
                {
                    "rule": rule.display_name,
                    "pattern": [_pattern_to_jsonable(p) for p in rule.pattern],
                    "decision": rule.decision.value,
                    "justification": rule.justification,
                    "matched": hit,
                }
            )
            if hit:
                matched.append(
                    MatchedRule(
                        rule_name=rule.display_name,
                        decision=rule.decision,
                        justification=rule.justification,
                    )
                )
        if matched:
            final = Decision.strictest(m.decision for m in matched)
            heuristic = None
        else:
            final = self._heuristics(tool_name, capabilities)
            heuristic = {
                "decision": final.value,
                "capabilities": capabilities.to_dict() if capabilities else None,
                "rationale": (
                    "heuristic fallback consulted because no tool rule matched the command tokens"
                ),
            }
        return {
            "tool_name": tool_name,
            "arguments": arguments or {},
            "tokens": list(tokens),
            "final_decision": final.value,
            "tested_rules": tested,
            "matched_rules": [
                {
                    "rule": m.rule_name,
                    "decision": m.decision.value,
                    "justification": m.justification,
                }
                for m in matched
            ],
            "heuristic": heuristic,
        }


def _pattern_to_jsonable(token: PatternToken) -> Any:
    if isinstance(token, tuple):
        return list(token)
    return token


def _argv_tokens(value: Any) -> list[str]:
    """Coerce a ``command``/``argv`` argument into a list of string tokens."""
    if value is None:
        return []
    if isinstance(value, str):
        return value.split()
    if isinstance(value, list | tuple):
        return [str(item) for item in value]
    return [str(value)]


def _value_tokens(value: Any) -> list[str]:
    """Decompose an arbitrary tool-argument value into a list of tokens.

    Mirrors ``hooks._flatten_args`` for the destructive blocker but keeps
    tokens separate so prefix matching works. Dicts/lists/tuples flatten
    by value; scalars stringify and ``split()``.
    """
    if value is None:
        return []
    if isinstance(value, dict):
        out: list[str] = []
        for k, v in value.items():
            out.append(str(k))
            out.extend(_value_tokens(v))
        return out
    if isinstance(value, list | tuple | set):
        out = []
        for item in value:
            out.extend(_value_tokens(item))
        return out
    return str(value).split()


def _merge_tool_rules(base: list[ToolRule], overlay: list[ToolRule]) -> list[ToolRule]:
    """Merge *overlay* into *base*: same-pattern rules in overlay supersede
    base; otherwise both are kept in (base + overlay) order."""
    by_key: dict[tuple, ToolRule] = {}
    order: list[tuple] = []
    for rule in (*base, *overlay):
        key = (rule.pattern,)
        if key in by_key:
            # Last writer wins for the same pattern; refresh order to keep
            # overlay rules at their natural position.
            by_key[key] = rule
            order.remove(key)
            order.append(key)
        else:
            by_key[key] = rule
            order.append(key)
    return [by_key[k] for k in order]


def _merge_network_rules(base: list[NetworkRule], overlay: list[NetworkRule]) -> list[NetworkRule]:
    """Merge network rules: for each (host, protocol) pair, the strictest
    decision wins. Justification taken from the contributing rule of the
    winning decision (overlay preferred on ties)."""
    by_key: dict[tuple[str, str], NetworkRule] = {}
    order: list[tuple[str, str]] = []
    rank = {Decision.ALLOW: 0, Decision.PROMPT: 1, Decision.FORBIDDEN: 2}
    for rule in (*base, *overlay):
        key = (rule.host.lower(), rule.protocol.lower())
        existing = by_key.get(key)
        if existing is None or rank[rule.decision] >= rank[existing.decision]:
            by_key[key] = rule
            if key not in order:
                order.append(key)
    return [by_key[k] for k in order]


# ---------------------------------------------------------------------------
# Process-wide default policy
# ---------------------------------------------------------------------------


_default_policy: ExecPolicy | None = None
_default_lock = threading.Lock()


def default_policy_path() -> Path:
    """Path to the bundled ``default.rules`` file shipping with the kernel."""
    return Path(__file__).parent / "policies" / "default.rules"


def _user_overlay_paths() -> list[Path]:
    """Return the operator's ``~/.secondbrain/policies/*.rules`` files, sorted.

    Honours ``SECONDBRAIN_POLICY_DIR`` for tests + non-default homes.
    Missing directory → empty list (no error).
    """
    override = os.environ.get("SECONDBRAIN_POLICY_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".secondbrain" / "policies"
    if not base.is_dir():
        return []
    return sorted(p for p in base.glob("*.rules") if p.is_file())


def get_default_policy() -> ExecPolicy:
    """Return the process-singleton :class:`ExecPolicy`.

    Loads ``brain/kernel/policies/default.rules`` once, then overlays every
    ``*.rules`` file under ``~/.secondbrain/policies/`` (alphabetical) so
    operators can append local rules without editing the shipped file.

    Re-raises :class:`PolicyValidationError` from the default file so the
    hook layer can detect a missing/broken default and fall back to its
    hardcoded blocklist.
    """
    global _default_policy
    with _default_lock:
        if _default_policy is not None:
            return _default_policy
        policy = ExecPolicy.load(default_policy_path())
        for overlay_path in _user_overlay_paths():
            try:
                overlay = ExecPolicy.load(overlay_path)
            except PolicyValidationError:
                # Surface but don't crash — a broken user overlay should
                # not take down the default policy. The CLI surfaces this
                # explicitly via `sb policy validate`.
                continue
            policy = policy.merge_overlay(overlay)
        _default_policy = policy
        return _default_policy


def reset_default_policy() -> None:
    """Reset the process-singleton cache. Tests + ``sb policy`` consumers
    call this after editing rule files in-flight."""
    global _default_policy
    with _default_lock:
        _default_policy = None

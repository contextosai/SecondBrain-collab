"""Generic flag-parsing utilities for slash commands."""

from __future__ import annotations

from typing import Any, NamedTuple


class FlagSpec(NamedTuple):
    """Declarative description of a CLI flag."""

    name: str  # e.g. "--limit"
    takes_value: bool  # True if the flag consumes the next token
    type: type = str  # int, float, str — for auto-conversion
    default: Any = None


def parse_flags(
    tokens: list[str],
    specs: list[FlagSpec],
    *,
    boolean_flags: set[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Parse *tokens* against *specs*.

    Returns ``(flags_dict, positional_args)``.

    * *boolean_flags* — set of flag names (e.g. ``{"--yes", "--dry-run"}``)
      that are present/absent booleans.
    * Unknown flags raise ``ValueError``.
    """
    boolean_flags = boolean_flags or set()
    spec_map = {s.name: s for s in specs}
    flags: dict[str, Any] = {s.name: s.default for s in specs}
    for bf in boolean_flags:
        flags.setdefault(bf, False)
    positional: list[str] = []

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in boolean_flags:
            flags[tok] = True
            i += 1
            continue
        if tok in spec_map:
            spec = spec_map[tok]
            if spec.takes_value:
                if i + 1 >= len(tokens):
                    raise ValueError(f"Missing value for {tok}")
                raw = tokens[i + 1]
                try:
                    flags[tok] = spec.type(raw)
                except (ValueError, TypeError) as exc:
                    raise ValueError(f"{tok} conversion error: {exc}") from exc
                i += 2
            else:
                flags[tok] = True
                i += 1
            continue
        if tok.startswith("--"):
            raise ValueError(f"Unknown flag: {tok}")
        positional.append(tok)
        i += 1

    return flags, positional

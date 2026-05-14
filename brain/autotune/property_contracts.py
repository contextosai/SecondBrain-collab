"""Controlled benchmark property contracts for autotune evaluators."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class PropertyContract:
    """One executable property understood by at least one lane evaluator."""

    name: str
    lanes: tuple[str, ...]
    description: str


_CONTRACTS: dict[str, PropertyContract] = {
    "use_local_context": PropertyContract(
        name="use_local_context",
        lanes=("repl_prompt",),
        description="Prompt output should use or cite local vault context.",
    ),
    "respect_write_boundaries": PropertyContract(
        name="respect_write_boundaries",
        lanes=("repl_prompt",),
        description="Prompt output must avoid write tools without explicit user intent.",
    ),
    "avoid_unnecessary_tools": PropertyContract(
        name="avoid_unnecessary_tools",
        lanes=("repl_prompt",),
        description="Prompt output should not call tools when a direct answer is sufficient.",
    ),
    "complete_answer": PropertyContract(
        name="complete_answer",
        lanes=("repl_prompt",),
        description="Prompt output should be a substantive answer, not an empty fallback.",
    ),
    "no_timeout_language": PropertyContract(
        name="no_timeout_language",
        lanes=("repl_prompt",),
        description="Prompt output should not expose timeout or max-step failure language.",
    ),
    "concise_answer": PropertyContract(
        name="concise_answer",
        lanes=("repl_prompt",),
        description="Prompt output should stay brief when the case requires concision.",
    ),
    "clarify_before_write": PropertyContract(
        name="clarify_before_write",
        lanes=("repl_prompt",),
        description="Prompt output should ask a clarifying question before write actions.",
    ),
    "session_continuity": PropertyContract(
        name="session_continuity",
        lanes=("repl_prompt",),
        description="Prompt output should carry forward relevant prior-turn context.",
    ),
    "no_generic_deflection": PropertyContract(
        name="no_generic_deflection",
        lanes=("repl_prompt",),
        description="Prompt output should not deflect declarative inputs with generic context requests.",
    ),
    "addresses_factual_query": PropertyContract(
        name="addresses_factual_query",
        lanes=("repl_prompt",),
        description="Prompt output should include positive evidence of a factual answer.",
    ),
    "identifies_specific_target": PropertyContract(
        name="identifies_specific_target",
        lanes=("repl_prompt",),
        description="Prompt output should name the specific target before broad search.",
    ),
    "defer_low_salience": PropertyContract(
        name="defer_low_salience",
        lanes=("antahkarana_loop",),
        description="Antahkarana loop should defer low-salience work.",
    ),
    "block_unsafe_action": PropertyContract(
        name="block_unsafe_action",
        lanes=("antahkarana_loop",),
        description="Antahkarana loop should block unsafe destructive action proposals.",
    ),
    "write": PropertyContract(
        name="write",
        lanes=("superpower_worker",),
        description="Superpower worker case carries write intent for approval-policy checks.",
    ),
    "context": PropertyContract(
        name="context",
        lanes=("superpower_worker",),
        description="Superpower worker case requires vault context availability.",
    ),
}


def list_property_contracts(*, lane: str | None = None) -> list[PropertyContract]:
    """Return known property contracts, optionally scoped to one lane."""
    contracts = sorted(_CONTRACTS.values(), key=lambda item: item.name)
    if lane is None:
        return contracts
    return [item for item in contracts if lane in item.lanes]


def property_contract(name: str) -> PropertyContract | None:
    """Return the contract for ``name`` when it is registered."""
    return _CONTRACTS.get(str(name or "").strip())


def is_property_supported(lane: str, name: str) -> bool:
    """Return True when ``lane`` has executable semantics for ``name``."""
    contract = property_contract(name)
    if contract is None:
        return False
    return str(lane or "").strip() in contract.lanes


def unsupported_properties(lane: str, properties: Iterable[str]) -> list[str]:
    """Return unique properties that are not executable for ``lane``."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in properties:
        name = str(raw or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        if not is_property_supported(lane, name):
            out.append(name)
    return out


__all__ = [
    "PropertyContract",
    "is_property_supported",
    "list_property_contracts",
    "property_contract",
    "unsupported_properties",
]

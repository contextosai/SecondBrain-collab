"""Confirmation messages as first-class conversation state.

The kernel already has :mod:`brain.kernel.approvals` for asking the
operator to bless a tool call before it fires. That layer is great when
the approval is *out-of-band* — a registry, an asyncio.Event wakeup,
a UI panel.

This module covers the *in-band* case: the approval lives directly in
the session as a regular item. That matters when:

* The :class:`~brain.kernel.session.SQLiteSession` is the durable source
  of truth — a crash-and-resume must rediscover that the conversation
  is waiting on an answer just by reading its tail.
* The same channel that delivers user messages must also deliver
  approve/decline decisions (HTTP/SSE, gRPC stream, websocket).
* A client UI renders the prompt as a message bubble with two buttons
  rather than as a separate modal.

Three predicates are exposed:

* :func:`waits_for_confirmation` — the tail of history is a *pending*
  question (no decision yet). The agent should pause.
* :func:`has_confirmation_answer` — the tail of history is an *answered*
  question (decision present). The next turn should consume the answer.
* :func:`waits_for_user` — superset of the above; the tail is any
  confirmation message at all. Use this when the dispatcher just needs
  to know "do not auto-advance the loop".

Plus the message constructors :func:`confirmation_message`,
:func:`make_approval`, :func:`make_decline` so callers don't have to
remember the content shape.

These helpers treat a message as any :class:`Mapping` carrying at least
a ``role`` and a ``content`` dict — same shape the session protocol
already uses, so session items pass through unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

__all__ = [
    "confirmation_message",
    "decision_from",
    "has_confirmation_answer",
    "make_approval",
    "make_decline",
    "waits_for_confirmation",
    "waits_for_user",
]


# Content-shape conventions
# -------------------------
# A confirmation message is a session item whose ``content`` looks like::
#
#     {
#         "kind": "confirmation",
#         "id": "<stable id, echoed back in the decision>",
#         "question": "Run rm -rf /tmp/x?",
#         "decision": None | {"approved": bool, "reason": str},
#     }
#
# The flat dict (rather than a nested ``oneof``) keeps consumers from
# walking past a wrapper layer just to read the bit they care about.


_KIND = "confirmation"


SessionMessage = Mapping[str, Any]


def confirmation_message(
    question: str,
    *,
    id: str | None = None,
    role: str = "assistant",
) -> dict[str, Any]:
    """Build a fresh, *unanswered* confirmation session item.

    ``id`` is auto-generated if omitted; the caller is responsible for
    echoing it back in the decision message so a client cannot blanket-
    approve every pending question by sending a single "yes".
    """
    if not question:
        raise ValueError("confirmation question must be non-empty")
    return {
        "role": role,
        "content": {
            "kind": _KIND,
            "id": id or uuid4().hex,
            "question": question,
            "decision": None,
        },
    }


def make_approval(
    confirmation_id: str,
    *,
    role: str = "user",
    reason: str = "",
) -> dict[str, Any]:
    """Build an *approval* decision message for the given confirmation id."""
    if not confirmation_id:
        raise ValueError("confirmation_id is required")
    return {
        "role": role,
        "content": {
            "kind": _KIND,
            "id": confirmation_id,
            "question": "",
            "decision": {"approved": True, "reason": reason},
        },
    }


def make_decline(
    confirmation_id: str,
    *,
    role: str = "user",
    reason: str = "",
) -> dict[str, Any]:
    """Build a *decline* decision message for the given confirmation id."""
    if not confirmation_id:
        raise ValueError("confirmation_id is required")
    return {
        "role": role,
        "content": {
            "kind": _KIND,
            "id": confirmation_id,
            "question": "",
            "decision": {"approved": False, "reason": reason},
        },
    }


# ---------------------------------------------------------------------------
# Inspection
# ---------------------------------------------------------------------------


def _content_of(msg: SessionMessage) -> Mapping[str, Any]:
    content = msg.get("content") if isinstance(msg, Mapping) else None
    return content if isinstance(content, Mapping) else {}


def _is_confirmation(msg: SessionMessage) -> bool:
    return _content_of(msg).get("kind") == _KIND


def waits_for_confirmation(
    history: Sequence[SessionMessage],
) -> SessionMessage | None:
    """Return the trailing message iff it's a *pending* confirmation."""
    if not history:
        return None
    last = history[-1]
    content = _content_of(last)
    if content.get("kind") != _KIND:
        return None
    if not content.get("question"):
        return None
    if content.get("decision") is not None:
        return None
    return last


def has_confirmation_answer(
    history: Sequence[SessionMessage],
) -> tuple[bool, Mapping[str, Any] | None]:
    """Return ``(approved, decision_dict)`` iff the tail is an *answered*
    confirmation message.

    When the tail is not a confirmation, or is a still-pending one,
    returns ``(False, None)`` — callers should treat that as "no answer".
    """
    if not history:
        return False, None
    last = history[-1]
    content = _content_of(last)
    if content.get("kind") != _KIND:
        return False, None
    decision = content.get("decision")
    if not decision:
        return False, None
    return bool(decision.get("approved", False)), decision


def waits_for_user(
    history: Sequence[SessionMessage],
) -> SessionMessage | None:
    """Return the trailing message iff it's any confirmation message.

    Superset of :func:`waits_for_confirmation`: a *declined* answer also
    pauses the loop (the user said no, the agent should acknowledge
    before doing anything else).
    """
    if not history:
        return None
    last = history[-1]
    if not _is_confirmation(last):
        return None
    content = _content_of(last)
    if content.get("question") and content.get("decision") is None:
        return last
    decision = content.get("decision") or {}
    if decision and not decision.get("approved", True):
        return last
    return None


def decision_from(msg: SessionMessage) -> Mapping[str, Any] | None:
    """Return the decision payload from a confirmation message, or ``None``."""
    if not _is_confirmation(msg):
        return None
    decision = _content_of(msg).get("decision")
    return decision if decision else None

"""Retrieval tool that closes the reversible-compression loop.

When a large tool output is compressed, the model sees a high-signal digest with
an embedded ``<<restore:HASH ...>>`` marker. ``expand_digest`` is how the model
turns that marker back into the original bytes on demand — without it, the digest
would be a one-way door.

Retrieval is **bounded and paged** by design: the payload was compressed because
it was big, so handing the whole thing back verbatim would just re-flood the
context. The tool returns a window (``offset``/``limit``) and reports the total
size so the model can page through only what it needs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry

_DEFAULT_LIMIT = 8000
_MAX_LIMIT = 20000


def register_compression_tools(registry: "AgentToolRegistry") -> None:
    """Register the ``expand_digest`` retrieval tool on ``registry``."""
    from brain.agent.tools import ToolSpec

    registry.tools["expand_digest"] = ToolSpec(
        name="expand_digest",
        description=(
            "Retrieve the original content behind a compression digest marker. "
            "When a tool result was compressed you'll see a `<<restore:HASH ...>>` "
            "marker; pass that marker (or just the HASH) here to get the full "
            "payload back. Output is paged — it returns a window and reports the "
            "total size, so request the offset/limit you actually need rather than "
            "pulling a huge payload back into context."
        ),
        parameters={
            "type": "object",
            "properties": {
                "digest_ref": {
                    "type": "string",
                    "description": (
                        "A restore marker like '<<restore:ab12cd34ef56>>' or the bare "
                        "12-char hash from a compressed tool output."
                    ),
                },
                "offset": {
                    "type": "integer",
                    "description": "Character offset to start from (default 0).",
                },
                "limit": {
                    "type": "integer",
                    "description": (
                        f"Max characters to return (default {_DEFAULT_LIMIT}, "
                        f"capped at {_MAX_LIMIT})."
                    ),
                },
            },
            "required": ["digest_ref"],
        },
        fn=lambda args: _expand_digest(args),
        metadata={
            "tool_family": "compression",
            "search_aliases": ["restore", "expand", "uncompress", "original", "full payload"],
        },
    )


def _expand_digest(arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.kernel.compression import get_reversible_store

    digest_ref = str(arguments.get("digest_ref") or "").strip()
    if not digest_ref:
        return {"found": False, "error": "digest_ref is required."}

    original = get_reversible_store().retrieve(digest_ref)
    if original is None:
        # In-process, TTL-bounded: a miss means the digest was never stashed,
        # expired, or came from a different process. Point the model at the
        # durable fallback rather than failing opaquely.
        return {
            "found": False,
            "digest_ref": digest_ref,
            "error": (
                "No stored original for that digest (unknown, expired, or from a "
                "different session). If the compressed result carried an artifact_id, "
                "read that artifact instead."
            ),
        }

    total_chars = len(original)
    offset = _coerce_int(arguments.get("offset"), default=0, low=0, high=total_chars)
    limit = _coerce_int(arguments.get("limit"), default=_DEFAULT_LIMIT, low=1, high=_MAX_LIMIT)
    window = original[offset : offset + limit]
    end = offset + len(window)

    return {
        "found": True,
        "digest_ref": digest_ref,
        "content": window,
        "offset": offset,
        "returned_chars": len(window),
        "total_chars": total_chars,
        "truncated": end < total_chars,
        "next_offset": end if end < total_chars else None,
    }


def _coerce_int(value: Any, *, default: int, low: int, high: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return min(max(default, low), high)
    return min(max(n, low), high)

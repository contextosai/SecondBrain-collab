"""Bridge: convert marketing ContextPack to a ContextEnvelope.

Opt-in adapter — existing marketing flows continue to work unchanged.
Call to_context_envelope() when you want to feed a marketing compilation
result into the ContextOS injection pipeline.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from brain.contracts.envelopes import ContextEnvelope, PackRef

from .context_packs import ContextPack


def _pack_ref(pack_type: str, data: dict[str, Any]) -> tuple[str, PackRef]:
    """Create a content-addressed ref URI and PackRef for a pack dict."""
    raw = json.dumps(data, sort_keys=True, default=str)
    content_hash = hashlib.sha256(raw.encode()).hexdigest()[:16]
    ref = f"pack://{pack_type.lower()}/{content_hash}"
    return ref, PackRef(pack_type=pack_type, version="1.0.0", ref=ref, ttl_s=3600)


def to_context_envelope(
    ctx: ContextPack,
    user_id: str | None = None,
    purpose: str = "marketing",
) -> tuple[ContextEnvelope, dict[str, dict[str, Any]]]:
    """Convert a marketing ContextPack to a ContextEnvelope + pack store.

    Returns:
        (ContextEnvelope, pack_store) where pack_store maps ref URIs to
        their resolved dict data.
    """
    pack_store: dict[str, dict[str, Any]] = {}
    pack_refs: list[PackRef] = []

    content_data = asdict(ctx.content_pack) if ctx.content_pack else {}
    if content_data:
        ref_uri, pr = _pack_ref("MarketingSignalPack", content_data)
        pack_refs.append(pr)
        pack_store[ref_uri] = content_data

    policy_data = ctx.policy_pack if isinstance(ctx.policy_pack, dict) else {}
    if policy_data:
        ref_uri, pr = _pack_ref("PolicyPack", policy_data)
        pack_refs.append(pr)
        pack_store[ref_uri] = policy_data

    tools_data = ctx.tools_pack if isinstance(ctx.tools_pack, dict) else {}
    if tools_data:
        ref_uri, pr = _pack_ref("InventoryContextPack", tools_data)
        pack_refs.append(pr)
        pack_store[ref_uri] = tools_data

    envelope = ContextEnvelope(
        envelope_id=f"ctxenv_{uuid4().hex[:12]}",
        purpose=purpose,  # type: ignore[arg-type]
        user_sid=user_id or "",
        created_at=datetime.now(timezone.utc).isoformat(),
        packs=pack_refs,
        lineage_ref=f"lineage://marketing/{uuid4().hex[:8]}",
    )

    return envelope, pack_store

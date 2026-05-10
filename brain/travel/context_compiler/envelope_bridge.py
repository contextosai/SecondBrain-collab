"""Bridge: convert travel CompiledContextPack to a ContextEnvelope.

This is an opt-in adapter — existing travel flows continue to work
unchanged.  Call to_context_envelope() when you want to feed a travel
compilation result into the ContextOS injection pipeline.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from brain.contracts.envelopes import ContextEnvelope, PackRef

from .schemas import CompiledContextPack


def _pack_ref(pack_type: str, data: dict[str, Any]) -> tuple[str, PackRef]:
    """Create a content-addressed ref URI and PackRef for a pack dict."""
    raw = json.dumps(data, sort_keys=True, default=str)
    content_hash = hashlib.sha256(raw.encode()).hexdigest()[:16]
    ref = f"pack://{pack_type.lower()}/{content_hash}"
    return ref, PackRef(pack_type=pack_type, version="1.0.0", ref=ref, ttl_s=3600)


def to_context_envelope(
    compiled: CompiledContextPack,
    user_id: str = "",
    purpose: str = "planning",
) -> tuple[ContextEnvelope, dict[str, dict[str, Any]]]:
    """Convert a travel CompiledContextPack to a ContextEnvelope + pack store.

    Returns:
        (ContextEnvelope, pack_store) where pack_store maps ref URIs to
        their resolved dict data.  The caller passes pack_store into
        ContextInjector.build_plan().
    """
    pack_store: dict[str, dict[str, Any]] = {}
    pack_refs: list[PackRef] = []

    user_data = compiled.user.to_dict() if compiled.user else {}
    if user_data:
        ref_uri, pr = _pack_ref("PreferencePack", user_data)
        pack_refs.append(pr)
        pack_store[ref_uri] = user_data

    trip_data: dict[str, Any] = {}
    if compiled.real_time:
        trip_data["real_time"] = compiled.real_time.to_dict()
    if compiled.trip_spec:
        trip_data["trip_spec"] = compiled.trip_spec
    if trip_data:
        ref_uri, pr = _pack_ref("TripStatePack", trip_data)
        pack_refs.append(pr)
        pack_store[ref_uri] = trip_data

    policy_data = compiled.policy.to_dict() if compiled.policy else {}
    if policy_data:
        ref_uri, pr = _pack_ref("PolicyPack", policy_data)
        pack_refs.append(pr)
        pack_store[ref_uri] = policy_data

    session_data = compiled.session.to_dict() if compiled.session else {}
    if session_data:
        ref_uri, pr = _pack_ref("ConversationPack", session_data)
        pack_refs.append(pr)
        pack_store[ref_uri] = session_data

    envelope = ContextEnvelope(
        envelope_id=f"ctxenv_{uuid4().hex[:12]}",
        purpose=purpose,  # type: ignore[arg-type]
        user_sid=user_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        packs=pack_refs,
        lineage_ref=f"lineage://travel/{uuid4().hex[:8]}",
    )

    return envelope, pack_store

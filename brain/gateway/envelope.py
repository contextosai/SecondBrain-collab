"""Channel-normalized message envelope."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


@dataclass
class MessageEnvelope:
    envelope_id: str
    ts: str
    channel: str
    peer_id: str
    text: str
    thread_id: str | None = None
    attachments: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        channel: str,
        peer_id: str,
        text: str,
        thread_id: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "MessageEnvelope":
        return cls(
            envelope_id=f"env_{uuid4().hex[:16]}",
            ts=datetime.now(timezone.utc).isoformat(),
            channel=channel,
            peer_id=peer_id,
            text=text,
            thread_id=thread_id,
            attachments=attachments,
            metadata=metadata or {},
        )

    def session_key(self, *, scope: str = "per_peer", person_id: str | None = None) -> str:
        person = self._session_component(
            person_id or self._fallback_person_id(), fallback_prefix="person"
        )
        channel = self._session_component(self.channel, fallback_prefix="channel")
        if scope == "main_only":
            return "main"
        if scope == "per_channel_peer":
            return f"cp:{channel}:{person}"
        if scope == "per_thread":
            if self.thread_id:
                thread = self._session_component(self.thread_id, fallback_prefix="thread")
                return f"th:{channel}:{thread}:{person}"
            return f"cp:{channel}:{person}"
        return f"p:{person}"

    def _fallback_person_id(self) -> str:
        digest = hashlib.sha256(f"{self.channel}:{self.peer_id}".encode("utf-8")).hexdigest()
        return f"anon_{digest[:24]}"

    @staticmethod
    def _session_component(value: str | None, *, fallback_prefix: str) -> str:
        raw = str(value or "").strip()
        cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", raw)
        cleaned = re.sub(r"_+", "_", cleaned).strip("._-")
        cleaned = re.sub(r"[._-]{2,}", "_", cleaned)
        cleaned = cleaned.strip("._-")
        if not cleaned:
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12] if raw else "empty"
            cleaned = f"{fallback_prefix}_{digest}"
        return cleaned[:96]

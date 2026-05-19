"""Data models for review-first social drafts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class SocialDraftStatus(str, Enum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    NEEDS_REVISION = "needs_revision"
    REJECTED = "rejected"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class SocialDraftFormat(str, Enum):
    SHORT_POST = "short_post"
    MINI_THREAD = "mini_thread"
    REPLY_TEMPLATE = "reply_template"
    AGENT_ENGINEERING_NOTE = "agent_engineering_note"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_datetime(value: str | None) -> datetime:
    if not value:
        return utc_now()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return utc_now()
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass
class SocialDraft:
    """A local social post candidate that requires review before external publishing."""

    draft_id: str
    platform: str
    text: str
    pillar: str
    post_format: SocialDraftFormat
    status: SocialDraftStatus = SocialDraftStatus.PROPOSED
    source_refs: list[str] = field(default_factory=list)
    audience: str = ""
    cta_posture: str = "none"
    link_policy: str = "sparse"
    confidence: str = "medium"
    quality_score: float | None = None
    reviewer: str = ""
    review_notes: str = ""
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "platform": self.platform,
            "text": self.text,
            "pillar": self.pillar,
            "post_format": self.post_format.value,
            "status": self.status.value,
            "source_refs": list(self.source_refs),
            "audience": self.audience,
            "cta_posture": self.cta_posture,
            "link_policy": self.link_policy,
            "confidence": self.confidence,
            "quality_score": self.quality_score,
            "reviewer": self.reviewer,
            "review_notes": self.review_notes,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SocialDraft":
        return cls(
            draft_id=str(payload.get("draft_id", "")),
            platform=str(payload.get("platform", "x")),
            text=str(payload.get("text", "")),
            pillar=str(payload.get("pillar", "")),
            post_format=SocialDraftFormat(str(payload.get("post_format", "short_post"))),
            status=SocialDraftStatus(str(payload.get("status", "proposed"))),
            source_refs=[
                str(item).strip()
                for item in (payload.get("source_refs") or [])
                if str(item).strip()
            ],
            audience=str(payload.get("audience", "")),
            cta_posture=str(payload.get("cta_posture", "none")),
            link_policy=str(payload.get("link_policy", "sparse")),
            confidence=str(payload.get("confidence", "medium")),
            quality_score=_parse_score(payload.get("quality_score")),
            reviewer=str(payload.get("reviewer", "")),
            review_notes=str(payload.get("review_notes", "")),
            created_at=parse_datetime(str(payload.get("created_at") or "")),
            updated_at=parse_datetime(str(payload.get("updated_at") or "")),
            metadata=dict(payload.get("metadata") or {}),
        )


def _parse_score(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None

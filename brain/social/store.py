"""File-backed store for review-first social drafts."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from brain.social.models import (
    SocialDraft,
    SocialDraftFormat,
    SocialDraftStatus,
    utc_now,
)


class SocialDraftStore:
    """Persist local social draft records under the configured state directory."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    @classmethod
    def from_state_dir(cls, state_dir: Path | str) -> "SocialDraftStore":
        return cls(Path(state_dir) / "social" / "drafts.json")

    def create(
        self,
        *,
        platform: str,
        text: str,
        pillar: str,
        post_format: SocialDraftFormat,
        source_refs: list[str] | None = None,
        audience: str = "",
        cta_posture: str = "none",
        link_policy: str = "sparse",
        confidence: str = "medium",
        quality_score: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SocialDraft:
        cleaned_text = text.strip()
        if not cleaned_text:
            raise ValueError("social draft text is required")
        draft = SocialDraft(
            draft_id=f"sd_{uuid.uuid4().hex[:12]}",
            platform=platform.strip().lower() or "x",
            text=cleaned_text,
            pillar=pillar.strip(),
            post_format=post_format,
            source_refs=[item.strip() for item in (source_refs or []) if item.strip()],
            audience=audience.strip(),
            cta_posture=cta_posture.strip() or "none",
            link_policy=link_policy.strip() or "sparse",
            confidence=confidence.strip() or "medium",
            quality_score=quality_score,
            metadata=dict(metadata or {}),
        )
        payload = self._load()
        payload.setdefault("drafts", {})[draft.draft_id] = draft.to_dict()
        self._save(payload)
        return draft

    def list(
        self,
        *,
        platform: str | None = None,
        status: SocialDraftStatus | None = None,
    ) -> list[SocialDraft]:
        rows = [SocialDraft.from_dict(item) for item in self._load().get("drafts", {}).values()]
        if platform:
            normalized = platform.strip().lower()
            rows = [row for row in rows if row.platform == normalized]
        if status:
            rows = [row for row in rows if row.status == status]
        return sorted(rows, key=lambda row: (row.updated_at, row.created_at), reverse=True)

    def get(self, draft_id: str) -> SocialDraft | None:
        row = self._load().get("drafts", {}).get(draft_id)
        if not isinstance(row, dict):
            return None
        return SocialDraft.from_dict(row)

    def review(
        self,
        draft_id: str,
        *,
        status: SocialDraftStatus,
        reviewer: str = "operator",
        notes: str = "",
    ) -> SocialDraft | None:
        payload = self._load()
        row = payload.get("drafts", {}).get(draft_id)
        if not isinstance(row, dict):
            return None
        draft = SocialDraft.from_dict(row)
        draft.status = status
        draft.reviewer = reviewer.strip() or "operator"
        draft.review_notes = notes.strip()
        draft.updated_at = utc_now()
        payload["drafts"][draft.draft_id] = draft.to_dict()
        self._save(payload)
        return draft

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": "social_drafts.v1", "drafts": {}}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"schema_version": "social_drafts.v1", "drafts": {}}
        if not isinstance(payload, dict):
            return {"schema_version": "social_drafts.v1", "drafts": {}}
        drafts = payload.get("drafts")
        if not isinstance(drafts, dict):
            payload["drafts"] = {}
        payload.setdefault("schema_version", "social_drafts.v1")
        return payload

    def _save(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
            encoding="utf-8",
        )

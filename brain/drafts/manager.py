"""DraftManager — filesystem lifecycle for email/message drafts.

Drafts are stored as markdown files with YAML frontmatter under vault/drafts/.
Lifecycle: active/ → sent/ or expired/.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from brain.drafts.models import Draft, DraftStatus

logger = logging.getLogger(__name__)


def _parse_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        return datetime.fromisoformat(str(val))
    except ValueError:
        return None


class DraftManager:
    """Manage draft messages stored under vault/drafts/.

    Directory layout::

        vault/drafts/
          active/   <id>.md
          sent/     <id>.md
          expired/  <id>.md
    """

    def __init__(
        self,
        vault_root: Path | str,
        active_dir: str = "vault/drafts/active",
        sent_dir: str = "vault/drafts/sent",
        expired_dir: str = "vault/drafts/expired",
        expiry_days: int = 1,
    ) -> None:
        self._vault_root = Path(vault_root)

        # Support both relative-to-vault and absolute paths
        def _resolve(d: str) -> Path:
            p = Path(d)
            if p.is_absolute():
                return p
            # Strip "vault/" prefix if vault_root already ends there
            if d.startswith("vault/"):
                return self._vault_root / d[len("vault/") :]
            return self._vault_root / d

        self._active = _resolve(active_dir)
        self._sent = _resolve(sent_dir)
        self._expired = _resolve(expired_dir)
        self._expiry_days = expiry_days

    def _ensure_dirs(self) -> None:
        for d in (self._active, self._sent, self._expired):
            d.mkdir(parents=True, exist_ok=True)

    def _draft_path(self, draft_id: str, status: DraftStatus) -> Path:
        dirs = {
            DraftStatus.ACTIVE: self._active,
            DraftStatus.SENT: self._sent,
            DraftStatus.EXPIRED: self._expired,
        }
        return dirs[status] / f"{draft_id}.md"

    def _write_draft(self, draft: Draft) -> Path:
        import yaml

        self._ensure_dirs()
        path = self._draft_path(draft.id, draft.status)
        metadata = {
            "id": draft.id,
            "to": draft.to,
            "subject": draft.subject,
            "status": draft.status.value,
            "created_at": draft.created_at.isoformat(),
            "expires_at": draft.expires_at.isoformat(),
            "context": draft.context,
            "voice_model": draft.voice_model,
        }
        fm_str = yaml.dump(metadata, default_flow_style=False, allow_unicode=True).strip()
        content = f"---\n{fm_str}\n---\n\n{draft.body}\n"
        path.write_text(content, encoding="utf-8")
        draft.path = path
        return path

    def _read_draft(self, path: Path) -> Draft | None:
        try:
            import frontmatter

            post = frontmatter.load(str(path))
            m = post.metadata
            status_str = m.get("status", "active")
            try:
                status = DraftStatus(status_str)
            except ValueError:
                status = DraftStatus.ACTIVE
            now = datetime.now(timezone.utc)
            return Draft(
                id=str(m.get("id", path.stem)),
                to=str(m.get("to", "")),
                subject=str(m.get("subject", "")),
                body=post.content.strip(),
                created_at=_parse_dt(m.get("created_at")) or now,
                expires_at=_parse_dt(m.get("expires_at")) or now,
                status=status,
                context=str(m.get("context", "")),
                voice_model=str(m.get("voice_model", "default")),
                path=path,
            )
        except Exception as exc:
            logger.warning("Failed to read draft %s: %s", path, exc)
            return None

    def _iter_drafts(self, directory: Path) -> Iterator[Draft]:
        if not directory.exists():
            return
        for p in sorted(directory.glob("*.md")):
            draft = self._read_draft(p)
            if draft:
                yield draft

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create(
        self,
        to: str,
        subject: str,
        body: str,
        context: str = "",
        voice_model: str = "default",
    ) -> Draft:
        """Create a new active draft."""
        now = datetime.now(timezone.utc)
        draft = Draft(
            id=str(uuid.uuid4())[:8],
            to=to,
            subject=subject,
            body=body,
            created_at=now,
            expires_at=now + timedelta(days=self._expiry_days),
            status=DraftStatus.ACTIVE,
            context=context,
            voice_model=voice_model,
        )
        self._write_draft(draft)
        logger.info("Created draft %s", draft.id)
        return draft

    def list(self, status: DraftStatus | None = None) -> list[Draft]:
        """List drafts, optionally filtered by status."""
        dirs = {
            DraftStatus.ACTIVE: self._active,
            DraftStatus.SENT: self._sent,
            DraftStatus.EXPIRED: self._expired,
        }
        if status is not None:
            return list(self._iter_drafts(dirs[status]))
        result = []
        for d in dirs.values():
            result.extend(self._iter_drafts(d))
        return result

    def get(self, draft_id: str) -> Draft | None:
        """Find a draft by ID across all status directories."""
        for status in DraftStatus:
            path = self._draft_path(draft_id, status)
            if path.exists():
                return self._read_draft(path)
        return None

    def mark_sent(self, draft_id: str) -> Draft | None:
        """Move a draft from active/ to sent/."""
        draft = self.get(draft_id)
        if not draft or draft.status != DraftStatus.ACTIVE:
            return draft
        old_path = draft.path
        draft.status = DraftStatus.SENT
        self._ensure_dirs()
        self._write_draft(draft)
        if old_path and old_path.exists():
            old_path.unlink()
        logger.info("Draft %s marked sent", draft_id)
        return draft

    def expire_stale(self) -> list[str]:
        """Move expired active drafts to expired/. Returns list of expired IDs."""
        now = datetime.now(timezone.utc)
        expired_ids = []
        for draft in self._iter_drafts(self._active):
            if draft.expires_at < now:
                old_path = draft.path
                draft.status = DraftStatus.EXPIRED
                self._ensure_dirs()
                self._write_draft(draft)
                if old_path and old_path.exists():
                    old_path.unlink()
                expired_ids.append(draft.id)
        if expired_ids:
            logger.info("Expired %d stale drafts", len(expired_ids))
        return expired_ids

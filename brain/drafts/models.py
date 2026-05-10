"""Draft data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path


class DraftStatus(str, Enum):
    ACTIVE = "active"
    SENT = "sent"
    EXPIRED = "expired"


@dataclass
class Draft:
    """A single draft message/email."""

    id: str
    to: str
    subject: str
    body: str
    created_at: datetime
    expires_at: datetime
    status: DraftStatus = DraftStatus.ACTIVE
    # Originating context topic
    context: str = ""
    # Voice model used (default | user)
    voice_model: str = "default"
    # Filesystem path
    path: Path | None = field(default=None, repr=False)

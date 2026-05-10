from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ScreenEvent(BaseModel):
    """Event capturing a point in time on the screen."""

    timestamp: datetime = Field(default_factory=_utcnow_naive)
    window_title: str
    app_name: str
    extracted_text: str
    image_path: Optional[str] = None
    is_ocr_fallback: bool = False


class AudioSegment(BaseModel):
    """A segment of transcribed audio."""

    timestamp: datetime = Field(default_factory=_utcnow_naive)
    speaker: str = "unknown"
    transcript: str


class ContextQuery(BaseModel):
    """Query model for retrieving context."""

    query: str
    limit: int = 10
    start_time: Optional[datetime] = None

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from brain.models.capture import AudioSegment
from brain.storage.context_db import ContextDB

logger = logging.getLogger(__name__)

SegmentSource = Callable[[], AudioSegment | None]


class AudioMonitor:
    def __init__(
        self,
        db: ContextDB,
        *,
        segment_source: SegmentSource | None = None,
        poll_interval_s: float = 10.0,
    ) -> None:
        self.db = db
        self.running = False
        self.segment_source = segment_source
        self.poll_interval_s = poll_interval_s
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.running:
            return
        if self.segment_source is None:
            logger.warning(
                "AudioMonitor started without a segment source; no audio will be captured."
            )
            return
        self.running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self, *, timeout_s: float | None = 5.0) -> None:
        self.running = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_s)

    def _run_loop(self) -> None:
        segment_source = self.segment_source
        if segment_source is None:
            return
        while self.running:
            try:
                segment = segment_source()
            except Exception:
                logger.exception("Audio segment source failed")
                segment = None
            if segment is not None and segment.transcript.strip():
                self.db.insert_audio_segment(segment)
            time.sleep(self.poll_interval_s)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db = ContextDB()
    a = AudioMonitor(db)
    a.start()
    if not a.running:
        raise SystemExit("No audio segment source configured.")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        a.stop()

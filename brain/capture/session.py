"""CaptureSession — orchestrates audio recording → transcription → rolling buffer.

The audio recorder and transcriber are injected via constructor arguments so
the session can be driven with mocks in tests without requiring real hardware
or the mlx-whisper / sounddevice packages.
"""

from __future__ import annotations

import signal
import uuid
from typing import Callable

from brain.capture.models import CaptureConfig, SessionSummary, TranscriptChunk, utcnow_naive


def _new_session_id() -> str:
    return f"cap-{uuid.uuid4().hex[:12]}"


# Type aliases for the injectable functions
RecorderFn = Callable[[CaptureConfig, int], tuple]
TranscriberFn = Callable[..., TranscriptChunk]


class CaptureSession:
    """Manages a live audio capture session.

    Blocks on ``.start()`` until the user presses Ctrl-C (or ``.stop()`` is
    called), then returns a ``SessionSummary`` with all transcribed chunks.

    Injectable recorder / transcriber for testing::

        session = CaptureSession(
            config,
            _recorder=mock_recorder,
            _transcriber=mock_transcriber,
        )
    """

    def __init__(
        self,
        config: CaptureConfig,
        title: str = "",
        session_id: str = "",
        *,
        _recorder: RecorderFn | None = None,
        _transcriber: TranscriberFn | None = None,
    ) -> None:
        self.config = config
        self.title = title
        self.session_id = session_id or _new_session_id()
        self._chunks: list[TranscriptChunk] = []
        self._running = False

        # Injected callables — real implementations imported lazily so that
        # environments without sounddevice / mlx-whisper still import cleanly.
        if _recorder is not None:
            self._record_fn: RecorderFn = _recorder
        else:
            from brain.capture.audio import record_chunk

            self._record_fn = record_chunk

        if _transcriber is not None:
            self._transcribe_fn: TranscriberFn = _transcriber
        else:
            from brain.capture.transcriber import transcribe_chunk

            self._transcribe_fn = transcribe_chunk

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> SessionSummary:
        """Block until Ctrl-C; return the accumulated SessionSummary."""
        self._running = True
        started_at = utcnow_naive()

        original_sigint = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, self._handle_stop)

        print(
            f"[capture] Listening on device {self.config.device_id} "
            f"({self.config.chunk_seconds}s chunks). Press Ctrl-C to stop."
        )

        try:
            from brain.capture.audio import signal_metrics

            idx = 0
            while self._running:
                print(
                    f"  [{idx}] Recording {self.config.chunk_seconds}s...",
                    end="\r",
                    flush=True,
                )
                pcm, _ = self._record_fn(self.config, idx)
                metrics = signal_metrics(pcm)

                print(f"  [{idx}] Transcribing...                     ", end="\r", flush=True)
                chunk = self._transcribe_fn(pcm, self.config, idx, self.config.chunk_seconds)
                self._chunks.append(chunk)

                preview = chunk.text[:60]
                suffix = "..." if len(chunk.text) > 60 else ""
                print(
                    f"  [{idx}] {len(chunk.text)} chars · "
                    f"rms={metrics['rms_dbfs']:.1f} dBFS · "
                    f"peak={metrics['peak_dbfs']:.1f} dBFS: "
                    f"{preview}{suffix}      "
                )
                if metrics["peak_dbfs"] <= -45.0:
                    print(
                        "      [warn] Very low input level. Check Zoom/Meet speaker output, "
                        "BlackHole routing, and `sb listen devices`."
                    )
                idx += 1
        finally:
            signal.signal(signal.SIGINT, original_sigint)

        return SessionSummary(
            session_id=self.session_id,
            meeting_title=self.title,
            started_at=started_at,
            ended_at=utcnow_naive(),
            chunks=self._chunks,
        )

    def stop(self) -> None:
        """Programmatically stop the capture loop (also triggered by Ctrl-C)."""
        self._running = False

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _handle_stop(self, *_) -> None:
        print("\n[capture] Stopping after current chunk...")
        self._running = False

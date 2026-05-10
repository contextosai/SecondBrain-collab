"""Cross-platform async audio playback with immediate stop support."""

from __future__ import annotations

import io
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import BinaryIO

from brain.state import EventLog


class PlaybackController:
    """Thread-safe controller for non-blocking playback and rapid interruption."""

    def __init__(self, *, event_log: EventLog | None = None, session_id: str | None = None):
        self._event_log = event_log
        self._session_id = session_id
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._playing = threading.Event()
        self._started_at: float | None = None
        self._temp_path: Path | None = None

    def play(self, path_or_stream: str | Path | bytes | BinaryIO) -> None:
        """Start playback without blocking the caller."""
        play_path, temp_path = self._materialize_input(path_or_stream)
        cmd = self._resolve_play_command(play_path)
        with self._lock:
            self._stop_locked(log_stop=False)
            self._temp_path = temp_path
            # Use os.setpgrp (new process group, same session) instead of
            # start_new_session=True (new session).  A new session creates a
            # new CoreAudio session on macOS which loses access to the active
            # audio output device.  A new process group in the same session
            # still allows os.killpg to target only the playback process for
            # barge-in while keeping the shared audio session.
            self._proc = subprocess.Popen(  # noqa: S603
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                preexec_fn=os.setpgrp,
            )
            self._playing.set()
            self._started_at = time.perf_counter()
            self._log_event("tts.play.start", outputs={"path": str(play_path)})
            threading.Thread(target=self._watcher, daemon=True).start()

    def stop(self) -> None:
        """Interrupt current playback immediately."""
        with self._lock:
            self._stop_locked(log_stop=True)

    def is_playing(self) -> bool:
        with self._lock:
            if self._proc is None:
                return False
            if self._proc.poll() is not None:
                self._playing.clear()
                return False
            return self._playing.is_set()

    def close(self) -> None:
        self.stop()

    def _watcher(self) -> None:
        proc: subprocess.Popen[str] | None
        with self._lock:
            proc = self._proc
        if proc is None:
            return
        try:
            proc.wait()
        finally:
            with self._lock:
                if proc is self._proc:
                    self._playing.clear()
                    self._log_stop()
                    self._cleanup_temp_file()
                    self._proc = None

    def _stop_locked(self, *, log_stop: bool) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
                proc.wait(timeout=0.12)
            except Exception:
                try:
                    if os.name != "nt":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except Exception:
                    pass
        self._playing.clear()
        if log_stop:
            self._log_stop()
        self._cleanup_temp_file()

    def _materialize_input(
        self, path_or_stream: str | Path | bytes | BinaryIO
    ) -> tuple[Path, Path | None]:
        if isinstance(path_or_stream, (str, Path)):
            return Path(path_or_stream), None
        if isinstance(path_or_stream, bytes):
            return self._write_temp_bytes(path_or_stream)
        if isinstance(path_or_stream, io.BufferedIOBase) or hasattr(path_or_stream, "read"):
            data = path_or_stream.read()
            if isinstance(data, str):
                data = data.encode("utf-8")
            return self._write_temp_bytes(data or b"")
        raise TypeError("Unsupported playback input type.")

    @staticmethod
    def _write_temp_bytes(payload: bytes) -> tuple[Path, Path]:
        fd, raw = tempfile.mkstemp(prefix="sb_voice_", suffix=".wav")
        os.close(fd)
        temp = Path(raw)
        temp.write_bytes(payload)
        return temp, temp

    @staticmethod
    def _resolve_play_command(path: Path) -> list[str]:
        if shutil.which("afplay"):
            return ["afplay", str(path)]
        if shutil.which("aplay"):
            return ["aplay", "-q", str(path)]
        if shutil.which("paplay"):
            return ["paplay", str(path)]
        if shutil.which("play"):
            return ["play", "-q", str(path)]
        raise RuntimeError("No supported audio playback command found (afplay/aplay/paplay/play).")

    def _cleanup_temp_file(self) -> None:
        if self._temp_path is None:
            return
        try:
            self._temp_path.unlink(missing_ok=True)
        except Exception:
            pass
        self._temp_path = None

    def _log_stop(self) -> None:
        elapsed_ms = 0
        if self._started_at is not None:
            elapsed_ms = int((time.perf_counter() - self._started_at) * 1000)
            self._started_at = None
        self._log_event("tts.play.stop", outputs={"duration_ms": elapsed_ms})

    def _log_event(self, event_type: str, *, outputs: dict | None = None) -> None:
        if self._event_log is None:
            return
        try:
            self._event_log.log_event(
                event_type=event_type,
                actor="voice",
                session_id=self._session_id,
                outputs=outputs or {},
            )
        except Exception:
            pass

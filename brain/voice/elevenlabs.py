"""ElevenLabs TTS/STT adapter for SecondBrain voice subsystem.

Session-scoped: create one instance per VoiceIO session and share it
between TTS and STT so the SDK client + HTTP connection pool persist
across the entire conversation.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Iterator

DEFAULT_TTS_MODEL = "eleven_multilingual_v2"
DEFAULT_STT_MODEL = "scribe_v2"
DEFAULT_OUTPUT_FORMAT = "mp3_22050_32"
DEFAULT_VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"  # "George"


class ElevenLabsAdapter:
    """Session-scoped ElevenLabs client.

    Created once in ``VoiceIO.__init__``, reused for every TTS/STT call
    in the conversation.
    """

    def __init__(
        self,
        *,
        voice_id: str | None = None,
        tts_model: str = DEFAULT_TTS_MODEL,
        output_format: str = DEFAULT_OUTPUT_FORMAT,
    ):
        self.voice_id = voice_id or DEFAULT_VOICE_ID
        self.tts_model = tts_model
        self.output_format = output_format
        self._client = None

    @property
    def client(self):
        """Lazy-init: import SDK + validate API key on first use."""
        if self._client is None:
            api_key = os.environ.get("ELEVENLABS_API_KEY")
            if not api_key:
                raise RuntimeError(
                    "ELEVENLABS_API_KEY is not set. "
                    "Get one at https://elevenlabs.io/app/settings/api-keys"
                )
            from elevenlabs import ElevenLabs  # type: ignore[import-untyped]

            self._client = ElevenLabs(api_key=api_key)
        return self._client

    # ── TTS ───────────────────────────────────────────────────────

    def synthesize_to_file(self, text: str) -> Path:
        """Blocking: convert *text* to a complete audio file on disk."""
        audio_iter = self.client.text_to_speech.convert(
            text=text,
            voice_id=self.voice_id,
            model_id=self.tts_model,
            output_format=self.output_format,
        )
        suffix = ".mp3" if "mp3" in self.output_format else ".wav"
        fd, raw = tempfile.mkstemp(prefix="sb_11labs_", suffix=suffix)
        out = Path(raw)
        with open(fd, "wb") as f:
            for chunk in audio_iter:
                f.write(chunk)
        return out

    def synthesize_streaming(self, text: str) -> Iterator[bytes]:
        """Yield audio byte chunks as they arrive from the API."""
        return self.client.text_to_speech.convert_as_stream(
            text=text,
            voice_id=self.voice_id,
            model_id=self.tts_model,
            output_format=self.output_format,
        )

    # ── STT ───────────────────────────────────────────────────────

    def transcribe(self, audio_path: Path, *, lang: str = "en") -> str:
        """Transcribe an audio file via ElevenLabs Scribe."""
        with audio_path.open("rb") as f:
            result = self.client.speech_to_text.convert(
                file=f,
                model_id=DEFAULT_STT_MODEL,
                language_code=lang or None,
            )
        return (result.text or "").strip()

    # ── Voice Discovery ──────────────────────────────────────────

    def list_voices(self) -> list[dict]:
        """Return available voices as ``[{voice_id, name, labels}]``."""
        resp = self.client.voices.get_all()
        return [
            {
                "voice_id": v.voice_id,
                "name": v.name,
                "labels": dict(v.labels) if v.labels else {},
            }
            for v in resp.voices
        ]

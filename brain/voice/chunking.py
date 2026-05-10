"""Incremental text chunking for streaming TTS."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator


@dataclass
class TextStreamChunker:
    """Chunk text deltas into speakable sentence/phrase chunks."""

    min_chars: int = 25
    max_chars: int = 180
    _buffer: str = ""

    def feed(self, delta: str) -> list[str]:
        """Feed one text delta and return ready-to-speak chunks."""
        if not delta:
            return []
        self._buffer += delta
        chunks: list[str] = []
        while True:
            idx = self._boundary_index(self._buffer)
            boundary_hit = idx is not None
            if idx is None and len(self._buffer) < self.max_chars:
                break
            if idx is None:
                idx = self._soft_wrap_index(self._buffer, self.max_chars)
            candidate = self._buffer[:idx]
            self._buffer = self._buffer[idx:]
            cleaned = candidate.strip()
            if not cleaned:
                continue
            if boundary_hit:
                chunks.append(cleaned)
                continue
            if len(cleaned) >= self.min_chars:
                chunks.append(cleaned)
        return chunks

    def flush(self) -> str | None:
        """Return remaining buffered text, if any."""
        tail = self._buffer.strip()
        self._buffer = ""
        return tail or None

    @staticmethod
    def _boundary_index(text: str) -> int | None:
        for i, ch in enumerate(text):
            if ch == "\n":
                return i + 1
            if ch in ".?!":
                if i + 1 >= len(text) or text[i + 1].isspace():
                    return i + 1
        return None

    @staticmethod
    def _soft_wrap_index(text: str, limit: int) -> int:
        if len(text) <= limit:
            return len(text)
        cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            return limit
        return cut + 1


def chunk_text_stream(
    deltas_iter: Iterable[str],
    *,
    min_chars: int = 25,
    max_chars: int = 180,
) -> Iterator[str]:
    """Yield speakable chunks while deltas stream in, then flush remainder."""
    chunker = TextStreamChunker(min_chars=min_chars, max_chars=max_chars)
    for delta in deltas_iter:
        for chunk in chunker.feed(delta):
            yield chunk
    remainder = chunker.flush()
    if remainder:
        yield remainder

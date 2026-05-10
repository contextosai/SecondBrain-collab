from __future__ import annotations

from brain.voice.chunking import TextStreamChunker, chunk_text_stream


def test_chunker_emits_on_sentence_boundary() -> None:
    chunker = TextStreamChunker(min_chars=25, max_chars=180)
    out = []
    out.extend(chunker.feed("Hello there. How"))
    out.extend(chunker.feed(" are you doing today?"))
    tail = chunker.flush()
    if tail:
        out.append(tail)
    assert out == ["Hello there.", "How are you doing today?"]


def test_chunk_text_stream_flushes_remainder() -> None:
    chunks = list(chunk_text_stream(["This is still", " building"], min_chars=25, max_chars=180))
    assert chunks == ["This is still building"]


def test_chunker_soft_wraps_when_buffer_is_large() -> None:
    text = "word " * 80
    chunks = list(chunk_text_stream([text], min_chars=25, max_chars=120))
    assert len(chunks) >= 2
    assert all(len(chunk) <= 120 for chunk in chunks[:-1])

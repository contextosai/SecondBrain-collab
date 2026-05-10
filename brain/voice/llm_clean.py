"""LLM-powered voice processing for natural speech in/out.

Uses an LLM (Gemini by default) to:
- **Voice Out**: Rewrite assistant responses into natural spoken language
- **Voice In**: Clean up and refine STT transcripts before sending
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from brain.prompts import PromptStore as _PromptStore

if TYPE_CHECKING:
    from brain.providers.base import LLMProvider

logger = logging.getLogger(__name__)

_STORE = _PromptStore(allow_overrides=False)
_VOICE_OUT_SYSTEM: str = _STORE.resolve("voice.output.rewrite").text or ""
_VOICE_IN_SYSTEM: str = _STORE.resolve("voice.input.cleanup").text or ""


def _get_provider(
    provider: LLMProvider | None = None,
    provider_name: str | None = None,
    model: str | None = None,
) -> LLMProvider:
    """Resolve an LLM provider for voice processing."""
    if provider is not None:
        return provider
    from brain.providers import make_provider

    name = provider_name or "gemini"
    return make_provider(name, model)


def rewrite_for_speech(
    text: str,
    *,
    provider: LLMProvider | None = None,
    provider_name: str | None = None,
    model: str | None = None,
) -> str:
    """Rewrite assistant text into natural spoken language using an LLM.

    Falls back to the original text (with basic regex cleanup) on any error.
    """
    if not text or not text.strip():
        return text

    # Skip LLM for very short responses (under 60 chars) — already speech-ready.
    stripped = text.strip()
    if len(stripped) < 60 and "\n" not in stripped and "```" not in stripped:
        from brain.voice.text_clean import clean_for_tts

        return clean_for_tts(stripped)

    try:
        llm = _get_provider(provider, provider_name, model)
        result = llm.generate(
            messages=[
                {"role": "system", "content": _VOICE_OUT_SYSTEM},
                {"role": "user", "content": text},
            ],
            tools=[],
            timeout_s=15,
        )
        rewritten = (result.text or "").strip()
        if rewritten:
            return rewritten
    except Exception as exc:
        logger.warning("LLM voice-out rewrite failed (%s), falling back to regex", exc)

    # Fallback to regex-based cleaning.
    from brain.voice.text_clean import clean_for_tts

    return clean_for_tts(text)


def refine_transcript(
    transcript: str,
    *,
    provider: LLMProvider | None = None,
    provider_name: str | None = None,
    model: str | None = None,
) -> str:
    """Clean up an STT transcript using an LLM.

    Falls back to the original transcript on any error.
    """
    if not transcript or not transcript.strip():
        return transcript

    # Skip LLM for very short transcripts (under 20 chars) — not worth the latency.
    stripped = transcript.strip()
    if len(stripped) < 20:
        return stripped

    try:
        llm = _get_provider(provider, provider_name, model)
        result = llm.generate(
            messages=[
                {"role": "system", "content": _VOICE_IN_SYSTEM},
                {"role": "user", "content": transcript},
            ],
            tools=[],
            timeout_s=10,
        )
        refined = (result.text or "").strip()
        if refined:
            return refined
    except Exception as exc:
        logger.warning("LLM voice-in refinement failed (%s), using raw transcript", exc)

    return transcript.strip()

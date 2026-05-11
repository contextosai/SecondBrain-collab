"""Tests for brain.voice.llm_clean – LLM-powered voice processing."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from brain.voice.llm_clean import refine_transcript, rewrite_for_speech

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mock_provider(response_text: str) -> MagicMock:
    prov = MagicMock()
    prov.generate.return_value = MagicMock(text=response_text)
    return prov


# ---------------------------------------------------------------------------
# rewrite_for_speech
# ---------------------------------------------------------------------------


class TestRewriteForSpeech:
    def test_empty_text_passthrough(self):
        assert rewrite_for_speech("") == ""
        assert rewrite_for_speech("   ") == "   "

    def test_short_text_uses_regex_fallback(self):
        """Text under 60 chars skips LLM, uses regex clean_for_tts."""
        result = rewrite_for_speech("Hello world.")
        assert result == "Hello world."

    def test_short_with_code_fence_uses_llm(self):
        """Short text with code fences should still go through LLM."""
        prov = _mock_provider("Here is a greeting function.")
        result = rewrite_for_speech("```python\nprint('hi')\n```", provider=prov)
        assert result == "Here is a greeting function."
        prov.generate.assert_called_once()

    def test_uses_provider_argument(self):
        prov = _mock_provider("The answer is forty-two.")
        text = "The answer is **42**. See [docs](https://example.com) for more details and check `/path/to/repo/vault/notes.md`."  # noqa: E501
        result = rewrite_for_speech(text, provider=prov)
        assert result == "The answer is forty-two."
        prov.generate.assert_called_once()
        # Check system prompt is passed
        messages = prov.generate.call_args.kwargs.get("messages") or prov.generate.call_args[0][0]
        assert messages[0]["role"] == "system"
        assert "spoken aloud" in messages[0]["content"]

    def test_uses_provider_name(self):
        prov = _mock_provider("Spoken version.")
        with patch("brain.providers.make_provider", return_value=prov) as mp:
            result = rewrite_for_speech(
                "A long text with **markdown** and [links](http://x.com) that needs rewriting for speech output.",  # noqa: E501
                provider_name="gemini",
                model="gemini-flash-latest",
            )
        mp.assert_called_once_with("gemini", "gemini-flash-latest")
        assert result == "Spoken version."

    def test_llm_failure_falls_back_to_regex(self):
        prov = MagicMock()
        prov.generate.side_effect = RuntimeError("API down")
        text = "A long text with **bold** and [link](http://x.com) formatting that needs processing for voice."  # noqa: E501
        result = rewrite_for_speech(text, provider=prov)
        # Should get regex-cleaned version (no markdown).
        assert "**" not in result
        assert "http://x.com" not in result

    def test_llm_empty_response_falls_back(self):
        prov = _mock_provider("")
        text = (
            "A moderately long piece of text that has some content to clean up for speech output."
        )
        result = rewrite_for_speech(text, provider=prov)
        # Falls back to regex
        assert result  # not empty — regex fallback produced something

    def test_default_provider_is_gemini(self):
        prov = _mock_provider("ok")
        with patch("brain.providers.make_provider", return_value=prov) as mp:
            rewrite_for_speech(
                "A long enough text to trigger the LLM path for processing voice output speech synthesis.",  # noqa: E501
            )
        mp.assert_called_once_with("gemini", None)


# ---------------------------------------------------------------------------
# refine_transcript
# ---------------------------------------------------------------------------


class TestRefineTranscript:
    def test_empty_passthrough(self):
        assert refine_transcript("") == ""
        assert refine_transcript("  ") == "  "

    def test_short_transcript_skips_llm(self):
        """Under 20 chars, just strip and return."""
        assert refine_transcript("hello world") == "hello world"

    def test_uses_provider(self):
        prov = _mock_provider("What is the weather like today?")
        result = refine_transcript(
            "whats the wether like today",
            provider=prov,
        )
        assert result == "What is the weather like today?"
        messages = prov.generate.call_args.kwargs.get("messages") or prov.generate.call_args[0][0]
        assert messages[0]["role"] == "system"
        assert "speech-to-text" in messages[0]["content"]

    def test_llm_failure_returns_original(self):
        prov = MagicMock()
        prov.generate.side_effect = RuntimeError("timeout")
        result = refine_transcript("some longer transcript text here", provider=prov)
        assert result == "some longer transcript text here"

    def test_llm_empty_returns_original(self):
        prov = _mock_provider("")
        result = refine_transcript("some longer transcript text here", provider=prov)
        assert result == "some longer transcript text here"

    def test_provider_name_resolution(self):
        prov = _mock_provider("cleaned up version of text")
        with patch("brain.providers.make_provider", return_value=prov) as mp:
            refine_transcript(
                "a messy transcript needing cleanup",
                provider_name="anthropic",
                model="claude-haiku-4-5-20251001",
            )
        mp.assert_called_once_with("anthropic", "claude-haiku-4-5-20251001")


# ---------------------------------------------------------------------------
# Integration with VoiceIO
# ---------------------------------------------------------------------------


class TestVoiceIOIntegration:
    """Verify VoiceIO wires LLM clean into the right paths."""

    def test_voice_io_accepts_llm_params(self):
        """VoiceIO constructor accepts llm_provider_name and llm_model."""
        from unittest.mock import patch as _p

        with (
            _p("brain.voice.io.TextToSpeechQueue"),
            _p("brain.voice.io.SpeechToText"),
            _p("brain.voice.io.PlaybackController"),
        ):
            from brain.voice.io import VoiceIO
            from brain.voice.runtime import VoiceRuntimeConfig

            runtime = VoiceRuntimeConfig(
                enabled=True,
                mode="push-to-talk",
                wake_word=None,
                barge_in_enabled=False,
                vad_mode="energy",
                vad_silence_stop_ms=900,
                streaming_speak_enabled=True,
                stt_provider="elevenlabs",
                stt_model="scribe_v2",
                stt_lang="en",
                tts_provider="elevenlabs",
                tts_voice_id="test",
                tts_rate=175,
                save_to_config=False,
            )
            io = VoiceIO(
                console=MagicMock(),
                event_log=MagicMock(),
                runtime=runtime,
                llm_provider_name="gemini",
                llm_model="gemini-flash-latest",
            )
            assert io._llm_provider_name == "gemini"
            assert io._llm_model == "gemini-flash-latest"

    def test_llm_rewrite_for_speech_method(self):
        """VoiceIO._llm_rewrite_for_speech calls the LLM module."""
        from unittest.mock import patch as _p

        with (
            _p("brain.voice.io.TextToSpeechQueue"),
            _p("brain.voice.io.SpeechToText"),
            _p("brain.voice.io.PlaybackController"),
        ):
            from brain.voice.io import VoiceIO
            from brain.voice.runtime import VoiceRuntimeConfig

            runtime = VoiceRuntimeConfig(
                enabled=True,
                mode="push-to-talk",
                wake_word=None,
                barge_in_enabled=False,
                vad_mode="energy",
                vad_silence_stop_ms=900,
                streaming_speak_enabled=False,
                stt_provider="elevenlabs",
                stt_model="scribe_v2",
                stt_lang="en",
                tts_provider="elevenlabs",
                tts_voice_id="test",
                tts_rate=175,
                save_to_config=False,
            )
            io = VoiceIO(
                console=MagicMock(),
                event_log=MagicMock(),
                runtime=runtime,
                llm_provider_name="gemini",
                llm_model="gemini-flash-latest",
            )

            with _p(
                "brain.voice.llm_clean.rewrite_for_speech", return_value="spoken text"
            ) as mock_rw:
                result = io._llm_rewrite_for_speech("some **markdown** text")
                mock_rw.assert_called_once_with(
                    "some **markdown** text",
                    provider_name="gemini",
                    model="gemini-flash-latest",
                )
                assert result == "spoken text"

"""Speech-to-text adapters used by VoiceIO."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# ---------------------------------------------------------------------------
# Indian language catalog
# ---------------------------------------------------------------------------

# Mapping from human-readable language names to BCP-47 codes recognised by
# Whisper.  The list covers all 22 scheduled Indian languages plus a few
# commonly spoken ones.
INDIAN_LANGUAGE_CODES: dict[str, str] = {
    # Scheduled languages (Constitution of India, 8th Schedule)
    "hindi": "hi",
    "bengali": "bn",
    "tamil": "ta",
    "telugu": "te",
    "kannada": "kn",
    "malayalam": "ml",
    "marathi": "mr",
    "gujarati": "gu",
    "punjabi": "pa",
    "urdu": "ur",
    "odia": "or",
    "oriya": "or",
    "assamese": "as",
    "sanskrit": "sa",
    "maithili": "mai",
    "sindhi": "sd",
    "nepali": "ne",
    "kashmiri": "ks",
    "konkani": "kok",
    "dogri": "doi",
    "manipuri": "mni",
    "bodo": "brx",
    # Common aliases
    "beng": "bn",
    "tam": "ta",
    "tel": "te",
    "kan": "kn",
    "mal": "ml",
    "mar": "mr",
    "guj": "gu",
    "pun": "pa",
    "urd": "ur",
}

# Frozenset of BCP-47 codes for quick membership tests.
_INDIAN_LANG_SET: frozenset[str] = frozenset(INDIAN_LANGUAGE_CODES.values())

# Recommended Whisper model per quality tier for Indian (multilingual) use.
#
# Model benchmarks on Indian languages (WER, lower is better):
#   large-v3        — best accuracy, ~1.5 B params, ~3–4 GB VRAM / RAM
#   large-v3-turbo  — distilled large-v3, ~800 M params, similar accuracy, ~2× faster
#   medium          — good accuracy for major Indian langs, ~769 M params
#   small           — acceptable for Hindi/Bengali, faster on CPU
#
# References:
#   https://github.com/openai/whisper  (model card & language table)
#   https://huggingface.co/openai/whisper-large-v3
INDIAN_LANG_MODEL_TIERS: dict[str, str] = {
    "best": "large-v3",
    "balanced": "large-v3-turbo",  # recommended default for Indian languages
    "fast": "medium",
    "minimal": "small",
}


def normalize_lang(lang: str) -> str:
    """Map a friendly language name or BCP-47 code to a canonical BCP-47 code.

    Examples::

        normalize_lang("hindi")   -> "hi"
        normalize_lang("hi")      -> "hi"
        normalize_lang("Bengali") -> "bn"
        normalize_lang("en")      -> "en"
    """
    s = lang.strip().lower()
    return INDIAN_LANGUAGE_CODES.get(s, s)


def recommended_whisper_model(lang: str, *, tier: str = "balanced") -> str:
    """Return the recommended Whisper model name for *lang*.

    For Indian languages the multilingual ``large-v3-turbo`` (balanced tier)
    or ``large-v3`` (best tier) is strongly recommended.  English defaults to
    the English-only variants for lower latency.

    Args:
        lang: BCP-47 code or friendly name (e.g. ``"hi"``, ``"hindi"``).
        tier: ``"best"``, ``"balanced"`` (default), ``"fast"``, or ``"minimal"``.

    Returns:
        A Whisper model name suitable for ``--model`` / ``-m`` flags.
    """
    code = normalize_lang(lang)
    if code in _INDIAN_LANG_SET:
        return INDIAN_LANG_MODEL_TIERS.get(tier, "large-v3-turbo")
    if code in ("en", ""):
        en_tiers = {
            "best": "medium.en",
            "balanced": "base.en",
            "fast": "small.en",
            "minimal": "tiny.en",
        }
        return en_tiers.get(tier, "base.en")
    # Other multilingual — use the same large-v3 family
    return INDIAN_LANG_MODEL_TIERS.get(tier, "large-v3-turbo")


# ---------------------------------------------------------------------------
# whisper.cpp model resolution
# ---------------------------------------------------------------------------

# Directories searched (in order) when resolving a short model name for whisper.cpp.
_WHISPER_MODEL_DIRS = [
    Path.home() / ".local" / "share" / "whisper",
    Path("/opt/homebrew/share/whisper-cpp"),
    Path("/usr/local/share/whisper"),
]

# English-only aliases preferred on Apple Silicon for speed.
# These are ONLY applied when the target language is English (or unset).
_EN_ALIASES: dict[str, str] = {
    "tiny": "tiny.en",
    "base": "base.en",
    "small": "small.en",
    "medium": "medium.en",
}


def _resolve_whisper_cpp_model(model: str, lang: str = "") -> Path:
    """Resolve a model name/path to an absolute .bin file for whisper.cpp.

    Resolution order:
    1. Already an existing absolute path — use it directly.
    2. Search model dirs for ``ggml-{en_alias}.bin`` (English only), then
       ``ggml-{model}.bin``.

    Args:
        model: Short model name (e.g. ``"base"``, ``"large-v3"``) or absolute path.
        lang:  BCP-47 language code or friendly name.  When this is a non-English
               language the ``.en`` alias expansion is skipped so that the
               multilingual model is used instead.
    """
    p = Path(model)
    if p.is_absolute() and p.exists():
        return p

    lang_code = normalize_lang(lang)
    use_en_alias = lang_code in ("en", "")

    candidates: list[str] = []
    if use_en_alias:
        en_alias = _EN_ALIASES.get(model)
        if en_alias:
            candidates.append(f"ggml-{en_alias}.bin")
    candidates.append(f"ggml-{model}.bin")

    for model_dir in _WHISPER_MODEL_DIRS:
        for name in candidates:
            candidate = model_dir / name
            if candidate.exists():
                return candidate

    searched = ", ".join(str(d) for d in _WHISPER_MODEL_DIRS)
    hint = recommended_whisper_model(lang) if lang_code in _INDIAN_LANG_SET else model
    raise RuntimeError(
        f"whisper.cpp model '{model}' not found.\n"
        f"Searched: {searched}\n"
        + (
            f"Tip for Indian languages: recommended model is '{hint}'.\n"
            if lang_code in _INDIAN_LANG_SET
            else ""
        )
        + f"Download with:\n"
        f"  curl -L -o ~/.local/share/whisper/ggml-{model}.bin \\\n"
        f"    https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{model}.bin"
    )


class SpeechToText:
    """Best-effort STT facade with local-first preference."""

    def __init__(self, *, provider: str, model: str, lang: str):
        self.provider = provider
        self.model = model
        self.lang = lang

    def transcribe(self, wav_path: Path) -> str:
        provider = (self.provider or "").strip().lower()
        if provider in {"", "none", "disabled"}:
            return ""
        if provider in {"whisper-cli", "whisper"}:
            return self._transcribe_local_whisper(wav_path)
        if provider == "openai":
            return self._transcribe_openai(wav_path)
        if provider == "elevenlabs":
            return self._transcribe_elevenlabs(wav_path)
        raise RuntimeError(f"Unsupported STT provider: {self.provider}")

    # ------------------------------------------------------------------
    # Local whisper dispatch
    # ------------------------------------------------------------------

    def _transcribe_local_whisper(self, wav_path: Path) -> str:
        """Use whisper.cpp (whisper-cli) if available, else openai-whisper CLI."""
        whisper_cpp = shutil.which("whisper-cli")
        whisper_py = shutil.which("whisper")
        if whisper_cpp:
            return self._run_whisper_cpp(whisper_cpp, wav_path)
        if whisper_py:
            return self._run_whisper_py(whisper_py, wav_path)
        raise RuntimeError(
            "No whisper binary found in PATH.\n"
            "Install whisper.cpp:  brew install whisper-cpp\n"
            "Or openai-whisper:    pip install openai-whisper"
        )

    def _run_whisper_cpp(self, binary: str, wav_path: Path) -> str:
        """Transcribe using whisper.cpp CLI (whisper-cli).

        Flags: -m model_file -f wav_file -l lang -otxt -of output_stem
        """
        model_path = _resolve_whisper_cpp_model(self.model, self.lang)
        with tempfile.TemporaryDirectory(prefix="sb_whisper_") as td:
            out_stem = Path(td) / "out"
            cmd = [
                binary,
                "-m",
                str(model_path),
                "-f",
                str(wav_path),
                "-l",
                normalize_lang(self.lang) or "en",
                "-otxt",
                "-of",
                str(out_stem),
                "--no-prints",
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
            text_file = Path(str(out_stem) + ".txt")
            if not text_file.exists():
                return ""
            return text_file.read_text(encoding="utf-8").strip()

    def _run_whisper_py(self, binary: str, wav_path: Path) -> str:
        """Transcribe using openai-whisper Python CLI (whisper).

        Flags: wav_file --model name --language lang --output_format txt --output_dir dir
        """
        with tempfile.TemporaryDirectory(prefix="sb_whisper_") as td:
            out_dir = Path(td)
            cmd = [
                binary,
                str(wav_path),
                "--model",
                self.model,
                "--language",
                normalize_lang(self.lang),
                "--output_format",
                "txt",
                "--output_dir",
                str(out_dir),
                "--fp16",
                "False",
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
            text_file = out_dir / f"{wav_path.stem}.txt"
            if not text_file.exists():
                return ""
            return text_file.read_text(encoding="utf-8").strip()

    # ------------------------------------------------------------------
    # Cloud fallback
    # ------------------------------------------------------------------

    def _transcribe_openai(self, wav_path: Path) -> str:
        if not os.environ.get("OPENAI_API_KEY"):
            raise RuntimeError("OPENAI_API_KEY is not set.")
        try:
            from openai import OpenAI
        except Exception as exc:  # pragma: no cover - optional path
            raise RuntimeError("openai SDK is not installed.") from exc
        client = OpenAI()
        with wav_path.open("rb") as fh:
            result = client.audio.transcriptions.create(
                model=self.model,
                file=fh,
                language=self.lang or None,
            )
        text = getattr(result, "text", "") or ""
        return str(text).strip()

    # ------------------------------------------------------------------
    # ElevenLabs Scribe
    # ------------------------------------------------------------------

    def _transcribe_elevenlabs(self, wav_path: Path) -> str:
        from brain.voice.elevenlabs import ElevenLabsAdapter

        adapter = ElevenLabsAdapter()
        return adapter.transcribe(wav_path, lang=self.lang)

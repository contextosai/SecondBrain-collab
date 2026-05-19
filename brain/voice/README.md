# Voice v2 Implementation

This package contains the Voice v2 runtime used by `sb chat`.

## Goals

- Hands-free capture with VAD
- Barge-in (speech interrupts playback quickly)
- Streaming TTS while model tokens stream
- Optional wake-word mode
- Config + CLI precedence with persistence

## Module Map

- `runtime.py`
  - Resolves effective voice settings from defaults/config/CLI.
  - Persists resolved voice settings when save is enabled.
- `io.py`
  - `VoiceIO` integrates voice input/output into chat REPL I/O.
  - Handles mode routing: `push-to-talk`, `vad`, `hot-mic`, `wake-word`.
  - Emits observability events and triggers barge-in.
- `vad.py`
  - `SpeechStateDetector` with optional `webrtcvad`.
  - Energy/RMS fallback always available.
  - Uses start trigger + hangover frames for stable end detection.
- `audio.py`
  - `stream_mic_frames(...)` yields PCM16 mic frames.
  - `record_until_silence(...)` captures speech until trailing silence.
- `chunking.py`
  - `TextStreamChunker` emits speakable chunks by sentence/newline/size.
  - Flushes residual text at end of turn.
- `tts.py`
  - `TextToSpeechQueue` serializes chunk synthesis/playback asynchronously.
  - Supports interruption via generation invalidation + queue drain.
- `playback.py`
  - `PlaybackController` starts non-blocking playback and supports immediate stop.
  - Uses OS tools (`afplay`, `aplay`, `paplay`, `play`) and process-group kill.
- `stt.py`
  - STT adapters (`whisper-cli` local-first, optional OpenAI transcription).

## Chat Integration

- Chat REPL uses `brain/chat/io.py` abstraction.
- `brain/cli/chat.py` enables `VoiceIO` when voice runtime resolves to enabled.
- Streaming callbacks feed assistant deltas into `VoiceIO.render_assistant_delta(...)`.
- Final response calls `VoiceIO.render_assistant_final(...)` with stream-awareness to avoid double speaking.

## Cancellation + Barge-in Semantics

- Barge-in path:
  - VAD speech start -> `VoiceIO._trigger_barge_in()`
  - stops TTS queue + playback controller under lock/event
- Playback stop:
  - terminates active playback process group
  - escalates to kill if needed
- TTS queue stop:
  - increments generation token
  - drains pending chunks
  - interrupts any active playback

## Observability Events

Emitted via `EventLog.log_event(...)`:

- `voice.vad.speech_start`
- `voice.vad.speech_end`
- `voice.barge_in.triggered`
- `tts.chunk.emit`
- `tts.play.start`
- `tts.play.stop`

Text content is not logged in these events.

## Indian Language Support

Whisper supports 99 languages, including all major Indian languages.

### Recommended models by quality tier

| Tier       | Model            | Size   | Notes                                      |
|------------|------------------|--------|--------------------------------------------|
| `best`     | `large-v3`       | ~3 GB  | Highest accuracy for all Indian languages  |
| `balanced` | `large-v3-turbo` | ~1.6 GB | Distilled large-v3; ≈2× faster, similar WER |
| `fast`     | `medium`         | ~1.5 GB | Good for Hindi/Bengali/Tamil/Telugu        |
| `minimal`  | `small`          | ~460 MB | Acceptable for Hindi/Bengali on slow CPUs  |

### Supported Indian language codes (BCP-47)

| Language   | Code | Language   | Code |
|------------|------|------------|------|
| Hindi      | `hi` | Gujarati   | `gu` |
| Bengali    | `bn` | Punjabi    | `pa` |
| Tamil      | `ta` | Urdu       | `ur` |
| Telugu     | `te` | Odia       | `or` |
| Kannada    | `kn` | Assamese   | `as` |
| Malayalam  | `ml` | Maithili   | `mai`|
| Marathi    | `mr` | Sanskrit   | `sa` |

### Quick start for Indian languages

```bash
# Download large-v3-turbo model (recommended balanced choice)
mkdir -p ~/.local/share/whisper
curl -L -o ~/.local/share/whisper/ggml-large-v3-turbo.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin

# Voice test in Hindi
sb voice-test --lang-preset hindi

# Voice test in Tamil with explicit model
sb voice-test --lang ta --model large-v3-turbo

# sb chat with Hindi STT
sb chat --stt-lang hi --stt-model large-v3-turbo
```

The `normalize_lang()` helper in `stt.py` accepts both friendly names and codes:

```python
from brain.voice.stt import normalize_lang, recommended_whisper_model

normalize_lang("hindi")   # -> "hi"
normalize_lang("hi")      # -> "hi"

recommended_whisper_model("hi", tier="best")      # -> "large-v3"
recommended_whisper_model("hi", tier="balanced")  # -> "large-v3-turbo"
recommended_whisper_model("ta", tier="fast")      # -> "medium"
```

### `.en` model bypass

English-only Whisper models (`tiny.en`, `base.en`, `small.en`, `medium.en`)
are **automatically skipped** when a non-English language is detected.
Pass `--model base` (multilingual) instead of `--model base.en` for Indian languages.

## CLI Flags

Available in `sb chat`:

- `--voice-mode push-to-talk|vad|hot-mic|wake-word`
- `--vad webrtcvad|energy`
- `--vad-silence-stop-ms <ms>`
- `--stream-speak / --no-stream-speak`
- `--barge-in / --no-barge-in`
- `--wake-word "<phrase>"`
- `--voice-config-save / --voice-config-no-save`
- Optional overrides: `--stt-provider`, `--stt-model`, `--stt-lang`, `--tts-provider`, `--tts-voice-id`, `--tts-rate`

Available in `sb voice-test`:

- `--lang-preset hindi|bengali|tamil|telugu|kannada|malayalam|marathi|gujarati|punjabi|urdu`
- `--lang <code>` — any BCP-47 code or friendly name

## ElevenLabs Integration

ElevenLabs provides studio-quality neural TTS and Scribe STT as a cloud
tier upgrade over the local-first defaults.

### Setup

```bash
pip install -e ".[voice_plus]"
```

Add to `.env`:

```bash
ELEVENLABS_API_KEY="sk_..."
```

When the API key is present and no provider is explicitly configured,
SecondBrain **auto-upgrades** both TTS and STT to ElevenLabs. No flags needed.

### Usage

```bash
# Auto-detected from .env — just run:
sb chat

# Or with explicit flags:
sb chat --voice-mode vad --tts-provider elevenlabs --stt-provider elevenlabs --stream-speak

# Custom voice
sb chat --tts-voice-id "21m00Tcm4TlvDq8ikWAM"

# Hindi input
sb chat --stt-lang hi
```

### Environment Variables (`SB_VOICE_*`)

All voice settings can be configured via environment variables in `.env`.
Precedence: **CLI flag > env var > config.yaml > built-in default**.

| Env Var | Default | Description |
|---|---|---|
| **Master** | | |
| `SB_VOICE_ENABLED` | `false` | Enable voice mode |
| `SB_VOICE_MODE` | `push-to-talk` | `push-to-talk` / `vad` / `hot-mic` / `wake-word` |
| `SB_VOICE_WAKE_WORD` | — | Required when MODE=wake-word |
| **STT (input)** | | |
| `SB_VOICE_STT_PROVIDER` | `whisper-cli` | `elevenlabs` / `whisper-cli` / `openai` |
| `SB_VOICE_STT_MODEL` | `base` | `scribe_v2` (elevenlabs) or whisper model name |
| `SB_VOICE_STT_LANG` | `en` | BCP-47 code: `hi`, `en`, `ta`, `bn`, etc. |
| **TTS (output)** | | |
| `SB_VOICE_TTS_PROVIDER` | `system` | `elevenlabs` / `system` / `pyttsx3` |
| `SB_VOICE_TTS_VOICE_ID` | — | ElevenLabs voice ID (see `sb voice-test --list-voices`) |
| `SB_VOICE_TTS_RATE` | `175` | Words per minute (`system`/`pyttsx3` only) |
| **ElevenLabs** | | |
| `SB_VOICE_ELEVENLABS_MODEL` | `eleven_multilingual_v2` | TTS model (see table below) |
| `SB_VOICE_ELEVENLABS_OUTPUT_FORMAT` | `mp3_22050_32` | Audio format (see table below) |
| **VAD** | | |
| `SB_VOICE_VAD_MODE` | `energy` | `energy` / `webrtcvad` |
| `SB_VOICE_VAD_SILENCE_STOP_MS` | `900` | Trailing silence before end-of-speech (ms) |
| **Streaming** | | |
| `SB_VOICE_STREAM_SPEAK` | `false` | Stream TTS while LLM tokens arrive |
| `SB_VOICE_BARGE_IN` | `true` | Interrupt playback when user speaks |

### ElevenLabs TTS Models

| Model | Languages | Latency | Quality | Use case |
|---|---|---|---|---|
| `eleven_multilingual_v2` | 29 languages | Medium | Best | Default — Hindi, English, etc. |
| `eleven_turbo_v2_5` | 32 languages | Low | Good | Faster conversational response |
| `eleven_monolingual_v1` | English only | Low | Good | English-only, lower latency |

### Output Formats

| Format | Quality | Latency | Use case |
|---|---|---|---|
| `mp3_22050_32` | Good (default) | Fastest first byte | Conversational |
| `mp3_44100_128` | High | Slower first byte | Narration / recording |
| `pcm_22050` | Raw PCM | Lowest | Custom processing |

### Auto-Detection

When `ELEVENLABS_API_KEY` is set in the environment:

1. TTS auto-upgrades from `system` to `elevenlabs`
2. STT auto-upgrades from `whisper-cli` to `elevenlabs`
3. Streaming speak auto-enables for lower latency

This only applies when no provider is explicitly set via CLI or env var.
To force local providers, set them explicitly:

```bash
SB_VOICE_TTS_PROVIDER="system"       # keep local TTS
SB_VOICE_STT_PROVIDER="whisper-cli"  # keep local STT (audio never leaves machine)
```

### Config file (alternative to env vars)

```yaml
voice:
  enabled: true
  mode: vad
  barge_in: true
  streaming_speak:
    enabled: true
  stt:
    provider: elevenlabs
    lang: hi
  tts:
    provider: elevenlabs
    voice_id: "JBFqnCBsd6RMkjVDRZzb"
    elevenlabs_model: eleven_multilingual_v2
    elevenlabs_output_format: mp3_22050_32
```

### Architecture

- `elevenlabs.py` — `ElevenLabsAdapter` wraps the `elevenlabs` SDK.
- Session-scoped: one adapter per `VoiceIO` instance, shared between
  TTS and STT, reusing the HTTP connection pool.
- Lazy import: the `elevenlabs` package is imported on first use.
  All local-first voice functionality works without it installed.

### Privacy Modes

| Mode | What leaves the machine | Config |
|---|---|---|
| Full ElevenLabs | Text (TTS) + audio (STT) | Default when API key present |
| ElevenLabs TTS only | Text only | `SB_VOICE_STT_PROVIDER=whisper-cli` |
| ElevenLabs STT only | Audio only | `SB_VOICE_TTS_PROVIDER=system` |
| Fully local | Nothing | Remove `ELEVENLABS_API_KEY` |

## Dependency Model

- Minimal optional extras:
  - `voice`: microphone capture (`sounddevice`)
  - `voice_plus`: optional `webrtcvad`, playback tooling, and `elevenlabs`
- Local-first behavior remains available without cloud STT/TTS.

## Testing Strategy (No Mic Required)

- Chunking behavior and flush semantics
- Barge-in stop invocation with mocks
- VoiceIO streaming speak/dedup behavior
- VAD fallback speech start/end with synthetic frames
- Config precedence (CLI > env > config)
- ElevenLabs adapter (mocked SDK, no API key needed)
- Env var resolution (46 tests covering all SB_VOICE_* vars)

Tests are in `tests/voice/test_voice_*.py`.

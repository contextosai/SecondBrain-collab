"""``sb voice-test`` — record from mic and transcribe with whisper-cli."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import typer

from brain.cli._factory import console

# Default audio device index for macOS avfoundation (MacBook Pro Microphone).
_DEFAULT_DEVICE = "1"
_DEFAULT_DURATION = 5
# Use multilingual base model by default so Indian and other non-English
# languages work out of the box.  English speakers can pass --model base.en
# for a faster English-only variant.
_DEFAULT_MODEL = "base"
_MODEL_DIR = Path.home() / ".local" / "share" / "whisper"


def _find_whisper_cli() -> str | None:
    return shutil.which("whisper-cli")


def _find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def _list_audio_devices(ffmpeg_bin: str) -> list[tuple[str, str]]:
    """Return [(index, name), ...] for avfoundation audio devices only."""
    result = subprocess.run(
        [ffmpeg_bin, "-f", "avfoundation", "-list_devices", "true", "-i", ""],
        capture_output=True,
        text=True,
    )
    devices: list[tuple[str, str]] = []
    in_audio_section = False
    for line in (result.stdout + result.stderr).splitlines():
        if "AVFoundation audio devices" in line:
            in_audio_section = True
            continue
        if "AVFoundation video devices" in line:
            in_audio_section = False
            continue
        if not in_audio_section:
            continue
        m = re.search(r"\[(\d+)\]\s+(.+)", line)
        if m:
            devices.append((m.group(1), m.group(2).strip()))
    return devices


def _pick_builtin_mic(devices: list[tuple[str, str]]) -> str:
    """Return the index of the MacBook/built-in mic, defaulting to '1'."""
    for idx, name in devices:
        if any(k in name.lower() for k in ("macbook", "built-in", "internal")):
            return idx
    return _DEFAULT_DEVICE


def _test_tts(text: str, rate: int = 175) -> bool:
    """Speak text via say and return True if successful."""
    say = shutil.which("say")
    if say is None:
        return False
    import os
    import tempfile

    fd, raw = tempfile.mkstemp(prefix="sb_tts_test_", suffix=".aiff")
    os.close(fd)
    out = Path(raw)
    try:
        subprocess.run(
            [say, "-r", str(rate), "-o", str(out), text],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not out.exists() or out.stat().st_size < 100:
            return False
        afplay = shutil.which("afplay")
        if afplay:
            subprocess.run([afplay, str(out)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        out.unlink(missing_ok=True)
    return True


def register(app: typer.Typer) -> None:
    @app.command("voice-test")
    def voice_test(
        duration: int = typer.Option(
            _DEFAULT_DURATION,
            "--duration",
            "-d",
            help="Recording duration in seconds",
            min=1,
            max=60,
        ),
        model: str = typer.Option(
            _DEFAULT_MODEL,
            "--model",
            "-m",
            help="Whisper model name (e.g. base, large-v3, large-v3-turbo)",
        ),
        device: str = typer.Option(
            "", "--device", help="avfoundation audio device index (auto-detected if empty)"
        ),
        lang: str = typer.Option(
            "en", "--lang", "-l", help="Spoken language code or name (e.g. hi, hindi, ta, tamil)"
        ),
        lang_preset: str = typer.Option(
            "",
            "--lang-preset",
            help="Indian language shortcut: hindi|bengali|tamil|telugu|kannada|malayalam|marathi|gujarati|punjabi|urdu",  # noqa: E501
        ),
        show_devices: bool = typer.Option(
            False, "--list-devices", help="List available audio input devices and exit"
        ),
        tts_only: bool = typer.Option(
            False, "--tts", help="Test TTS output only (no mic recording)"
        ),
        tts_rate: int = typer.Option(175, "--tts-rate", help="Speaking rate for TTS test"),
    ) -> None:
        """Record from your microphone and transcribe with whisper-cli.

        Also verifies TTS (speakers) by speaking the transcript back.

        Indian language examples:
            sb voice-test --lang-preset hindi
            sb voice-test --lang hi --model large-v3-turbo
            sb voice-test --lang ta --model large-v3

        English examples:
            sb voice-test
            sb voice-test --tts               # test speakers only
            sb voice-test --duration 10 --model base.en
        """
        from brain.voice.stt import _INDIAN_LANG_SET, normalize_lang, recommended_whisper_model

        # --lang-preset overrides --lang; resolve friendly name → BCP-47
        if lang_preset:
            lang = lang_preset
        lang = normalize_lang(lang)

        # When targeting an Indian language and user hasn't picked a non-default
        # model, auto-suggest the recommended multilingual model.
        effective_model = model
        if lang in _INDIAN_LANG_SET and model == _DEFAULT_MODEL:
            effective_model = recommended_whisper_model(lang, tier="balanced")
            console.print(
                f"[dim]Indian language detected ('{lang}'). "
                f"Auto-selecting recommended model: [bold]{effective_model}[/bold][/dim]"
            )
        ffmpeg_bin = _find_ffmpeg()
        whisper_bin = _find_whisper_cli()

        # --- TTS-only mode ---
        if tts_only:
            console.print(
                "\n[bold cyan]TTS test[/bold cyan] — you should hear this spoken aloud:\n"
            )
            phrase = (
                "SecondBrain voice test. If you can hear this, text to speech is working correctly."
            )
            ok = _test_tts(phrase, rate=tts_rate)
            if ok:
                console.print("[green][OK][/green]  TTS (say + afplay) is working.")
            else:
                console.print(
                    "[red][FAIL][/red] TTS failed. Check: is 'say' in PATH? Is your audio output active?"  # noqa: E501
                )
                raise typer.Exit(1)
            return

        # --- preflight checks ---
        if ffmpeg_bin is None:
            console.print("[red][FAIL][/red] ffmpeg not found. Install with: brew install ffmpeg")
            raise typer.Exit(1)
        if whisper_bin is None:
            console.print(
                "[red][FAIL][/red] whisper-cli not found. Install with: brew install whisper-cpp"
            )
            raise typer.Exit(1)

        devices = _list_audio_devices(ffmpeg_bin)

        if show_devices:
            console.print("[bold]Available audio input devices:[/bold]")
            for idx, name in devices:
                console.print(f"  [{idx}] {name}")
            return

        chosen_device = device if device else _pick_builtin_mic(devices)

        # Resolve model to file path
        from brain.voice.stt import _resolve_whisper_cpp_model

        try:
            model_path = _resolve_whisper_cpp_model(effective_model, lang)
        except RuntimeError as e:
            console.print(f"[red][FAIL][/red] {e}")
            raise typer.Exit(1)

        # --- record ---
        with tempfile.TemporaryDirectory(prefix="sb_voice_test_") as td:
            wav_path = Path(td) / "recording.wav"
            out_stem = Path(td) / "transcript"

            console.print(
                f"\n[bold cyan]Speak now![/bold cyan] Recording for {duration}s "
                f"(device [{chosen_device}], model: {model_path.name})\n"
            )

            # Countdown while recording
            record_proc = subprocess.Popen(
                [
                    ffmpeg_bin,
                    "-y",
                    "-f",
                    "avfoundation",
                    "-i",
                    f":{chosen_device}",
                    "-t",
                    str(duration),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(wav_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            start = time.monotonic()
            while record_proc.poll() is None:
                elapsed = time.monotonic() - start
                remaining = max(0, duration - elapsed)
                bar_filled = int((elapsed / duration) * 20)
                bar = "█" * bar_filled + "░" * (20 - bar_filled)
                sys.stderr.write(f"\r  [{bar}] {remaining:.1f}s remaining  ")
                sys.stderr.flush()
                time.sleep(0.1)

            sys.stderr.write("\r" + " " * 50 + "\r")
            sys.stderr.flush()

            if record_proc.returncode != 0:
                console.print(
                    "[red][FAIL][/red] Recording failed. Check mic permissions in System Settings > Privacy > Microphone."  # noqa: E501
                )
                raise typer.Exit(1)

            if not wav_path.exists() or wav_path.stat().st_size < 1000:
                console.print(
                    "[yellow][WARN][/yellow] Recording appears empty — check your mic is not muted."
                )
                raise typer.Exit(1)

            # --- transcribe ---
            console.print("[dim]Transcribing...[/dim]")
            t0 = time.monotonic()
            result = subprocess.run(
                [
                    whisper_bin,
                    "-m",
                    str(model_path),
                    "-f",
                    str(wav_path),
                    "-l",
                    lang,
                    "-otxt",
                    "-of",
                    str(out_stem),
                    "--no-prints",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            elapsed_ms = (time.monotonic() - t0) * 1000

            if result.returncode != 0:
                console.print("[red][FAIL][/red] whisper-cli exited with an error.")
                raise typer.Exit(1)

            text_file = Path(str(out_stem) + ".txt")
            transcript = text_file.read_text(encoding="utf-8").strip() if text_file.exists() else ""

            if not transcript:
                console.print(
                    "[yellow][WARN][/yellow] No speech detected. Try speaking louder or closer to the mic."  # noqa: E501
                )
                raise typer.Exit(0)

            console.print(f"\n[bold green]Transcript[/bold green] [dim]({elapsed_ms:.0f} ms)[/dim]")
            console.print(f"[white]{transcript}[/white]\n")

            # --- TTS speak-back ---
            console.print("[dim]Speaking transcript via TTS...[/dim]")
            ok = _test_tts(transcript, rate=tts_rate)
            if ok:
                console.print(
                    "[green][OK][/green]  TTS working — you should have heard the transcript."
                )
            else:
                console.print("[yellow][WARN][/yellow] TTS failed (say/afplay not available).")

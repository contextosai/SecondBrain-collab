# macOS Audio Setup for `sb listen`

One-time setup to route Zoom, Google Meet, Teams, or any other app's speaker audio through BlackHole
so SecondBrain can transcribe it locally via mlx-whisper on your M4 Pro.

---

## Step 1 — Install BlackHole

```bash
brew install blackhole-2ch
```

Restart your Mac after installation so the driver registers with Core Audio.

---

## Step 2 — Create a Multi-Output Device

1. Open **Audio MIDI Setup** (Spotlight → "Audio MIDI Setup").
2. Click the **`+`** button at the bottom-left → **Create Multi-Output Device**.
3. In the right panel, check **both**:
   - Your real output (e.g. "MacBook Pro Speakers" or your headphones)
   - **BlackHole 2ch**
4. Optionally rename it to "Zoom + BlackHole".

> **Why?** This ensures you can still hear the call *while* BlackHole
> simultaneously captures the audio stream for SecondBrain.

---

## Step 3 — Set App Speaker Output

1. Open your call app, for example **Zoom** → Settings → Audio.
2. Under **Speaker**, select your new **Multi-Output Device** ("Zoom + BlackHole").

> Do the same for any other app you want to capture.

---

## Step 4 — Find the BlackHole Device ID

```bash
sb listen devices
```

Look for **BlackHole 2ch** in the output table.  Note its **ID** (typically 2 or 3).

If you have not set `device_id` in config yet, `sb listen start` now auto-selects the
first input device whose name contains `BlackHole`.

---

## Step 5 — Save the Device ID

Add to `~/.config/secondbrain/config.toml` (create file if it doesn't exist):

```toml
[capture]
device_id = 2          # replace with your BlackHole ID from step 4
chunk_seconds = 30     # seconds per transcription chunk
language = "en"        # change to "hi", "ta", etc. for other languages
model = "mlx-community/whisper-base-mlx"  # or whisper-small-mlx for better accuracy
```

---

## Step 6 — Install Python Dependencies

```bash
uv pip install secondbrain-os[capture]
```

This installs `sounddevice` and `mlx-whisper`.  The mlx-whisper model weights
are downloaded automatically on first use (~74 MB for base, ~244 MB for small).

---

## Smoke Test

Join a Zoom/Meet/Teams call, or play any loud local audio through the same
output path, then:

```bash
sb listen start --device 0 --title "Test Call" --chunk 10
```

Speak for 10 seconds, then press **Ctrl-C**.

You should see:
- Transcribed text printed to the terminal
- A meeting note at `vault/meetings/YYYY-MM-DD-test-call.md`
- The note ingested into the vector store (searchable via `sb ask`)

If the per-chunk meter stays at `rms=-120.0 dBFS`, SecondBrain is receiving
literal silence from Core Audio. That is a routing problem, not a Whisper
problem.

To isolate it quickly:

1. Leave `sb listen start --device 0 --chunk 5` running.
2. Play loud non-Zoom audio through the same output route.
3. If the meter is still `-120.0 dBFS`, your Multi-Output Device / BlackHole
   route is not active yet.
4. If the meter moves above `-120.0 dBFS`, the route is working and Zoom only
   needs its Speaker set to that same Multi-Output Device.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `sounddevice` can't find BlackHole | Restart Mac after `brew install blackhole-2ch` |
| Device ID not found | Run `sb listen devices` and update `config.toml` |
| Blank transcript | Check Zoom/Meet/Teams speaker is set to the Multi-Output Device |
| Transcript repeats short words like `you` | You are probably recording the wrong device or near-silence; confirm `sb listen start` shows `BlackHole` in the device name and watch the dBFS level warnings |
| `rms=-120.0 dBFS` on every chunk | No audio is reaching the selected Core Audio input. Check the app Speaker setting, Multi-Output Device, and BlackHole routing. |
| `ZoomAudioDevice` appears but stays silent | Treat it as diagnostic only; the reliable route is still Zoom Speaker → Multi-Output Device → BlackHole 2ch input capture |
| `mlx_whisper` import error | Run `uv pip install mlx-whisper` |
| Mic / speaker permission denied | System Settings → Privacy → Microphone → allow Terminal |
| Model download slow | Happens once; models cached in `~/.cache/huggingface/` |

---

## Choosing a Whisper Model

| Model | Size | Speed (M4 Pro) | Accuracy |
|-------|------|----------------|----------|
| `whisper-base-mlx` | 74 MB | ~1s / 30s chunk | Good for clear speech |
| `whisper-small-mlx` | 244 MB | ~2s / 30s chunk | Better with accents |
| `whisper-large-v3-mlx` | 1.5 GB | ~5s / 30s chunk | Best accuracy |

Set via `config.toml` or `sb listen start --model mlx-community/whisper-small-mlx`.

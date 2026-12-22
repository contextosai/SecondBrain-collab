"""``sb listen`` — capture live Teams/call audio and extract meeting intelligence.

Usage::

    sb listen devices                            # list audio input devices
    sb listen start --title "Weekly Sync"        # begin a capture session
    sb listen start --title "Standup" --json     # JSON output
    sb listen start --device 2 --chunk 15        # custom device + chunk size

Prerequisites::

    brew install blackhole-2ch
    uv pip install secondbrain-os[capture]

Then route your Zoom / Meet / Teams speaker output through a Multi-Output Device (BlackHole
+ your speakers) in macOS Audio MIDI Setup.  See scripts/setup-audio.md.
"""

from __future__ import annotations

from typing import Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import console


def register(app: typer.Typer) -> None:
    listen_app = typer.Typer(
        help="Capture live call audio and extract meeting intelligence.",
    )
    app.add_typer(listen_app, name="listen")

    # ------------------------------------------------------------------ #
    # sb listen devices                                                    #
    # ------------------------------------------------------------------ #

    @listen_app.command("devices")
    def list_devices() -> None:
        """List available audio input devices to find the BlackHole 2ch ID."""
        try:
            from brain.capture.audio import list_devices as _list
        except ImportError:
            console.print(
                "[red]sounddevice not installed.[/red] Run: uv pip install secondbrain-os[capture]"
            )
            raise typer.Exit(1)

        devices = _list()
        if not devices:
            console.print("[yellow]No audio input devices found.[/yellow]")
            return

        table = Table(title="Audio Input Devices")
        table.add_column("ID", style="cyan", width=5)
        table.add_column("Name", style="white")
        table.add_column("Inputs", style="yellow", width=8)
        table.add_column("Sample Rate", style="dim", width=12)
        for d in devices:
            table.add_row(
                str(d["id"]),
                d["name"],
                str(d["max_input_channels"]),
                str(int(d["default_samplerate"])),
            )
        console.print(table)
        console.print(
            "\n[dim]Set your BlackHole device ID in "
            "~/.config/secondbrain/config.toml under [capture] device_id.[/dim]"
        )

    # ------------------------------------------------------------------ #
    # sb listen start                                                      #
    # ------------------------------------------------------------------ #

    @listen_app.command("start")
    def start(
        title: str = typer.Option("", "--title", "-t", help="Meeting title."),
        device: Optional[int] = typer.Option(
            None, "--device", "-d", help="BlackHole device ID (overrides config.toml)."
        ),
        chunk: Optional[int] = typer.Option(
            None, "--chunk", help="Chunk size in seconds (default: 30)."
        ),
        model: Optional[str] = typer.Option(
            None, "--model", help="MLX Whisper model repo (default: whisper-base-mlx)."
        ),
        language: str = typer.Option("en", "--lang", help="Spoken language code."),
        provider_name: str = typer.Option(
            "",
            "--provider",
            help="LLM provider for extraction (anthropic, openai, …). Empty = auto.",
        ),
        ingest: bool = typer.Option(
            True,
            "--ingest/--no-ingest",
            help="Ingest the vault note into the vector store after capture.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output."),
    ) -> None:
        """Start live audio capture. Press Ctrl-C to stop and extract intelligence."""
        import datetime as _dt

        # ── preflight: capture package ──────────────────────────────────
        try:
            from brain.capture import CaptureConfig, CaptureSession, write_vault_note
        except ImportError:
            console.print(
                "[red]capture dependencies missing.[/red] Run: uv pip install secondbrain-os[capture]"
            )
            raise typer.Exit(1)

        try:
            import sounddevice  # noqa: F401
        except ImportError:
            console.print("[red]sounddevice not installed.[/red] Run: uv pip install sounddevice")
            raise typer.Exit(1)

        try:
            import mlx_whisper  # noqa: F401
        except ImportError:
            console.print("[red]mlx-whisper not installed.[/red] Run: uv pip install mlx-whisper")
            raise typer.Exit(1)

        # ── build config ────────────────────────────────────────────────
        raw_capture_settings = CaptureConfig.load_capture_settings()
        cfg = CaptureConfig.from_config_file(device_id=device)
        if chunk is not None:
            cfg.chunk_seconds = chunk
        if model is not None:
            cfg.model_repo = model
        cfg.language = language

        device_explicit = device is not None or raw_capture_settings.get("device_id") is not None
        try:
            from brain.capture.audio import find_input_device, validate_input_device
        except ImportError:
            console.print(
                "[red]capture audio helpers unavailable.[/red] "
                "Run: uv pip install secondbrain-os[capture]"
            )
            raise typer.Exit(1)

        if not device_explicit:
            blackhole = find_input_device("BlackHole")
            if blackhole and blackhole["id"] != cfg.device_id:
                cfg.device_id = int(blackhole["id"])
                console.print(
                    f"[dim]Auto-selected BlackHole input device {cfg.device_id} "
                    f"({blackhole['name']}).[/dim]"
                )

        try:
            selected_device = validate_input_device(
                cfg.device_id,
                sample_rate=cfg.sample_rate,
                channels=1,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        device_name = str(selected_device["name"])
        if "blackhole" not in device_name.lower():
            console.print(
                f"[yellow]Using input device {cfg.device_id} ({device_name}).[/yellow] "
                "If Zoom audio is not transcribing, route the app's speaker output through "
                "a Multi-Output Device with BlackHole and rerun `sb listen devices`."
            )

        if not title:
            title = f"Meeting {_dt.datetime.now().strftime('%Y-%m-%d %H:%M')}"

        console.print(
            f"[bold]SecondBrain Live Capture[/bold] · "
            f"device={cfg.device_id} ({device_name}) · chunk={cfg.chunk_seconds}s · "
            f"model={cfg.model_repo}"
        )
        console.print(f"[bold]Title:[/bold] {title}")

        # ── capture loop ────────────────────────────────────────────────
        session = CaptureSession(cfg, title=title)
        summary = session.start()

        if not summary.full_transcript.strip():
            console.print("\n[yellow]No speech detected — nothing to extract.[/yellow]")
            raise typer.Exit(0)

        n_words = len(summary.full_transcript.split())
        console.print(
            f"\n[green]Captured {len(summary.chunks)} chunk(s), "
            f"~{n_words} words, {summary.duration_s:.0f}s total.[/green]"
        )

        # ── extraction via MeetingCopilotAgent ──────────────────────────
        console.print("[dim]Extracting action items, risks, and follow-ups...[/dim]")
        from brain.meeting import run_meeting_copilot

        llm_provider = None
        if provider_name:
            from brain.providers import make_provider

            llm_provider = make_provider(provider_name, None)

        try:
            output = run_meeting_copilot(
                summary.full_transcript,
                title=summary.meeting_title,
                provider=llm_provider,
                strict_llm=bool(provider_name),
            )
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Extraction error:[/red] {exc}")
            raise typer.Exit(1)

        # ── vault write ─────────────────────────────────────────────────
        from brain.config import get_settings

        settings = get_settings()
        note_path = write_vault_note(summary, output, settings.paths.vault)
        console.print(f"[green]Saved:[/green] {note_path}")

        # ── optional vector ingest ──────────────────────────────────────
        if ingest:
            try:
                from brain.ingest import ingest_file

                result = ingest_file(note_path)
                added = result.get("chunks_added", "?")
                console.print(f"[dim]Ingested {added} chunks into vector store.[/dim]")
            except Exception as exc:  # noqa: BLE001
                console.print(f"[yellow]Ingest skipped:[/yellow] {exc}")

        # ── output ──────────────────────────────────────────────────────
        if json_out:
            data = output.model_dump()
            data["session_id"] = summary.session_id
            data["note_path"] = str(note_path)
            console.print(JSON.from_data(data))
            return

        console.print(f"\n[bold]Meeting:[/bold] {output.meeting_title or '(untitled)'}")
        if output.summary:
            console.print(f"[bold]Summary:[/bold] {output.summary}\n")

        if output.action_items:
            table = Table(title=f"Action Items ({len(output.action_items)})")
            table.add_column("Owner", style="cyan")
            table.add_column("Priority", style="yellow")
            table.add_column("Due", style="green")
            table.add_column("Description", style="white", max_width=70)
            for ai in output.action_items:
                table.add_row(
                    ai.owner or "?",
                    ai.priority.value,
                    ai.due_date,
                    ai.description[:80],
                )
            console.print(table)
        else:
            console.print("[dim]No action items detected.[/dim]")

        if output.risks:
            risk_table = Table(title=f"Risks ({len(output.risks)})")
            risk_table.add_column("Level", style="red")
            risk_table.add_column("Description", style="white", max_width=80)
            for r in output.risks:
                risk_table.add_row(r.level.value, r.description[:100])
            console.print(risk_table)

        if output.follow_ups:
            console.print(f"\n[bold]Follow-ups ({len(output.follow_ups)}):[/bold]")
            for f in output.follow_ups:
                console.print(f"  • {f.topic[:80]}")

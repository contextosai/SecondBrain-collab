"""Built-in Indriya source profiles."""

from __future__ import annotations

from pathlib import Path

from brain.antahkarana.indriya.contracts import SourceProfile
from brain.config import Settings


def _resolve_relative(root: Path, value: str) -> str:
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        return str(candidate)
    return str((root / candidate).resolve())


def default_source_profiles(settings: Settings) -> list[SourceProfile]:
    state_dir = settings.paths.state_dir
    vault_dir = settings.paths.vault
    return [
        SourceProfile(
            profile_id="files",
            display_name="Files + Vault Inbox",
            source_kind="watch_folder",
            description="Poll local file drop folders and the vault inbox using the existing capture pipeline.",  # noqa: E501
            config={
                "paths": [
                    _resolve_relative(vault_dir, path) for path in settings.indriya.file_watch_paths
                ],
                "archive": True,
                "quarantine": True,
                "defer": False,
            },
            default_enabled=True,
        ),
        SourceProfile(
            profile_id="browser_clip_localhost",
            display_name="Browser Clipper (Localhost)",
            source_kind="browser_clip_localhost",
            description="Receive browser clip payloads over localhost and enqueue them for ingestion.",  # noqa: E501
            config={
                "host": settings.indriya.browser_clip_host,
                "port": settings.indriya.browser_clip_port,
                "endpoint": settings.indriya.browser_clip_endpoint,
            },
        ),
        SourceProfile(
            profile_id="browser_clip_dropfolder",
            display_name="Browser Clipper (Drop Folder)",
            source_kind="browser_clip_dropfolder",
            description="Read browser clip JSON payloads from a watched local drop folder.",
            config={
                "path": _resolve_relative(state_dir, settings.indriya.browser_clip_dropbox),
                "archive": True,
                "quarantine": True,
            },
        ),
        SourceProfile(
            profile_id="apple_mail_flagged",
            display_name="Apple Mail Flagged",
            source_kind="apple_mail_flagged",
            description="Capture recently flagged Apple Mail messages through the local Apple data plane.",  # noqa: E501
            config={"days": 7, "limit": 20},
        ),
        SourceProfile(
            profile_id="apple_calendar_next",
            display_name="Apple Next Meeting",
            source_kind="apple_calendar_next",
            description="Capture the next meeting context bundle from local Apple Calendar and Mail.",  # noqa: E501
            config={},
        ),
        SourceProfile(
            profile_id="apple_reminders_due",
            display_name="Apple Reminders Due",
            source_kind="apple_reminders_due",
            description="Capture overdue and upcoming Apple Reminders into the local task context.",
            config={"due_within_days": 7, "include_completed": False, "limit": 20},
        ),
        SourceProfile(
            profile_id="screenshots",
            display_name="Screenshots",
            source_kind="screenshots",
            description="Ingest screenshots from a watched local folder and enrich them with shared vision policy.",  # noqa: E501
            config={
                "path": _resolve_relative(state_dir, settings.indriya.screenshot_dropbox),
                "archive": True,
                "quarantine": True,
            },
        ),
        SourceProfile(
            profile_id="voice_notes",
            display_name="Voice Notes",
            source_kind="voice_notes",
            description="Ingest local WAV voice notes and transcribe them with the shared transcription policy.",  # noqa: E501
            config={
                "path": _resolve_relative(state_dir, settings.indriya.voice_note_dropbox),
                "archive": True,
                "quarantine": True,
            },
        ),
    ]

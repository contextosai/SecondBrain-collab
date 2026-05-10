"""Input source adapters for the capture pipeline."""

from .cli_text import capture_from_file as capture_from_text_file
from .cli_text import capture_from_stdin, capture_from_text
from .clipboard import capture_from_clipboard
from .file_import import capture_from_file, collect_files
from .meeting import capture_from_meeting
from .browser_clip import capture_from_browser_clip
from .apple_data import (
    capture_from_apple_calendar_event,
    capture_from_apple_mail,
    capture_from_next_meeting_context,
)
from .media import capture_from_screenshot, capture_from_voice_note
from .reminder_data import capture_from_apple_reminder
from .watch_folder import (
    archive_processed_file,
    collect_watch_manifests,
    collect_watch_files,
    infer_file_path_from_manifest,
    load_watch_manifest,
    move_watch_file,
    quarantine_failed_file,
    save_watch_manifest,
    update_watch_manifest,
    write_watch_manifest,
)

__all__ = [
    "archive_processed_file",
    "capture_from_apple_reminder",
    "capture_from_apple_calendar_event",
    "capture_from_apple_mail",
    "capture_from_browser_clip",
    "collect_watch_manifests",
    "capture_from_clipboard",
    "capture_from_file",
    "capture_from_meeting",
    "capture_from_next_meeting_context",
    "capture_from_screenshot",
    "capture_from_stdin",
    "capture_from_text",
    "capture_from_text_file",
    "capture_from_voice_note",
    "collect_files",
    "collect_watch_files",
    "infer_file_path_from_manifest",
    "load_watch_manifest",
    "move_watch_file",
    "quarantine_failed_file",
    "save_watch_manifest",
    "update_watch_manifest",
    "write_watch_manifest",
]

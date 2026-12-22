"""File/directory import adapter — wraps existing parser for capture envelope creation."""

from __future__ import annotations

import hashlib
from pathlib import Path

from brain.ingest.models import RawCapture, SourceType, UserIntent
from brain.utils.hidden_paths import is_hidden_path


def _file_checksum(path: Path) -> str:
    """Compute SHA-256 of file contents."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


_MIME_MAP = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".html": "text/html",
    ".htm": "text/html",
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".epub": "application/epub+zip",
}


def capture_from_file(
    path: Path,
    *,
    tags: list[str] | None = None,
    project: str | None = None,
    intent: UserIntent = UserIntent.UNKNOWN,
) -> RawCapture:
    """Create a RawCapture from a file.

    For text-based files, reads content into raw_text.
    For binary files (pdf, docx, etc.), uses the existing parser to extract text.
    """
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"File not found: {resolved}")

    suffix = resolved.suffix.lower()
    mime = _MIME_MAP.get(suffix, "application/octet-stream")
    checksum = _file_checksum(resolved)

    # Try to read text content
    raw_text: str | None = None
    if suffix in {".md", ".markdown", ".txt", ".html", ".htm", ".csv"}:
        raw_text = resolved.read_text(encoding="utf-8", errors="replace")
    else:
        # Use existing parser for binary formats
        try:
            from brain.ingest.parser import parse_file

            doc = parse_file(resolved)
            raw_text = doc.content
        except Exception:
            # Store the file path; text extraction failed but capture is still valid
            raw_text = None

    source_type = SourceType.FILE
    lower_name = resolved.name.lower()
    if intent == UserIntent.MEETING or "transcript" in lower_name or "meeting" in lower_name:
        source_type = SourceType.TRANSCRIPT

    cap = RawCapture(
        source_type=source_type,
        source_ref=str(resolved),
        title_hint=resolved.stem.replace("_", " ").replace("-", " "),
        raw_text=raw_text,
        attachment_paths=[str(resolved)] if raw_text is None else [],
        mime_type=mime,
        checksum=checksum,
        tags=tags or [],
        project_hint=project,
        user_intent=intent,
        metadata={"original_filename": resolved.name, "file_size": resolved.stat().st_size},
    )
    # If we already computed file checksum, use that; otherwise compute from text
    if raw_text and not cap.checksum:
        cap.compute_checksum()

    return cap


def collect_files(
    path: Path,
    *,
    recursive: bool = True,
    supported_extensions: tuple[str, ...] | None = None,
    skip_hidden: bool = True,
) -> list[Path]:
    """Collect files from a path (file or directory).

    A file named directly is always returned. ``skip_hidden`` applies to a
    directory walk, where it leaves out dot-files and dot-folders such as
    Obsidian's ``.trash``.
    """
    resolved = Path(path).resolve()
    if resolved.is_file():
        return [resolved]

    if not resolved.is_dir():
        raise FileNotFoundError(f"Path not found: {resolved}")

    default_exts = (".md", ".txt", ".pdf", ".docx", ".pptx", ".html", ".csv", ".xlsx", ".epub")
    exts = supported_extensions or default_exts

    files: list[Path] = []
    for ext in exts:
        pattern = f"*{ext}"
        if recursive:
            files.extend(resolved.rglob(pattern))
        else:
            files.extend(resolved.glob(pattern))

    if skip_hidden:
        files = [f for f in files if not is_hidden_path(f, resolved)]
    return sorted(set(files))

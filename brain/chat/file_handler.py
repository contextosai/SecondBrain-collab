"""File attachment handler for the sb chat REPL.

Supports:
  • Data files    (CSV, TSV, Excel, JSON, JSONL) → profile + sample table as text
  • Images        (PNG, JPG, GIF, WebP) → vision analysis via kernel vision tool
  • PDFs          → text extraction via pypdf
  • Text files    (MD, TXT, RST, PY, etc.) → raw content
  • Any other     → attempt raw text read

Used by:
  • /file <path> slash command in chat
  • Drag-drop auto-detection (single file-path input)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# File type groups
_DATA_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".xls", ".json", ".jsonl", ".ndjson"}
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_PDF_EXTENSIONS = {".pdf"}
_TEXT_EXTENSIONS = {
    ".md",
    ".txt",
    ".rst",
    ".py",
    ".js",
    ".ts",
    ".html",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".sh",
    ".rb",
    ".go",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".cs",
    ".swift",
    ".kt",
    ".sql",
}

# Pattern that matches bare file paths (drag-drop from terminal)
_FILE_PATH_RE = re.compile(
    r"^(?:~|/|\.\.?/)[\w\s\-./(){}[\]@%+,\']*\.\w{1,10}$|"  # absolute/relative path
    r"^[\w\-./(){}[\]@%+,]+\.\w{1,10}$",  # relative with extension
    re.UNICODE,
)

_MAX_TEXT_CHARS = 12_000  # cap on injected text to avoid blowing context


@dataclass
class FileAttachment:
    """Result of processing a file for chat context."""

    path: Path
    kind: str  # "data", "image", "pdf", "text", "unknown"
    context_text: str  # text injected into the message
    summary_line: str  # one-line console summary
    error: str | None = None
    image_analysis: str | None = None  # for image files


def detect_file_drop(text: str) -> Path | None:
    """Return a Path if *text* looks like a dragged-in file path, else None.

    Drag-drop on macOS/iTerm2 pastes the absolute path. We detect this as a
    single-line input matching a path pattern that points to an existing file.
    """
    text = text.strip()
    # Strip shell escape sequences (e.g. spaces escaped as "\ ")
    text = re.sub(r"\\(?=\s)", "", text)
    # Strip surrounding quotes
    if (text.startswith('"') and text.endswith('"')) or (
        text.startswith("'") and text.endswith("'")
    ):
        text = text[1:-1]

    # Must be a single token (no unescaped newlines)
    if "\n" in text:
        return None

    # Expand home dir
    p = Path(text).expanduser()
    if p.exists() and p.is_file():
        return p

    # Try relative to cwd
    p2 = Path.cwd() / text
    if p2.exists() and p2.is_file():
        return p2

    return None


def process_file(path: Path, question: str = "") -> FileAttachment:
    """Load a file and produce context text suitable for chat injection.

    Args:
        path: The file to process.
        question: Optional question to answer (used for image vision analysis).

    Returns:
        FileAttachment with context_text ready to prepend to a user message.
    """
    suffix = path.suffix.lower()

    if suffix in _DATA_EXTENSIONS:
        return _process_data_file(path)
    if suffix in _IMAGE_EXTENSIONS:
        return _process_image_file(path, question)
    if suffix in _PDF_EXTENSIONS:
        return _process_pdf_file(path)
    if suffix in _TEXT_EXTENSIONS:
        return _process_text_file(path)

    # Unknown extension: try text read
    return _process_text_file(path, kind="unknown")


def build_enriched_message(user_input: str, attachment: FileAttachment) -> str:
    """Combine a user message with file context.

    Inserts the file context before the user's question/message so the LLM
    sees the data first.
    """
    parts: list[str] = []
    parts.append(attachment.context_text)
    if user_input.strip():
        parts.append(f"\n---\n{user_input.strip()}")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Private processors
# ---------------------------------------------------------------------------


def _process_data_file(path: Path) -> FileAttachment:
    try:
        from brain.datasets.loader import load_dataset
        from brain.datasets.profiler import profile_dataset

        profile = profile_dataset(path)
        rows, _ = load_dataset(path)

        lines = [
            f"[File attached: {path.name} — {profile.rows:,} rows × {profile.cols} columns ({profile.format.upper()})]",  # noqa: E501
            "",
            "**Dataset Profile:**",
        ]

        # Column summary
        col_lines = ["| Column | Type | Nulls | Unique | Key? |", "| --- | --- | --- | --- | --- |"]
        for c in profile.columns:
            col_lines.append(
                f"| {c.name} | {c.dtype} | {c.null_count} ({c.null_rate:.0%}) "
                f"| {c.unique_count} | {'yes' if c.is_candidate_key else ''} |"
            )
        lines.extend(col_lines)

        # Sample rows (up to 5)
        if rows:
            lines.append("")
            lines.append("**Sample rows (first 5):**")
            headers = list(rows[0].keys())
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("| " + " | ".join("---" for _ in headers) + " |")
            for row in rows[:5]:
                lines.append("| " + " | ".join(str(row.get(h, "")) for h in headers) + " |")

        if profile.caveats:
            lines.append("")
            lines.append("**Data quality notes:**")
            for cav in profile.caveats:
                lines.append(f"- {cav}")

        context_text = "\n".join(lines)
        summary = f"Attached {path.name}: {profile.rows:,} rows × {profile.cols} cols ({profile.format.upper()})"  # noqa: E501

        return FileAttachment(
            path=path, kind="data", context_text=context_text, summary_line=summary
        )

    except Exception as exc:
        return FileAttachment(
            path=path,
            kind="data",
            context_text=f"[File: {path.name} — could not profile: {exc}]",
            summary_line=f"Failed to profile {path.name}: {exc}",
            error=str(exc),
        )


def _process_image_file(path: Path, question: str) -> FileAttachment:
    try:
        from brain.kernel.tools.vision import vision_analyze

        q = question.strip() or "Describe this image in detail."
        result = vision_analyze(str(path), question=q)

        if "error" in result:
            raise ValueError(result["error"])

        analysis = result.get("analysis", "")
        context_text = f"[Image attached: {path.name}]\n\n**Vision analysis:** {analysis}"
        return FileAttachment(
            path=path,
            kind="image",
            context_text=context_text,
            summary_line=f"Analyzed image {path.name}",
            image_analysis=analysis,
        )
    except Exception as exc:
        # Fallback: describe the file without analysis
        stat = path.stat()
        context_text = (
            f"[Image attached: {path.name}] "
            f"({path.suffix.lstrip('.').upper()}, {stat.st_size // 1024} KB)\n"
            f"Note: vision analysis unavailable ({exc}). Describe what you'd like to know about this image."  # noqa: E501
        )
        return FileAttachment(
            path=path,
            kind="image",
            context_text=context_text,
            summary_line=f"Image {path.name} (vision analysis failed: {exc})",
            error=str(exc),
        )


def _process_pdf_file(path: Path) -> FileAttachment:
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        pages_text: list[str] = []
        for page in reader.pages:
            text = page.extract_text()
            if text:
                pages_text.append(text)
        full_text = "\n\n".join(pages_text)

        if len(full_text) > _MAX_TEXT_CHARS:
            full_text = (
                full_text[:_MAX_TEXT_CHARS] + f"\n\n[… truncated at {_MAX_TEXT_CHARS} chars]"
            )

        context_text = f"[PDF attached: {path.name} — {len(reader.pages)} pages]\n\n{full_text}"
        summary = f"Attached PDF {path.name} ({len(reader.pages)} pages, {len(full_text)} chars)"
        return FileAttachment(
            path=path, kind="pdf", context_text=context_text, summary_line=summary
        )

    except Exception as exc:
        return FileAttachment(
            path=path,
            kind="pdf",
            context_text=f"[PDF: {path.name} — text extraction failed: {exc}]",
            summary_line=f"Failed to read PDF {path.name}: {exc}",
            error=str(exc),
        )


def _process_text_file(path: Path, kind: str = "text") -> FileAttachment:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > _MAX_TEXT_CHARS:
            text = text[:_MAX_TEXT_CHARS] + f"\n\n[… truncated at {_MAX_TEXT_CHARS} chars]"

        context_text = f"[File attached: {path.name}]\n\n```\n{text}\n```"
        summary = f"Attached {path.name} ({len(text)} chars)"
        return FileAttachment(path=path, kind=kind, context_text=context_text, summary_line=summary)
    except Exception as exc:
        return FileAttachment(
            path=path,
            kind=kind,
            context_text=f"[File: {path.name} — could not read: {exc}]",
            summary_line=f"Failed to read {path.name}: {exc}",
            error=str(exc),
        )

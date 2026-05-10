"""Read-only perception tools for multimodal advisory agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_perception_tools(registry: "AgentToolRegistry") -> None:
    """Register read-only local perception tools."""
    from brain.agent.tools import ToolSpec

    registry.tools["analyze_image"] = ToolSpec(
        name="analyze_image",
        description="Analyze a local image with the shared vision provider path.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Local image path"},
                "question": {
                    "type": "string",
                    "description": "Question to answer about the image",
                },
            },
            "required": ["path"],
        },
        fn=lambda args: _analyze_image(args),
    )
    registry.tools["transcribe_voice_note"] = ToolSpec(
        name="transcribe_voice_note",
        description="Transcribe and summarize a local WAV voice note without ingesting it.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Local .wav voice note path"},
                "transcribe": {
                    "type": "boolean",
                    "description": "Whether to run local transcription (default true)",
                },
            },
            "required": ["path"],
        },
        fn=lambda args: _transcribe_voice_note(args),
    )
    registry.tools["indriya_health"] = ToolSpec(
        name="indriya_health",
        description="Return read-only Indriya source health and configuration state.",
        parameters={"type": "object", "properties": {}},
        fn=lambda args: _indriya_health(args),
    )
    registry.tools["indriya_recent_context"] = ToolSpec(
        name="indriya_recent_context",
        description="Return recent read-only Indriya source context summaries.",
        parameters={
            "type": "object",
            "properties": {
                "hours": {"type": "integer", "minimum": 1, "maximum": 168},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "source_ids": {"type": "array", "items": {"type": "string"}},
            },
        },
        fn=lambda args: _indriya_recent_context(args),
    )


def _analyze_image(arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.kernel.tools.vision import vision_analyze

    path = str(arguments.get("path", "")).strip()
    question = str(arguments.get("question") or "Describe this image.").strip()
    if not path:
        return {"error": "path is required"}
    try:
        return vision_analyze(path, question=question)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _transcribe_voice_note(arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.ingest.adapters.media import capture_from_voice_note

    path = str(arguments.get("path", "")).strip()
    if not path:
        return {"error": "path is required"}
    try:
        capture = capture_from_voice_note(
            Path(path),
            transcribe=bool(arguments.get("transcribe", True)),
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    return {
        "title": capture.title_hint,
        "source_ref": capture.source_ref,
        "mime_type": capture.mime_type,
        "text": capture.raw_text,
        "metadata": capture.metadata,
        "attachment_paths": list(capture.attachment_paths),
    }


def _indriya_health(_arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        from brain.cli._factory import get_indriya_service

        return get_indriya_service().health()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _indriya_recent_context(arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        from brain.cli._factory import get_indriya_service

        source_ids = arguments.get("source_ids")
        if source_ids is not None and not isinstance(source_ids, list):
            return {"error": "source_ids must be a list when provided"}
        return get_indriya_service().recent_context(
            hours=int(arguments.get("hours") or 24),
            limit=int(arguments.get("limit") or 20),
            source_ids=[str(item) for item in source_ids] if source_ids else None,
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}

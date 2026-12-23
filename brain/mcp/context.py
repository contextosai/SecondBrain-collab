"""Helpers for compiling MCP resources into durable SecondBrain context."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from brain.config import Settings
from brain.ingest import IngestOptions, IngestService

from .models import ResourceReadResult


def resource_payload_to_text(*, server: str, uri: str, payload: dict[str, Any]) -> str:
    contents = payload.get("contents")
    if isinstance(contents, list):
        parts: list[str] = []
        for item in contents:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        if parts:
            return "\n\n".join(parts)
    if isinstance(payload.get("text"), str):
        return str(payload["text"])
    return json.dumps(payload, ensure_ascii=False, indent=2)


def resource_payload_to_context_item(
    *, server: str, uri: str, payload: dict[str, Any]
) -> dict[str, Any]:
    return {
        "source": f"mcp:{server}",
        "uri": uri,
        "text": resource_payload_to_text(server=server, uri=uri, payload=payload),
        "payload": dict(payload),
    }


class MCPContextIngestor:
    """Persist MCP resource payloads as local markdown and ingest them."""

    def __init__(
        self,
        *,
        settings: Settings,
        ingest_service: IngestService,
    ) -> None:
        self.settings = settings
        self.ingest_service = ingest_service

    def ingest_resource(
        self, *, server: str, uri: str, payload: dict[str, Any]
    ) -> ResourceReadResult:
        target = self._target_path(server=server, uri=uri)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = resource_payload_to_text(server=server, uri=uri, payload=payload)
        markdown = "\n".join(
            [
                f"# MCP Resource Snapshot: {uri}",
                "",
                f"- Server: `{server}`",
                f"- URI: `{uri}`",
                "",
                "## Content",
                "",
                text,
                "",
                "## Raw Payload",
                "",
                "```json",
                json.dumps(payload, ensure_ascii=False, indent=2),
                "```",
                "",
            ]
        )
        target.write_text(markdown, encoding="utf-8")
        summary = self.ingest_service.ingest_path(target, self._ingest_options())
        return ResourceReadResult(
            server_id=server,
            resource_name=uri,
            payload=payload,
            text=text,
            stored_path=str(target),
            ingest_summary={
                "indexed_count": summary.indexed_count,
                "skipped_count": summary.skipped_count,
                "error_count": summary.error_count,
                "total_chunks": summary.total_chunks,
            },
        )

    def _target_path(self, *, server: str, uri: str) -> Path:
        safe_name = (
            "".join(char if char.isalnum() else "_" for char in uri).strip("_") or "resource"
        )
        return self.settings.paths.state_dir / "mcp_resources" / server / f"{safe_name}.md"

    def _ingest_options(self) -> IngestOptions:
        return IngestOptions(
            supported_extensions=tuple(self.settings.ingest.supported_extensions),
            recursive=False,
            skip_hidden=self.settings.ingest.skip_hidden,
            trusted_root=self.settings.paths.state_dir / "mcp_resources",
            incremental=self.settings.ingest.incremental,
            max_chunk_size=self.settings.chunking.max_chunk_size,
            overlap=self.settings.chunking.overlap,
            force_index=True,
        )

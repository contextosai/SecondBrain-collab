"""Compile MCP resources into durable local context artifacts."""

from __future__ import annotations

from datetime import datetime, timezone

from .context import MCPContextIngestor, resource_payload_to_text
from .models import CompiledContextArtifact, RegisteredMCPServer
from .provenance import build_provenance, content_hash


class MCPContextCompiler:
    """Persist and compile MCP resource payloads into local ingestable artifacts."""

    def __init__(self, ingestor: MCPContextIngestor):
        self.ingestor = ingestor

    def compile_resource(
        self,
        *,
        server: RegisteredMCPServer,
        resource_uri: str,
        payload: dict[str, object],
    ) -> CompiledContextArtifact:
        stored = self.ingestor.ingest_resource(
            server=server.server_id, uri=resource_uri, payload=payload
        )
        text = resource_payload_to_text(server=server.server_id, uri=resource_uri, payload=payload)
        provenance = build_provenance(
            server_id=server.server_id, resource_uri=resource_uri, payload=payload
        )
        return CompiledContextArtifact(
            source_type="mcp_resource",
            server_id=server.server_id,
            resource_uri=resource_uri,
            title=resource_uri,
            mime_type=_mime_type(payload),
            fetched_at=datetime.now(timezone.utc).isoformat(),
            content_hash=content_hash(text),
            refresh_policy="manual",
            canonical_text=text,
            metadata={
                "trust_tier": server.trust_tier,
                "data_sensitivity": server.data_sensitivity,
                "network_zone": server.network_zone,
            },
            provenance=provenance,
            stored_path=stored.stored_path,
            ingest_summary=stored.ingest_summary,
        )


def _mime_type(payload: dict[str, object]) -> str:
    contents = payload.get("contents")
    if isinstance(contents, list):
        for item in contents:
            if isinstance(item, dict) and isinstance(item.get("mimeType"), str):
                return str(item.get("mimeType"))
    return "text/plain"

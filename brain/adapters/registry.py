"""Adapter registry with explicit capability contracts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from brain.decisions import DecisionCatalog
from brain.ingest import IngestOptions, IngestService
from brain.retrieve import HybridRetriever
from brain.state import EventLog, FileHashStore, VectorStore

from .contracts import CapabilityContract, RetryPolicy, default_contract

if TYPE_CHECKING:
    from brain.graph import ContextGraphStore


AdapterFn = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class Capability:
    name: str
    read_only: bool
    description: str
    fn: AdapterFn
    contract: CapabilityContract


class AdapterRegistry:
    """Capability registry used by orchestrator/action gateway."""

    def __init__(
        self,
        vault_path: Path,
        retriever: HybridRetriever,
        graph_store: ContextGraphStore,
        decision_catalog: DecisionCatalog,
        vector_store: VectorStore,
        file_hash_store: FileHashStore,
        event_log: EventLog,
        ingest_options: IngestOptions | None = None,
    ):
        self.vault_path = Path(vault_path)
        self.retriever = retriever
        self.graph_store = graph_store
        self.decision_catalog = decision_catalog
        self.vector_store = vector_store
        self.file_hash_store = file_hash_store
        self.event_log = event_log
        self.ingest_options = ingest_options or IngestOptions(
            supported_extensions=(".md",),
            recursive=True,
            skip_hidden=False,
            incremental=True,
            force=False,
            max_chunk_size=1100,
            overlap=180,
            continue_on_error=False,
        )
        self.ingest_service = IngestService(
            vector_store=self.vector_store,
            file_hash_store=self.file_hash_store,
            event_log=self.event_log,
        )
        self.capabilities: dict[str, Capability] = {}
        self._register_defaults()

    def _register_defaults(self) -> None:
        self.capabilities["filesystem_read"] = Capability(
            name="filesystem_read",
            read_only=True,
            description="Read local file content.",
            fn=self._filesystem_read,
            contract=CapabilityContract(
                schema_version="1.0.0",
                data_classes=("INTERNAL",),
                approval_mode="read_only",
                arg_constraints={
                    "path": {"type": "string", "required": True},
                },
                timeout_ms=10_000,
                retry_policy=RetryPolicy(max_retries=1, retryable=True),
                idempotency_required=False,
            ),
        )
        self.capabilities["vault_search"] = Capability(
            name="vault_search",
            read_only=True,
            description="Hybrid search over local vault.",
            fn=self._vault_search,
            contract=CapabilityContract(
                schema_version="1.0.0",
                data_classes=("INTERNAL",),
                approval_mode="read_only",
                arg_constraints={
                    "query": {"type": "string", "required": True},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                timeout_ms=10_000,
                retry_policy=RetryPolicy(max_retries=1, retryable=True),
                idempotency_required=False,
            ),
        )
        self.capabilities["graph_query"] = Capability(
            name="graph_query",
            read_only=True,
            description="Query context graph nodes.",
            fn=self._graph_query,
            contract=CapabilityContract(
                schema_version="1.0.0",
                data_classes=("INTERNAL",),
                approval_mode="read_only",
                arg_constraints={
                    "query": {"type": "string", "required": True},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                timeout_ms=10_000,
                retry_policy=RetryPolicy(max_retries=1, retryable=True),
                idempotency_required=False,
            ),
        )
        self.capabilities["decision_lookup"] = Capability(
            name="decision_lookup",
            read_only=True,
            description="List decisions from catalog.",
            fn=self._decision_lookup,
            contract=CapabilityContract(
                schema_version="1.0.0",
                data_classes=("INTERNAL",),
                approval_mode="read_only",
                arg_constraints={
                    "project": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                timeout_ms=10_000,
                retry_policy=RetryPolicy(max_retries=1, retryable=True),
                idempotency_required=False,
            ),
        )
        self.capabilities["ingest"] = Capability(
            name="ingest",
            read_only=False,
            description="Ingest local path into vector index.",
            fn=self._ingest,
            contract=CapabilityContract(
                schema_version="1.0.0",
                data_classes=("INTERNAL",),
                approval_mode="local_write",
                arg_constraints={
                    "path": {"type": "string", "required": True},
                },
                timeout_ms=20_000,
                retry_policy=RetryPolicy(max_retries=0, retryable=False),
                idempotency_required=True,
            ),
        )

    def execute(self, capability: str, args: dict[str, Any]) -> dict[str, Any]:
        if capability not in self.capabilities:
            raise ValueError(f"Unknown capability: {capability}")
        return self.capabilities[capability].fn(args)

    def is_read_only(self, capability: str) -> bool:
        if capability not in self.capabilities:
            return False
        return self.capabilities[capability].read_only

    def get_contract(self, capability: str) -> CapabilityContract:
        if capability not in self.capabilities:
            return default_contract(read_only=False)
        return self.capabilities[capability].contract

    def _filesystem_read(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(args.get("path", "")).strip()
        if not raw_path:
            return {"error": "path required"}
        path = Path(raw_path)
        if not path.is_absolute():
            path = self.vault_path / path
        if not path.exists():
            return {"error": f"Path not found: {path}"}
        if path.is_dir():
            return {"path": str(path), "entries": sorted(p.name for p in path.iterdir())}
        return {"path": str(path), "content": path.read_text(encoding="utf-8", errors="ignore")}

    def _vault_search(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        top_k = int(args.get("top_k", 5))
        results = self.retriever.search(query, top_k=top_k)
        return {
            "results": [
                {
                    "anchor": r.anchor,
                    "path": r.source_path,
                    "text": r.content,
                    "score": r.score,
                }
                for r in results
            ]
        }

    def _graph_query(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        limit = int(args.get("limit", 10))
        return {"nodes": self.graph_store.query_nodes(query, limit=limit)}

    def _decision_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        project = args.get("project")
        limit = int(args.get("limit", 10))
        return {"decisions": self.decision_catalog.list(project=project, limit=limit)}

    def _ingest(self, args: dict[str, Any]) -> dict[str, Any]:
        path = Path(str(args.get("path", "")).strip())
        if not path.exists():
            return {"ingested_count": 0, "skipped_count": 0, "error": f"Path not found: {path}"}
        summary = self.ingest_service.ingest_path(path, self.ingest_options)
        return {"ingested_count": summary.indexed_count, "skipped_count": summary.skipped_count}

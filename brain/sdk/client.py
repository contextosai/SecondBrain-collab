"""SecondBrain — official public SDK entrypoint.

Quickstart::

    from brain.sdk import SecondBrain
    sb = SecondBrain.local()
    snap = sb.snapshot()
    print(snap.to_json())
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from brain.sdk.compat.registry import SchemaVersionRegistry
from brain.sdk.errors import SBConnectionError, SBNotInitializedError
from brain.sdk.snapshot import PRESET_SOURCES, Snapshot, SnapshotFilters, SnapshotRetriever
from brain.sdk.utils.logging import get_sdk_logger, new_trace_id

logger = get_sdk_logger("client")


class SecondBrain:
    """Official public entrypoint for SDK consumers.

    Two construction modes:

    - ``SecondBrain.local()`` — connects directly to local stores (no daemon required).
    - ``SecondBrain.connect(base_url)`` — connects to a running ``sb serve`` daemon.
    """

    def __init__(
        self,
        *,
        _event_log: Any | None = None,
        _memory_store: Any | None = None,
        _retriever: Any | None = None,
        _ontology_service: Any | None = None,
        _vault_path: Path | None = None,
        _db_path: Path | None = None,
        _state_dir: Path | None = None,
        _antahkarana_db_path: Path | None = None,
        _http_base_url: str | None = None,
        _http_auth_token: str | None = None,
    ) -> None:
        self._event_log = _event_log
        self._memory_store = _memory_store
        self._retriever = _retriever
        self._ontology_service = _ontology_service
        self._vault_path = _vault_path
        self._db_path = _db_path
        self._state_dir = _state_dir
        self._antahkarana_db_path = _antahkarana_db_path
        self._http_base_url = _http_base_url
        self._http_auth_token = _http_auth_token
        self._schema_registry = SchemaVersionRegistry()
        self._snapshot_cache: dict[str, tuple[float, Snapshot]] = {}

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def local(
        cls,
        *,
        vault_path: str | Path | None = None,
        state_dir: str | Path | None = None,
        db_path: str | Path | None = None,
        chroma_dir: str | Path | None = None,
        antahkarana_db_path: str | Path | None = None,
    ) -> "SecondBrain":
        """Auto-detect local paths and initialise stores.

        Resolution order: explicit kwarg > SB_* env vars > config-file defaults.

        Raises:
            SBNotInitializedError: If the DB is missing (``sb doctor`` can diagnose).
        """
        from brain.sdk.utils.paths import (
            resolve_antahkarana_db_path,
            resolve_chroma_dir,
            resolve_db_path,
            resolve_state_dir,
            resolve_vault_path,
        )

        if state_dir is None and db_path is not None and str(db_path) != ":memory:":
            state = Path(db_path).expanduser().resolve().parent
        else:
            state = resolve_state_dir(state_dir)
        vault = resolve_vault_path(vault_path)
        db = resolve_db_path(db_path, state_dir=state)
        chroma = resolve_chroma_dir(chroma_dir, state_dir=state)
        antahkarana_db = resolve_antahkarana_db_path(antahkarana_db_path, state_dir=state)

        try:
            from brain.state import EventLog, run_migrations

            run_migrations(db)
            event_log = EventLog(db)
        except Exception as exc:
            raise SBNotInitializedError(f"Failed to open EventLog at {db}: {exc}") from exc

        # MemoryStore — optional (gracefully absent)
        memory_store = None
        try:
            from brain.memory import MemoryStore

            memory_store = MemoryStore(db)
        except Exception as exc:
            logger.warning("MemoryStore unavailable: %s", exc)

        # HybridRetriever — optional (requires ChromaDB)
        retriever = None
        try:
            from brain.config import get_settings
            from brain.retrieve import HybridRetriever
            from brain.state import VectorStore

            settings = get_settings()
            vs = VectorStore(
                chroma,
                model_name=settings.retrieval.embedding_model,
                fallback_model_names=settings.retrieval.embedding_fallback_models,
            )
            retriever = HybridRetriever(vs, vault)
        except Exception as exc:
            logger.warning("HybridRetriever unavailable: %s", exc)

        # OntologyService — optional
        ontology_service = None
        try:
            from brain.ontology.service import OntologyService

            ontology_service = OntologyService(db)
        except Exception as exc:
            logger.warning("OntologyService unavailable: %s", exc)

        return cls(
            _event_log=event_log,
            _memory_store=memory_store,
            _retriever=retriever,
            _ontology_service=ontology_service,
            _vault_path=vault,
            _db_path=db,
            _state_dir=state,
            _antahkarana_db_path=antahkarana_db,
        )

    @classmethod
    def connect(cls, base_url: str, *, auth_token: str | None = None) -> "SecondBrain":
        """Connect to a running ``sb serve`` daemon (HTTP mode).

        Raises:
            SBConnectionError: If the server is unreachable.
        """
        # Probe the health endpoint
        try:
            import urllib.request

            health_url = base_url.rstrip("/") + "/health"
            with urllib.request.urlopen(health_url, timeout=5):
                pass
        except Exception as exc:
            raise SBConnectionError(
                f"Cannot reach SecondBrain daemon at {base_url}: {exc}",
                hint="Start with `sb serve --port 8000`.",
            ) from exc

        return cls(_http_base_url=base_url, _http_auth_token=auth_token)

    # ------------------------------------------------------------------
    # Snapshot
    # ------------------------------------------------------------------

    def snapshot(
        self,
        *,
        as_of: datetime | str | None = None,
        include: list[str] | Literal["default", "full", "light"] = "default",
        filters: SnapshotFilters | None = None,
        cache: bool = True,
        ttl: int = 300,
        schema_version: str = "v1",
    ) -> Snapshot:
        """Return a standard brain-state snapshot.

        Args:
            as_of: Point-in-time for the snapshot (default: now).
            include: Preset name or explicit list of source names.
            filters: Optional filters (time range, tags, max_items, …).
            cache: Return cached snapshot if within TTL.
            ttl: Cache TTL in seconds.
            schema_version: Target schema version. ``"v2"`` can include cognitive state.

        Returns:
            A validated :class:`Snapshot` instance.
        """
        if schema_version not in self._schema_registry.supported():
            from brain.sdk.errors import SBVersionError

            raise SBVersionError(
                f"schema_version {schema_version!r} not supported.",
                hint=f"Supported: {', '.join(self._schema_registry.supported())}",
            )

        resolved_include = (
            PRESET_SOURCES.get(include, include) if isinstance(include, str) else include
        )
        if schema_version == "v2" and include == "full" and "cognitive" not in resolved_include:
            resolved_include = [*resolved_include, "cognitive"]
        flt = filters or SnapshotFilters()
        as_of_dt: datetime | None = None
        if isinstance(as_of, str):
            from datetime import timezone

            as_of_dt = datetime.fromisoformat(as_of).replace(tzinfo=timezone.utc)
        elif isinstance(as_of, datetime):
            as_of_dt = as_of

        cache_key = f"{','.join(sorted(resolved_include))}:{schema_version}"
        if cache and cache_key in self._snapshot_cache:
            cached_ts, cached_snap = self._snapshot_cache[cache_key]
            if time.monotonic() - cached_ts < ttl:
                logger.debug("snapshot cache hit key=%s", cache_key)
                return cached_snap

        if self._http_base_url:
            snap = self._snapshot_via_http(resolved_include, flt, as_of_dt, schema_version)
        else:
            snap = self._snapshot_local(resolved_include, flt, as_of_dt, schema_version)

        if cache:
            self._snapshot_cache[cache_key] = (time.monotonic(), snap)
        return snap

    def snapshot_json(self, **kwargs: Any) -> str:
        """Convenience: return snapshot as deterministic JSON string."""
        return self.snapshot(**kwargs).to_json()

    def _snapshot_local(
        self,
        include: list[str],
        filters: SnapshotFilters,
        as_of: datetime | None,
        schema_version: str,
    ) -> Snapshot:
        retriever = SnapshotRetriever(
            event_log=self._event_log,
            memory_store=self._memory_store,
            retriever=self._retriever,
            ontology_service=self._ontology_service,
            vault_path=self._vault_path,
            antahkarana_db_path=self._antahkarana_db_path,
        )
        return retriever.retrieve(
            include=include,
            filters=filters,
            as_of=as_of,
            schema_version=schema_version,
        )

    def _snapshot_via_http(
        self,
        include: list[str],
        filters: SnapshotFilters,
        as_of: datetime | None,
        schema_version: str,
    ) -> Snapshot:
        import json
        import urllib.request

        payload = {
            "include": include,
            "schema_version": schema_version,
        }
        if as_of is not None:
            payload["as_of"] = as_of.isoformat()

        url = self._http_base_url.rstrip("/") + "/snapshot"
        data = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if self._http_auth_token:
            headers["Authorization"] = f"Bearer {self._http_auth_token}"

        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode()
        except Exception as exc:
            raise SBConnectionError(
                f"HTTP snapshot request failed: {exc}",
                hint="Ensure `sb serve` is running and reachable.",
            ) from exc

        return Snapshot.from_json(raw)

    # ------------------------------------------------------------------
    # Cognitive SDK
    # ------------------------------------------------------------------

    def cognitive(self):
        """Return the experimental Antahkarana cognitive SDK client."""

        from brain.sdk.cognitive import CognitiveClient

        if self._http_base_url:
            return CognitiveClient.connect(
                self._http_base_url,
                auth_token=self._http_auth_token,
            )
        return CognitiveClient.local(db_path=self._antahkarana_db_path)

    def process_cognitive(self, query: str, **kwargs: Any):
        """Run one query through the Antahkarana cognitive loop."""

        return self.cognitive().process(query, **kwargs)

    def cognitive_health(self):
        """Return read-only Antahkarana stack health."""

        return self.cognitive().health()

    def cognitive_trace(self, trace_id: str):
        """Return persisted trace rows for one Antahkarana trace id."""

        return self.cognitive().trace(trace_id)

    def cognitive_snapshot(self, *, trace_limit: int = 5):
        """Return read-only Antahkarana health and recent trace summaries."""

        return self.cognitive().snapshot(trace_limit=trace_limit)

    def cognitive_layers(self):
        """List all known Antahkarana layers and registration state."""

        return self.cognitive().layers()

    def cognitive_layer_state(self, layer_id: str, *, limit: int = 10):
        """Return read-only state for one Antahkarana layer."""

        return self.cognitive().layer_state(layer_id, limit=limit)

    def cognitive_stack_state(self, *, limit: int = 10):
        """Return read-only state for the full Antahkarana stack."""

        return self.cognitive().stack_state(limit=limit)

    def cognitive_goals(self, *, limit: int = 20):
        """Return read-only Sankalpa goal state."""

        return self.cognitive().goals(limit=limit)

    def cognitive_karma(self, *, limit: int = 20):
        """Return read-only Karma ledger summaries."""

        return self.cognitive().karma(limit=limit)

    def cognitive_chitta(self, *, limit: int = 20):
        """Return read-only Chitta memory summaries."""

        return self.cognitive().chitta(limit=limit)

    def cognitive_identity(self, *, limit: int = 20):
        """Return read-only Ahamkara identity state."""

        return self.cognitive().identity(limit=limit)

    def cognitive_functional_state(self, *, limit: int = 20):
        """Return read-only Bhava functional-state summaries."""

        return self.cognitive().functional_state(limit=limit)

    # ------------------------------------------------------------------
    # Agent Discovery SDK
    # ------------------------------------------------------------------

    def agents(self):
        """Return the read-only AgentBuilder discovery SDK client."""

        from brain.sdk.agents import AgentDiscoveryClient

        if self._http_base_url:
            return AgentDiscoveryClient.connect(
                self._http_base_url,
                auth_token=self._http_auth_token,
            )
        return AgentDiscoveryClient.local(db_path=self._db_path, state_dir=self._state_dir)

    def list_agents(self, **kwargs: Any):
        """List registered agents through the read-only SDK discovery client."""

        return self.agents().list(**kwargs)

    def get_agent(self, id_or_slug_or_name: str):
        """Return one registered agent by id, slug, or exact name."""

        return self.agents().get(id_or_slug_or_name)

    def agent_prompts(self, id_or_slug_or_name: str):
        """Return resolved prompt-pack content for one registered agent."""

        return self.agents().prompts(id_or_slug_or_name)

    def builtin_agent_catalog(self, **kwargs: Any):
        """Return shipped built-in catalog definitions without seeding."""

        return self.agents().builtin_catalog(**kwargs)

    def builtin_agent_definition(self, id_or_slug_or_name: str):
        """Resolve one shipped built-in catalog definition."""

        return self.agents().builtin_definition(id_or_slug_or_name)

    def builtin_agent_prompt(self, id_or_slug_or_name: str):
        """Resolve shipped prompt content for one built-in catalog definition."""

        return self.agents().builtin_prompt(id_or_slug_or_name)

    def builtin_agent_catalog_status(self):
        """Return registry coverage for the shipped built-in agent catalog."""

        return self.agents().builtin_catalog_status()

    def run_agent(self, id_or_slug_or_name: str, query: str, **kwargs: Any):
        """Run one advisory/read-only registered agent through the SDK."""

        return self.agents().run(id_or_slug_or_name, query, **kwargs)

    def agent_run_policy(self, id_or_slug_or_name: str, **kwargs: Any):
        """Explain whether an agent is eligible for default SDK runs."""

        return self.agents().run_policy(id_or_slug_or_name, **kwargs)

    # ------------------------------------------------------------------
    # Ask
    # ------------------------------------------------------------------

    def ask(self, question: str, *, top_k: int = 5) -> str:
        """Query the vault. Returns a grounded text answer.

        Raises:
            SBNotInitializedError: If the retriever is not available.
        """
        trace_id = new_trace_id()
        logger.debug("ask trace_id=%s question=%r", trace_id, question[:80])

        if self._retriever is None:
            raise SBNotInitializedError(
                "HybridRetriever is not available.",
                hint="Ensure the vault and Chroma directory exist, then call SecondBrain.local().",
            )

        try:
            results = self._retriever.search(question, top_k=top_k)
            if not results:
                return "No relevant documents found in the vault."

            chunks = []
            for r in results:
                if isinstance(r, dict):
                    chunks.append(r.get("content") or r.get("text") or str(r))
                elif hasattr(r, "content"):
                    chunks.append(str(r.content))
                else:
                    chunks.append(str(r))
            return "\n\n---\n\n".join(chunks[:top_k])
        except Exception as exc:
            logger.warning("ask failed: %s", exc)
            return f"Error retrieving answer: {exc}"

    # ------------------------------------------------------------------
    # Grounded Reasoning
    # ------------------------------------------------------------------

    def grounded_answer(
        self,
        question: str,
        *,
        corpus_id: str = "default",
        top_k: int = 5,
        max_steps: int = 10,
        provider: str | None = None,
        model: str | None = None,
    ) -> Any:
        """Answer a question using grounded reasoning over the local corpus.

        Uses the ``brain.grounded`` KARL-inspired think/retrieve/answer loop.
        Returns a :class:`~brain.grounded.harness.trajectory.Trajectory` Pydantic
        model with ``final_answer``, ``citations``, and step-by-step trace.

        Args:
            question: The question to answer.
            corpus_id: Chroma corpus to search (default: ``"default"``).
            top_k: Number of chunks to retrieve per step.
            max_steps: Maximum reasoning steps.
            provider: LLM provider name (``None`` → auto-resolved from config).
            model: Model name override.

        Returns:
            A :class:`~brain.grounded.harness.trajectory.Trajectory` instance.
            Access ``trajectory.final_answer`` for the answer text.
        """
        trace_id = new_trace_id()
        logger.debug("grounded_answer trace_id=%s question=%r", trace_id, question[:80])

        try:
            from brain.grounded.harness.agent import GroundedAgent
            from brain.grounded.plugins import (
                CitationEnforcementPlugin,
                CompressionPlugin,
                TerminationPlugin,
            )
        except ImportError as exc:
            from brain.sdk.errors import SBError

            raise SBError(
                f"brain.grounded is not available: {exc}",
                hint="Ensure the secondbrain package is fully installed.",
            ) from exc

        resolved_provider = provider
        if resolved_provider is None and self._vault_path is not None:
            try:
                from brain.config import get_settings

                settings = get_settings()
                if settings.resilience.providers:
                    resolved_provider = settings.resilience.providers[0]
            except Exception:
                pass

        chroma_dir = self._vault_path.parent / "state" / "chroma" if self._vault_path else None
        if chroma_dir is None:
            try:
                from brain.config import get_settings

                chroma_dir = get_settings().paths.chroma_dir
            except Exception:
                pass

        plugins = [
            TerminationPlugin(max_steps=max_steps, max_retrievals=5),
            CompressionPlugin(token_threshold=4000),
            CitationEnforcementPlugin(),
        ]

        agent = GroundedAgent(
            provider_name=resolved_provider,
            model=model,
            plugins=plugins,
            max_steps=max_steps,
            corpus_id=corpus_id,
            persist_dir=chroma_dir,
            top_k=top_k,
        )
        return agent.answer(question)

    # ------------------------------------------------------------------
    # Ingest
    # ------------------------------------------------------------------

    def ingest(self, path: str | Path) -> dict[str, Any]:
        """Ingest a file or directory into the vault.

        Returns a summary dict with keys ``ingested``, ``skipped``, ``errors``.
        """
        trace_id = new_trace_id()
        logger.debug("ingest trace_id=%s path=%s", trace_id, path)

        try:
            from brain.ingest import ingest_path

            return ingest_path(Path(path))
        except Exception as exc:
            logger.warning("ingest failed: %s", exc)
            return {"ingested": 0, "skipped": 0, "errors": [str(exc)]}

    # ------------------------------------------------------------------
    # Schema registry accessor
    # ------------------------------------------------------------------

    @property
    def schema(self) -> SchemaVersionRegistry:
        """Access the schema registry: current(), supported(), validate(), upcast()."""
        return self._schema_registry

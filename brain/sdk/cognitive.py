"""Cognitive SDK facade for the Antahkarana stack.

The classes in this module are the public SDK boundary for running and
inspecting the cognitive loop. They intentionally wrap ``brain.antahkarana``
instead of requiring SDK users to import runtime internals directly.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydantic import BaseModel, Field

from brain.antahkarana.config import AntahkaranaConfig as CognitiveConfig
from brain.sdk._cognitive_state import layer_state, layer_summaries, stack_state
from brain.sdk.errors import SBConnectionError
from brain.sdk.utils.paths import resolve_antahkarana_db_path


class CognitiveRunRequest(BaseModel):
    """Input for one Antahkarana cognitive-loop run."""

    query: str
    content: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    priority: float = Field(default=0.5, ge=0.0, le=1.0)
    trace_id: str | None = None
    include_trace: bool = True


class CognitiveRunResult(BaseModel):
    """SDK-safe result of one cognitive-loop run."""

    answer: str | None = None
    confidence: float = 0.0
    plan: dict[str, Any] | None = None
    karma_id: str | None = None
    blocked: bool = False
    block_reason: str | None = None
    trace_id: str = ""
    impression_count: int = 0
    impressions: list[dict[str, Any]] = Field(default_factory=list)
    trace: list[dict[str, Any]] = Field(default_factory=list)


class CognitiveHealth(BaseModel):
    """Read-only health view of the cognitive stack."""

    enabled: bool
    registered_layers: list[str] = Field(default_factory=list)
    layer_health: dict[str, Any] = Field(default_factory=dict)
    layer_display_names: dict[str, str] = Field(default_factory=dict)
    layer_source_status: dict[str, str] = Field(default_factory=dict)
    layer_runtime_responsibilities: dict[str, str] = Field(default_factory=dict)
    db_path: str | None = None
    error: str | None = None


class CognitiveTrace(BaseModel):
    """Rows for a persisted Antahkarana trace."""

    trace_id: str
    rows: list[dict[str, Any]] = Field(default_factory=list)


class CognitiveSnapshot(BaseModel):
    """Snapshot-friendly cognitive state summary."""

    health: CognitiveHealth
    recent_traces: list[dict[str, Any]] = Field(default_factory=list)


class CognitiveLayerSummary(BaseModel):
    """Read-only summary for one Antahkarana layer."""

    layer_id: str
    display_name: str = ""
    source_status: str = ""
    runtime_responsibility: str = ""
    registered: bool = False
    enabled: bool = False
    health: dict[str, Any] = Field(default_factory=dict)


class CognitiveLayerState(BaseModel):
    """Read-only state projection for one Antahkarana layer."""

    layer_id: str
    display_name: str = ""
    source_status: str = ""
    runtime_responsibility: str = ""
    registered: bool = False
    enabled: bool = False
    health: dict[str, Any] = Field(default_factory=dict)
    state: dict[str, Any] = Field(default_factory=dict)
    recent_impulses: list[dict[str, Any]] = Field(default_factory=list)
    recent_impressions: list[dict[str, Any]] = Field(default_factory=list)


class CognitiveStackState(BaseModel):
    """Read-only state projection for the full Antahkarana stack."""

    db_path: str
    health: dict[str, Any] = Field(default_factory=dict)
    layers: list[CognitiveLayerSummary] = Field(default_factory=list)
    layer_states: dict[str, CognitiveLayerState] = Field(default_factory=dict)


class CognitiveClient:
    """Programmatic Antahkarana client for local and HTTP SDK modes."""

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        config: CognitiveConfig | None = None,
        policy_catalog: Any | None = None,
        decision_store: Any | None = None,
        memory_store: Any | None = None,
        llm_provider: Any | None = None,
        http_base_url: str | None = None,
        http_auth_token: str | None = None,
    ) -> None:
        self._db_path = resolve_antahkarana_db_path(db_path) if db_path is not None else None
        self._config = config
        self._policy_catalog = policy_catalog
        self._decision_store = decision_store
        self._memory_store = memory_store
        self._llm_provider = llm_provider
        self._http_base_url = http_base_url.rstrip("/") if http_base_url else None
        self._http_auth_token = http_auth_token

    @classmethod
    def local(
        cls,
        *,
        db_path: str | Path | None = None,
        config: CognitiveConfig | None = None,
        policy_catalog: Any | None = None,
        decision_store: Any | None = None,
        memory_store: Any | None = None,
        llm_provider: Any | None = None,
    ) -> "CognitiveClient":
        """Build a local cognitive client.

        Advanced builder integrations can pass the same optional dependencies
        accepted by ``brain.antahkarana.builder.build_stack`` without importing
        Antahkarana internals directly.
        """

        return cls(
            db_path=db_path,
            config=config,
            policy_catalog=policy_catalog,
            decision_store=decision_store,
            memory_store=memory_store,
            llm_provider=llm_provider,
        )

    @classmethod
    def connect(cls, base_url: str, *, auth_token: str | None = None) -> "CognitiveClient":
        """Build an HTTP cognitive client for a running ``sb serve`` daemon."""

        return cls(http_base_url=base_url, http_auth_token=auth_token)

    def health(self) -> CognitiveHealth:
        """Return cognitive stack health without running a loop."""

        if self._http_base_url:
            return CognitiveHealth.model_validate(self._http_json("GET", "/sdk/cognitive/health"))

        try:
            stack = self._build_stack()
            raw = stack.health()
            return CognitiveHealth(
                enabled=bool(raw.get("config_enabled", False)),
                registered_layers=[str(item) for item in raw.get("registered_layers", [])],
                layer_health=dict(raw.get("layer_health", {})),
                layer_display_names=dict(raw.get("layer_display_names", {})),
                layer_source_status=dict(raw.get("layer_source_status", {})),
                layer_runtime_responsibilities=dict(raw.get("layer_runtime_responsibilities", {})),
                db_path=str(self._resolved_db_path()),
            )
        except Exception as exc:  # noqa: BLE001
            return CognitiveHealth(
                enabled=False,
                db_path=str(self._resolved_db_path()),
                error=str(exc),
            )

    def layers(self) -> list[CognitiveLayerSummary]:
        """List all known Antahkarana layers and registration state."""

        if self._http_base_url:
            raw = self._http_json("GET", "/sdk/cognitive/layers")
            return [CognitiveLayerSummary.model_validate(item) for item in raw.get("layers", [])]

        return [
            CognitiveLayerSummary.model_validate(item)
            for item in layer_summaries(self._build_stack())
        ]

    def layer_state(self, layer_id: str, *, limit: int = 10) -> CognitiveLayerState:
        """Return read-only state for one Antahkarana layer."""

        if self._http_base_url:
            query = urlencode({"limit": limit})
            raw = self._http_json("GET", f"/sdk/cognitive/layers/{layer_id}?{query}")
            return CognitiveLayerState.model_validate(raw)

        return CognitiveLayerState.model_validate(
            layer_state(self._build_stack(), layer_id, limit=limit)
        )

    def stack_state(self, *, limit: int = 10) -> CognitiveStackState:
        """Return read-only state for the full Antahkarana stack."""

        if self._http_base_url:
            query = urlencode({"limit": limit})
            raw = self._http_json("GET", f"/sdk/cognitive/state?{query}")
            return CognitiveStackState.model_validate(raw)

        return CognitiveStackState.model_validate(stack_state(self._build_stack(), limit=limit))

    def goals(self, *, limit: int = 20) -> dict[str, Any]:
        """Return read-only Sankalpa goal state."""

        if self._http_base_url:
            return self._http_json("GET", f"/sdk/cognitive/goals?{urlencode({'limit': limit})}")
        return self.layer_state("sankalpa", limit=limit).state

    def karma(self, *, limit: int = 20) -> dict[str, Any]:
        """Return read-only Karma ledger summaries."""

        if self._http_base_url:
            return self._http_json("GET", f"/sdk/cognitive/karma?{urlencode({'limit': limit})}")
        return self.layer_state("karma", limit=limit).state

    def chitta(self, *, limit: int = 20) -> dict[str, Any]:
        """Return read-only Chitta memory summaries."""

        if self._http_base_url:
            return self._http_json("GET", f"/sdk/cognitive/chitta?{urlencode({'limit': limit})}")
        return self.layer_state("chitta", limit=limit).state

    def identity(self, *, limit: int = 20) -> dict[str, Any]:
        """Return read-only Ahamkara identity state."""

        if self._http_base_url:
            return self._http_json("GET", f"/sdk/cognitive/identity?{urlencode({'limit': limit})}")
        return self.layer_state("ahamkara", limit=limit).state

    def functional_state(self, *, limit: int = 20) -> dict[str, Any]:
        """Return read-only Bhava functional-state summaries."""

        if self._http_base_url:
            return self._http_json(
                "GET",
                f"/sdk/cognitive/functional-state?{urlencode({'limit': limit})}",
            )
        return self.layer_state("bhava_monitor", limit=limit).state

    def process(
        self,
        request: CognitiveRunRequest | str,
        *,
        content: str | None = None,
        payload: dict[str, Any] | None = None,
        priority: float = 0.5,
        trace_id: str | None = None,
        include_trace: bool = True,
    ) -> CognitiveRunResult:
        """Run a query through the Antahkarana cognitive loop."""

        req = (
            request
            if isinstance(request, CognitiveRunRequest)
            else CognitiveRunRequest(
                query=request,
                content=content,
                payload=payload or {},
                priority=priority,
                trace_id=trace_id,
                include_trace=include_trace,
            )
        )
        if self._http_base_url:
            raw = self._http_json("POST", "/sdk/cognitive/process", req.model_dump(mode="json"))
            return CognitiveRunResult.model_validate(raw)

        stack = self._build_stack()
        from brain.antahkarana.loop import CognitiveLoop

        loop = CognitiveLoop(stack)
        run_payload = dict(req.payload)
        run_payload.setdefault("query", req.query)
        run_payload.setdefault("content", req.content or req.query)
        result = loop.process(
            run_payload,
            trace_id=req.trace_id,
            priority=req.priority,
        )
        trace_rows = stack.get_trace(result.trace_id) if req.include_trace else []
        return CognitiveRunResult(
            answer=result.answer,
            confidence=result.confidence,
            plan=result.plan,
            karma_id=result.karma_id,
            blocked=result.blocked,
            block_reason=result.block_reason,
            trace_id=result.trace_id,
            impression_count=len(result.impressions),
            impressions=[item.to_dict() for item in result.impressions],
            trace=trace_rows,
        )

    def trace(self, trace_id: str) -> CognitiveTrace:
        """Return persisted impulse/impression rows for a cognitive trace."""

        if self._http_base_url:
            raw = self._http_json("GET", f"/sdk/cognitive/traces/{trace_id}")
            return CognitiveTrace.model_validate(raw)

        return CognitiveTrace(trace_id=trace_id, rows=self._build_stack().get_trace(trace_id))

    def snapshot(self, *, trace_limit: int = 5) -> CognitiveSnapshot:
        """Return a compact cognitive state summary for SDK snapshots."""

        if self._http_base_url:
            query = urlencode({"trace_limit": trace_limit})
            raw = self._http_json("GET", f"/sdk/cognitive/snapshot?{query}")
            return CognitiveSnapshot.model_validate(raw)
        return CognitiveSnapshot(
            health=self.health(),
            recent_traces=self._recent_traces(limit=trace_limit),
        )

    def _build_stack(self):
        from brain.antahkarana.builder import build_stack

        return build_stack(
            self._resolved_db_path(),
            config=self._config,
            policy_catalog=self._policy_catalog,
            decision_store=self._decision_store,
            memory_store=self._memory_store,
            llm_provider=self._llm_provider,
        )

    def _resolved_db_path(self) -> Path:
        return self._db_path or resolve_antahkarana_db_path()

    def _recent_traces(self, *, limit: int) -> list[dict[str, Any]]:
        try:
            from brain.antahkarana.db import ensure_schema, get_connection

            db_path = str(self._resolved_db_path())
            ensure_schema(db_path)
            with get_connection(db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT trace_id,
                           COUNT(*) AS impulse_count,
                           MAX(created_at) AS last_seen_at
                    FROM antahkarana_impulses
                    WHERE trace_id IS NOT NULL AND trace_id != ''
                    GROUP BY trace_id
                    ORDER BY MAX(created_at) DESC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
            return [dict(row) for row in rows]
        except Exception:
            return []

    def _http_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self._http_base_url:
            raise SBConnectionError("CognitiveClient is not configured for HTTP mode.")
        body = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if self._http_auth_token:
            headers["Authorization"] = f"Bearer {self._http_auth_token}"
        request = Request(
            self._http_base_url + path,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise SBConnectionError(
                f"Cannot call SecondBrain cognitive endpoint {path}: {exc}",
                hint="Start `sb serve` or use SecondBrain.local().",
            ) from exc

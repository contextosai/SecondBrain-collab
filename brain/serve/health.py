"""Real ``/health`` probes — actually check downstream dependencies.

Default ``/health`` implementations return ``{"status": "ok"}`` regardless
of whether the daemon can reach Chroma, LanceDB, or the embedder. That
makes orchestration decisions (load-balancer rotation, auto-restart,
deploy-readiness) wrong.

This module returns a structured envelope::

    {
      "status": "ok" | "degraded" | "unhealthy",
      "host": "127.0.0.1",
      "checks": [
        {"name": "knowledge_db", "status": "ok", "critical": true,  "latency_ms": 4},
        {"name": "vault_dir",    "status": "ok", "critical": true,  "latency_ms": 1},
        {"name": "vector_backend_lancedb", "status": "ok", "critical": false, ...},
        {"name": "vector_backend_chroma",  "status": "ok", "critical": false, ...},
        {"name": "embedder",     "status": "ok", "critical": false, "latency_ms": 12, "detail": "bge-m3 reachable"},
      ]
    }

Status rules:
* All critical checks pass → 200 ``status=ok``
* Some non-critical check failing → 200 ``status=degraded`` (still routable)
* Any critical check failing → 503 ``status=unhealthy``

Backwards compatibility: legacy callers that poll ``response["status"] == "ok"``
keep working — ``ok`` is a strict subset of "all critical fine, no warnings".
``degraded`` is a new state that surfaces partial trouble without blocking.
"""  # noqa: E501

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class HealthCheck:
    name: str
    status: str  # "ok" | "fail" | "skip"
    critical: bool
    latency_ms: int
    detail: str = ""


# ── Individual probes ──────────────────────────────────────────────────────


def _check_knowledge_db(settings: Any) -> HealthCheck:
    t0 = time.monotonic()
    try:
        from brain.db.topology import StateDatabase, resolve_db_path
        from brain.state.db import get_connection

        db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
        with get_connection(db_path) as conn:
            conn.execute("SELECT 1").fetchone()
        return HealthCheck(
            name="knowledge_db",
            status="ok",
            critical=True,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=str(db_path),
        )
    except Exception as exc:
        return HealthCheck(
            name="knowledge_db",
            status="fail",
            critical=True,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"{type(exc).__name__}: {exc}",
        )


def _check_vault_dir(settings: Any) -> HealthCheck:
    t0 = time.monotonic()
    try:
        vault = Path(settings.paths.vault)
        if not vault.exists():
            return HealthCheck(
                name="vault_dir",
                status="fail",
                critical=True,
                latency_ms=int((time.monotonic() - t0) * 1000),
                detail=f"missing: {vault}",
            )
        # Spot-check readability
        next(vault.iterdir(), None)
        return HealthCheck(
            name="vault_dir",
            status="ok",
            critical=True,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=str(vault),
        )
    except Exception as exc:
        return HealthCheck(
            name="vault_dir",
            status="fail",
            critical=True,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"{type(exc).__name__}: {exc}",
        )


def _check_lancedb(settings: Any) -> HealthCheck:
    """Probe the configured vector backend (LanceDB by default).

    Its package is optional. Without it recall searches by keyword, so the service
    still answers, and a plain install is not unhealthy. If the user named a backend
    in the settings, its absence is reported as a failure that degrades the service.
    """
    t0 = time.monotonic()
    backend_name = (
        (getattr(getattr(settings, "retrieval", None), "vector_backend", None) or "lancedb")
        .strip()
        .lower()
    )
    try:
        from brain.memory.indexes.factory import is_backend_available

        available = bool(is_backend_available(backend_name))
        chosen = "vector_backend" in getattr(settings.retrieval, "model_fields_set", ())
        return HealthCheck(
            name=f"vector_backend_{backend_name}",
            status="ok" if available else "fail" if chosen else "skip",
            critical=False,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"backend={backend_name} available={available}",
        )
    except Exception as exc:
        return HealthCheck(
            name=f"vector_backend_{backend_name}",
            status="fail",
            critical=True,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"{type(exc).__name__}: {exc}",
        )


def _check_chroma_legacy() -> HealthCheck:
    """Non-critical: report whether legacy Chroma is importable. The
    Memory API v1 vault retrieval still uses Chroma directly today, but a
    Chroma outage degrades retrieval rather than failing the Memory API."""
    t0 = time.monotonic()
    try:
        from brain.memory.indexes.factory import is_backend_available

        available = bool(is_backend_available("chroma"))
        return HealthCheck(
            name="vector_backend_chroma",
            status="ok" if available else "skip",
            critical=False,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"available={available}",
        )
    except Exception as exc:
        return HealthCheck(
            name="vector_backend_chroma",
            status="fail",
            critical=False,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"{type(exc).__name__}: {exc}",
        )


def _check_embedder(settings: Any) -> HealthCheck:
    """Constructible-check on the embedding backend. Non-critical because
    a stale embedder can still serve cached corpus queries; missing
    embedder fails new ingest but not retrieval of indexed content."""
    t0 = time.monotonic()
    try:
        from brain.providers.embedding_factory import build_embedding_backend

        backend = build_embedding_backend(
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=list(settings.retrieval.embedding_fallback_models or []),
            hash_dim=256,
        )
        # Don't call .encode here — it may load a model and add seconds.
        # Constructibility plus model_name is enough for liveness.
        return HealthCheck(
            name="embedder",
            status="ok",
            critical=False,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=getattr(backend, "model_name", "unknown"),
        )
    except Exception as exc:
        return HealthCheck(
            name="embedder",
            status="fail",
            critical=False,
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"{type(exc).__name__}: {exc}",
        )


# ── Aggregator ──────────────────────────────────────────────────────────────


def run_health_checks(settings: Any) -> dict[str, Any]:
    """Run every probe and return the structured envelope.

    Order is fixed for predictable output. Each probe is independent and
    catches its own exceptions — one failure never aborts the others.
    """
    probes = (
        _check_knowledge_db,
        _check_vault_dir,
        _check_lancedb,
        _check_chroma_legacy,
        _check_embedder,
    )

    checks: list[HealthCheck] = []
    for probe in probes:
        try:
            checks.append(probe(settings) if probe is not _check_chroma_legacy else probe())
        except Exception as exc:  # pragma: no cover — defensive
            checks.append(
                HealthCheck(
                    name=probe.__name__.lstrip("_"),
                    status="fail",
                    critical=False,
                    latency_ms=0,
                    detail=f"probe exception: {type(exc).__name__}: {exc}",
                )
            )

    critical_failed = any(c.critical and c.status == "fail" for c in checks)
    any_failed = any(c.status == "fail" for c in checks)

    if critical_failed:
        status = "unhealthy"
    elif any_failed:
        status = "degraded"
    else:
        status = "ok"

    return {
        "status": status,
        "host": "127.0.0.1",
        "checks": [
            {
                "name": c.name,
                "status": c.status,
                "critical": c.critical,
                "latency_ms": c.latency_ms,
                "detail": c.detail,
            }
            for c in checks
        ],
    }


def health_status_code(payload: dict[str, Any]) -> int:
    """Map a health envelope to an HTTP status code.

    * ``ok`` / ``degraded`` → 200 (routable)
    * ``unhealthy`` → 503 (orchestrator should rotate / not serve traffic)
    """
    return 503 if payload.get("status") == "unhealthy" else 200

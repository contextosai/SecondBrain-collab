"""OpenTelemetry-based tracing for SecondBrain.

The legacy span() context manager is preserved unchanged for backward compatibility.

New surface:
  init_tracing()  — call once at startup to register a real OTEL TracerProvider
  get_tracer()    — returns a tracer backed by the active provider (no-op if OTEL
                    is not installed or tracing is disabled)

Environment variables:
  PHOENIX_COLLECTOR_ENDPOINT  OTLP HTTP endpoint (default: http://localhost:6006/v1/traces)
  PHOENIX_PROJECT_NAME        Project / service name (default: secondbrain)
  SB_TRACING_DEV_MODE         "true" → SimpleSpanProcessor (immediate export, good for dev)
  SB_TRACING_ENABLED          "false" → skip OTEL initialisation entirely
"""

from __future__ import annotations

import json
import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4

from brain.contracts.paths import runtime_contract_path

if TYPE_CHECKING:
    from brain.state import EventLog

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional runtime observability validation (opt-in via init_obs_validation)
# ---------------------------------------------------------------------------

_OBS_EVENT_LOG: "EventLog | None" = None
_OBS_SCHEMA: dict | None = None

_DEFAULT_OBS_SCHEMA_PATH = runtime_contract_path("observability.v1.schema.json")

_DEFAULT_ENDPOINT = "http://localhost:6006/v1/traces"
_DEFAULT_PROJECT = "secondbrain"

# ---------------------------------------------------------------------------
# Legacy shim — unchanged API, backward-compatible
# ---------------------------------------------------------------------------


@dataclass
class Span:
    trace_id: str
    span_id: str
    name: str
    started_at: float
    ended_at: float | None = None

    @property
    def duration_ms(self) -> int:
        if self.ended_at is None:
            return 0
        return int((self.ended_at - self.started_at) * 1000)


def init_obs_validation(
    event_log: "EventLog",
    contracts_dir: Path | None = None,
) -> None:
    """Enable runtime observability envelope validation. Call once at startup.

    Loads the observability.v1.schema.json from *contracts_dir* (or the
    default repo-relative path) and stores it for use by span().
    """
    global _OBS_EVENT_LOG, _OBS_SCHEMA
    _OBS_EVENT_LOG = event_log
    schema_path = (
        Path(contracts_dir) / "observability.v1.schema.json"
        if contracts_dir is not None
        else _DEFAULT_OBS_SCHEMA_PATH
    )
    try:
        _OBS_SCHEMA = json.loads(schema_path.read_text(encoding="utf-8"))
        logger.debug("Observability schema loaded from %s", schema_path)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not load observability schema from %s: %s", schema_path, exc)
        _OBS_SCHEMA = None


def _validate_span_envelope(sp: "Span") -> None:
    """Validate a minimal observability envelope built from span data.

    On schema violation, logs to _OBS_EVENT_LOG with event_type='schema.violation'.
    Never raises — tracing must not crash the caller.
    """
    if _OBS_EVENT_LOG is None or _OBS_SCHEMA is None:
        return
    envelope = {
        "request_id": sp.trace_id,
        "events": [sp.name],
        "trace_id": sp.trace_id,
        "artifact_ids": [sp.span_id],
        "metrics": {"latency_ms": sp.duration_ms},
    }
    try:
        import jsonschema  # type: ignore[import-untyped]

        jsonschema.validate(envelope, _OBS_SCHEMA)
    except Exception as exc:  # noqa: BLE001
        try:
            _OBS_EVENT_LOG.log_event(
                event_type="schema.violation",
                actor="obs.tracing",
                inputs={"span_name": sp.name, "span_id": sp.span_id},
                outputs={"error": str(exc)},
                status="failed",
            )
        except Exception:  # noqa: BLE001
            logger.debug("Failed to log schema violation for span %s", sp.name)


@contextmanager
def span(name: str, trace_id: str | None = None) -> Iterator[Span]:
    sp = Span(
        trace_id=trace_id or uuid4().hex,
        span_id=uuid4().hex[:16],
        name=name,
        started_at=time.perf_counter(),
    )
    try:
        yield sp
    finally:
        sp.ended_at = time.perf_counter()
        if _OBS_EVENT_LOG is not None and _OBS_SCHEMA is not None:
            _validate_span_envelope(sp)


# ---------------------------------------------------------------------------
# Real OTEL initialisation
# ---------------------------------------------------------------------------


def init_tracing(
    *,
    project_name: str | None = None,
    endpoint: str | None = None,
    dev_mode: bool | None = None,
) -> Any:
    """Initialise the global OTEL TracerProvider and return it.

    Safe to call multiple times — if a non-default provider is already
    registered the call is a no-op and returns the existing provider.

    Returns a _NoopProvider sentinel when OTEL packages are absent or
    SB_TRACING_ENABLED=false.
    """
    enabled = os.getenv("SB_TRACING_ENABLED", "true").lower() not in ("false", "0", "no")
    if not enabled:
        logger.debug("SB_TRACING_ENABLED=false — OTEL tracing disabled")
        return _NoopProvider()

    try:
        from opentelemetry import trace as otel_trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
    except ImportError:
        logger.warning(
            "opentelemetry-sdk or opentelemetry-exporter-otlp-proto-http not installed — "
            "OTEL tracing disabled. Install with: pip install opentelemetry-sdk "
            "opentelemetry-exporter-otlp-proto-http"
        )
        return _NoopProvider()

    # Avoid double-init: if a real provider is already registered, keep it.
    current = otel_trace.get_tracer_provider()
    if not _is_noop_provider(current):
        logger.debug("OTEL TracerProvider already registered — skipping re-init")
        return current

    resolved_project = project_name or os.getenv("PHOENIX_PROJECT_NAME", _DEFAULT_PROJECT)
    resolved_endpoint = endpoint or os.getenv("PHOENIX_COLLECTOR_ENDPOINT", _DEFAULT_ENDPOINT)

    env_dev = os.getenv("SB_TRACING_DEV_MODE", "").lower() in ("true", "1", "yes")
    use_simple = dev_mode if dev_mode is not None else env_dev

    resource = Resource.create({"service.name": resolved_project})
    provider = TracerProvider(resource=resource)

    exporter = OTLPSpanExporter(endpoint=resolved_endpoint)
    processor_cls = SimpleSpanProcessor if use_simple else BatchSpanProcessor
    provider.add_span_processor(processor_cls(exporter))

    otel_trace.set_tracer_provider(provider)
    logger.info(
        "OTEL tracing initialised — project=%s endpoint=%s mode=%s",
        resolved_project,
        resolved_endpoint,
        "simple" if use_simple else "batch",
    )
    return provider


def get_tracer(name: str = "secondbrain") -> Any:
    """Return the active OTEL tracer, or a no-op tracer if OTEL is unavailable."""
    try:
        from opentelemetry import trace as otel_trace

        return otel_trace.get_tracer(name)
    except ImportError:
        return _NoopTracer()


# ---------------------------------------------------------------------------
# No-op stubs — used when OTEL is not installed or tracing is disabled
# ---------------------------------------------------------------------------


class _NoopSpan:
    """Silent span that accepts all attribute calls without raising."""

    def set_attribute(self, key: str, value: object) -> None:
        pass

    def set_status(self, *args: Any, **kwargs: Any) -> None:
        pass

    def record_exception(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> "_NoopSpan":
        return self

    def __exit__(self, *args: Any) -> None:
        pass


class _NoopTracer:
    def start_as_current_span(self, name: str, **kwargs: Any) -> _NoopSpan:
        return _NoopSpan()


class _NoopProvider:
    pass


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _is_noop_provider(provider: Any) -> bool:
    """Return True if *provider* is the SDK's default no-op ProxyTracerProvider."""
    type_name = type(provider).__name__
    return type_name in ("ProxyTracerProvider", "NoOpTracerProvider", "_NoopProvider")

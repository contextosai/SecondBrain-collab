"""Bridge that registers Dify apps as ToolSpecs in the kernel ToolRegistry."""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolReturnSchema, ToolSpec
from brain.kernel.tooling.registry import ToolRegistry
from brain.state.event_log import EventLog

from .client import DifyClient, DifyConfigError, _app_env_suffix
from .contracts import DifyAppSpec, DifyAppType

logger = logging.getLogger(__name__)


def _is_dify_enabled() -> bool:
    return os.environ.get("SB_DIFY_ENABLED", "").lower() in {"1", "true", "yes"}


def _safety_for_app(spec: DifyAppSpec) -> SafetyClass:
    if spec.side_effectful or spec.requires_approval:
        return SafetyClass.DESTRUCTIVE
    return SafetyClass.NETWORK


def _has_config_for_app(spec: DifyAppSpec) -> bool:
    if not _is_dify_enabled():
        return False
    if spec.app_id.strip().lower() in {"", "default"}:
        return bool(os.environ.get("SB_DIFY_BASE_URL") and os.environ.get("SB_DIFY_API_KEY"))

    suffix = _app_env_suffix(spec.app_id)
    scoped_api_key = os.environ.get(f"SB_DIFY_APP_{suffix}_API_KEY")
    scoped_base_url = os.environ.get(f"SB_DIFY_APP_{suffix}_BASE_URL")
    return bool(scoped_api_key and (scoped_base_url or os.environ.get("SB_DIFY_BASE_URL")))


def starter_app_specs() -> list[DifyAppSpec]:
    return [
        DifyAppSpec(
            app_id="doc_extract",
            app_name="Document Extract",
            description="Extract structured data from a document using a specialized Dify workflow.",  # noqa: E501
            app_type=DifyAppType.WORKFLOW,
            input_schema={
                "type": "object",
                "properties": {
                    "document_text": {"type": "string"},
                    "schema_name": {"type": "string"},
                },
                "required": ["document_text"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "answer": {"type": "string"},
                    "outputs": {"type": "object"},
                },
            },
            timeout_seconds=60,
            max_retries=2,
            tags=["starter", "workflow", "documents"],
        ),
        DifyAppSpec(
            app_id="qa_assistant",
            app_name="QA Assistant",
            description="Answer questions against a governed Dify knowledge assistant.",
            app_type=DifyAppType.CHAT,
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "context": {"type": "object"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "answer": {"type": "string"},
                    "conversation_id": {"type": "string"},
                    "message_id": {"type": "string"},
                },
            },
            timeout_seconds=60,
            max_retries=2,
            tags=["starter", "chat", "qa"],
        ),
    ]


def dify_status_snapshot(*, client: DifyClient | None = None) -> dict[str, Any]:
    enabled = _is_dify_enabled()
    base_url = os.environ.get("SB_DIFY_BASE_URL", "")
    auth_configured = bool(os.environ.get("SB_DIFY_API_KEY"))
    reachable = False
    message: str

    if not enabled:
        message = "Dify integration is disabled. Set SB_DIFY_ENABLED=true to enable it."
    elif not base_url or not auth_configured:
        message = (
            "Dify is enabled but missing configuration. Set SB_DIFY_BASE_URL and SB_DIFY_API_KEY."
        )
    else:
        try:
            reachable = (client or DifyClient()).health_check()
        except DifyConfigError as exc:
            message = str(exc)
        else:
            if reachable:
                message = "Dify API is reachable."
            else:
                message = (
                    "Dify is enabled but unreachable. Check SB_DIFY_BASE_URL, SB_DIFY_API_KEY, "
                    "and that the Dify API is running."
                )

    return {
        "enabled": enabled,
        "base_url": base_url,
        "auth_configured": auth_configured,
        "health_reachable": reachable,
        "mode": "http" if enabled else "disabled",
        "message": message,
    }


class DifyRegistryBridge:
    """Registers Dify app specs as governed ToolSpecs."""

    def __init__(
        self,
        registry: ToolRegistry,
        event_log: EventLog | None = None,
        client: DifyClient | None = None,
    ) -> None:
        self._registry = registry
        self._event_log = event_log
        self._client = client or DifyClient()
        self._registered: dict[str, DifyAppSpec] = {}

    def register_app(self, spec: DifyAppSpec) -> None:
        safety = _safety_for_app(spec)
        tool_spec = ToolSpec(
            tool_id=spec.tool_id,
            name=spec.app_name,
            description=spec.description,
            safety_class=safety,
            idempotent=not spec.side_effectful,
            args_schema=[
                ToolArgSchema(
                    name="query",
                    type="string",
                    required=False,
                    description="Query or message to send to the Dify app.",
                ),
                ToolArgSchema(
                    name="inputs",
                    type="object",
                    required=False,
                    description="Structured inputs for workflow apps.",
                ),
                ToolArgSchema(
                    name="conversation_id",
                    type="string",
                    required=False,
                    description="Optional conversation handle for chat apps.",
                ),
            ],
            returns_schema=ToolReturnSchema(
                type="object",
                description="Normalized Dify app execution result.",
            ),
            emit_trace=True,
            emit_metric=True,
            max_retries=spec.max_retries,
            timeout_ms=spec.timeout_seconds * 1000,
            metadata={
                "adapter_kind": "dify",
                "workflow_or_app": spec.app_name,
                "app_name": spec.app_name,
                "app_id": spec.app_id,
                "side_effect_level": "side_effectful" if spec.side_effectful else "external_fetch",
                "approval_required": spec.requires_approval,
                "transport_mode": "http",
                "starter_spec": True,
                "input_schema": spec.input_schema,
                "output_schema": spec.output_schema,
            },
        )

        fn = self._make_callable(spec)
        self._registry.register(tool_spec, fn, check_fn=lambda: _has_config_for_app(spec))
        self._registered[spec.app_id] = spec
        logger.debug("Dify: registered app %s as tool %s", spec.app_id, spec.tool_id)

    def register_all(self, specs: list[DifyAppSpec] | None = None) -> None:
        for spec in specs or starter_app_specs():
            self.register_app(spec)

    def list_registered(self) -> list[DifyAppSpec]:
        return list(self._registered.values())

    def _make_callable(self, spec: DifyAppSpec):
        client = self._client
        event_log = self._event_log

        def _invoke(
            query: str = "",
            inputs: dict[str, Any] | None = None,
            conversation_id: str | None = None,
            session_id: str | None = None,
            trace_id: str | None = None,
            **kwargs: Any,
        ) -> dict[str, Any]:
            t0 = time.monotonic()
            result = client.invoke(
                spec,
                query=query,
                inputs=inputs or {},
                conversation_id=conversation_id,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            if event_log is not None:
                event_log.log_event(
                    event_type="dify.app.invoked",
                    actor="agent",
                    session_id=session_id,
                    inputs={"app_id": spec.app_id, "app_type": spec.app_type.value, "query": query},
                    outputs={
                        "success": result.success,
                        "answer_len": len(result.answer),
                        "error": result.error_message if not result.success else None,
                    },
                    status="completed" if result.success else "failed",
                    latency_ms=latency_ms,
                    trace_id=trace_id,
                    metadata={
                        "tool_name": spec.tool_id,
                        "adapter_kind": "dify",
                        "app_name": spec.app_name,
                        "app_id": spec.app_id,
                        "side_effect_level": "side_effectful"
                        if spec.side_effectful
                        else "external_fetch",
                        "approval_required": spec.requires_approval,
                        "approval_outcome": "prechecked_by_tool_executor",
                        "request_id": trace_id or "",
                        "transport_mode": "http",
                        "retry_count": spec.max_retries,
                        "result_status": "success" if result.success else "failed",
                    },
                )

            if not result.success:
                raise RuntimeError(f"Dify app {spec.app_id!r} failed: {result.error_message}")
            return result.to_tool_data()

        _invoke.__name__ = f"dify_{spec.app_id}"
        return _invoke

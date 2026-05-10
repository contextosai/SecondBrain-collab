"""Shared service construction and helper functions for sb serve."""

from __future__ import annotations

import json
import os
import shlex
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from brain.background_sessions.runtime import BackgroundSessionSupervisor
from brain.agent_runtime.policy import PermissionPolicy
from brain.config import get_settings
from brain.integrations import IntegrationService, IntegrationStore
from brain.memory import MemoryStore
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.providers.provider_registry import get_provider_spec
from brain.providers.setup_hints import provider_requirement_status
from brain.retrieve import HybridRetriever
from brain.state import EventLog, FileHashStore, VectorStore, assert_split_ready, run_migrations
from brain.db.topology import StateDatabase, resolve_db_path
from brain.ui_schema import CLI_SCHEMA_PATH, generate_cli_schema, load_cli_schema


@dataclass(slots=True)
class ServeServices:
    settings: Any
    event_log: EventLog
    trace_store: DecisionTraceStore
    observation_store: RuntimeObservationStore
    approval_policy: PermissionPolicy
    schema_payload: dict[str, Any]
    command_nodes: dict[tuple[str, ...], dict[str, Any]]
    enforce_approvals: bool
    session_supervisor: BackgroundSessionSupervisor | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def init_settings():
    settings = get_settings()
    settings.paths.state_dir.mkdir(parents=True, exist_ok=True)
    assert_split_ready(settings.paths.state_dir)
    run_migrations(settings.paths.db_path)
    return settings


def build_services(*, enforce_approvals: bool) -> ServeServices:
    settings = init_settings()
    event_log = EventLog(settings.paths.db_path)
    schema_payload = load_schema()
    services = ServeServices(
        settings=settings,
        event_log=event_log,
        trace_store=DecisionTraceStore(settings.paths.db_path),
        observation_store=RuntimeObservationStore(settings.paths.db_path),
        approval_policy=PermissionPolicy(settings.paths.db_path, approval_mode="safe"),
        schema_payload=schema_payload,
        command_nodes=command_nodes_by_path(schema_payload),
        enforce_approvals=enforce_approvals,
    )
    services.session_supervisor = BackgroundSessionSupervisor(
        services=services,
        enabled=True,
        interval_seconds=int(os.environ.get("SB_SERVE_BACKGROUND_SESSIONS_INTERVAL_S", "10")),
        max_concurrency=int(os.environ.get("SB_SERVE_BACKGROUND_SESSIONS_MAX_CONCURRENCY", "2")),
    )
    return services


def vector_store(settings) -> VectorStore:
    return VectorStore(
        settings.paths.chroma_dir,
        model_name=settings.retrieval.embedding_model,
        fallback_model_names=settings.retrieval.embedding_fallback_models,
    )


def retriever(settings) -> HybridRetriever:
    return HybridRetriever(vector_store(settings), settings.paths.vault)


def file_hash_store(settings) -> FileHashStore:
    return FileHashStore(settings.paths.db_path)


def memory_store(settings, *, event_log: EventLog) -> MemoryStore | None:
    if not settings.memory.enabled:
        return None
    return MemoryStore(
        settings.paths.db_path,
        event_log=event_log,
        semantic_index=None,
    )


def runtime_db(settings) -> Path:
    return resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)


def knowledge_db(settings) -> Path:
    return resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)


def integration_store(settings) -> IntegrationStore:
    return IntegrationStore(runtime_db(settings))


def integration_service(
    settings,
    *,
    event_log: EventLog,
    dry_run: bool,
) -> IntegrationService:
    return IntegrationService(
        settings=settings,
        event_log=event_log,
        file_hash_store=file_hash_store(settings),
        store=integration_store(settings),
        vector_store=None if dry_run else vector_store(settings),
    )


def load_schema() -> dict[str, Any]:
    if CLI_SCHEMA_PATH.exists():
        return load_cli_schema(CLI_SCHEMA_PATH)
    return generate_cli_schema()


def command_nodes_by_path(schema: dict[str, Any]) -> dict[tuple[str, ...], dict[str, Any]]:
    nodes: dict[tuple[str, ...], dict[str, Any]] = {}
    for row in schema.get("commands", []):
        if not isinstance(row, dict):
            continue
        path = row.get("path")
        if not isinstance(path, list) or not path:
            continue
        tail = tuple(str(token) for token in path[1:])
        nodes[tail] = row
    return nodes


def normalize_argv(run) -> list[str]:
    if run.argv and run.command:
        raise HTTPException(status_code=400, detail="Provide either argv or command, not both.")
    if run.argv:
        argv = [str(item).strip() for item in run.argv if str(item).strip()]
    elif run.command:
        try:
            argv = [part for part in shlex.split(run.command) if part.strip()]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid command string: {exc}") from exc
    else:
        raise HTTPException(status_code=400, detail="Missing command input (argv or command).")

    if argv and argv[0] == "sb":
        argv = argv[1:]
    if not argv:
        raise HTTPException(
            status_code=400, detail="Command must include at least one sb argument."
        )
    return argv


def resolve_command_effect(
    argv: list[str],
    schema: dict[str, Any],
) -> tuple[str, str]:
    nodes = command_nodes_by_path(schema)
    current: list[str] = []
    matched: dict[str, Any] | None = nodes.get(tuple())
    for token in argv:
        if token.startswith("-"):
            continue
        candidate = tuple([*current, token])
        if candidate not in nodes:
            break
        current.append(token)
        matched = nodes[candidate]

    if matched is None:
        return "side_effecting", "sb"
    return str(matched.get("effect", "side_effecting")), str(matched.get("path_str", "sb"))


def assert_cli_approval(
    services: ServeServices,
    run,
    argv: list[str],
    cwd: str,
    effect: str,
    payload_builder,
) -> None:
    if not services.enforce_approvals or effect == "read_only":
        return

    payload = payload_builder(argv, cwd)
    required_pattern = str(payload.get("pattern", ""))
    if run.approval_request_id:
        request_row = services.approval_policy.get_request(run.approval_request_id)
        if request_row is None:
            raise HTTPException(status_code=404, detail="Approval request not found.")
        if str(request_row.get("status", "")) != "approved":
            raise HTTPException(status_code=409, detail="Approval request is not approved.")
        request_payload = request_row.get("payload", {})
        if str(request_payload.get("pattern", "")) != required_pattern:
            raise HTTPException(status_code=409, detail="Approval request does not match command.")
        return

    request_id = services.approval_policy.create_approval_request(
        session_id=run.session_id,
        agent_id="serve",
        tool_name="cli_run",
        person_id=run.person_id,
        payload=payload,
    )
    raise HTTPException(
        status_code=409,
        detail={
            "status": "approval_required",
            "approval_request_id": request_id,
            "effect": effect,
            "command": payload.get("display", ""),
        },
    )


def resolve_model(provider: str, model: str | None) -> str:
    if model:
        return model
    spec = get_provider_spec(provider)
    if spec is None:
        return "local-echo"
    if spec.model_env and os.environ.get(spec.model_env):
        return os.environ[spec.model_env]
    return spec.default_model or "local-echo"


def provider_ready(provider: str) -> bool:
    ready, _detail = provider_requirement_status(provider)
    return ready


def agent_profiles_payload(settings) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, profile in sorted(settings.agents.profiles.items()):
        rows.append(
            {
                "name": name,
                "description": str(getattr(profile, "description", "") or ""),
                "web_mode": str(getattr(profile, "web_mode", "auto") or "auto"),
                "think_level": str(getattr(profile, "think_level", "off") or "off"),
                "top_k": int(getattr(profile, "top_k", settings.retrieval.top_k) or 0),
                "max_steps": int(getattr(profile, "max_steps", 0) or 0),
                "timeout_s": int(getattr(profile, "timeout_s", 0) or 0),
                "tool_sets": list(getattr(profile, "tool_sets", ()) or ()),
                "lane": str(getattr(profile, "lane", "") or ""),
                "is_default": name == settings.agents.default_profile,
            }
        )
    return rows


def dumps_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=True)

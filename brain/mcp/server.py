"""Stdio MCP server exposing SecondBrain's local brain capabilities.

Run with:

    python -m brain.mcp.server

The server intentionally uses the lightweight JSON-RPC helpers already in
``brain.mcp.protocol`` instead of adding a second MCP framework dependency.
Messages are newline-delimited JSON-RPC payloads, matching the local stdio
transport in ``brain.adapters.mcp.transports``.
"""

from __future__ import annotations

import dataclasses
import json
import re
import sys
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any

from brain.mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    MCP_JSONRPC_VERSION,
    MCP_PROTOCOL_VERSION,
    build_initialize_result,
    build_server_info,
    jsonrpc_error,
    jsonrpc_success,
    normalize_protocol_version,
    protocol_versions_match,
    supported_protocol_error,
)


_ToolHandler = Callable[[dict[str, Any]], dict[str, Any]]

_LABELED_EXTRACTION_RE = re.compile(
    r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?(?:\*\*)?"
    r"(?P<label>decision|resolved|resolution|action(?:\s+item)?|todo|follow[- ]?up|"
    r"open\s+question|question|q)"
    r"(?:\s*\[[^\]]+\])?(?:\*\*)?\s*:?\s*(?P<body>.+?)\s*$",
    re.IGNORECASE,
)
_MENTION_RE = re.compile(r"@([A-Za-z][A-Za-z0-9_.-]*)")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "sb_ask",
        "title": "Ask SecondBrain",
        "description": "Answer a question from SecondBrain's local context and memory.",
        "inputSchema": {
            "type": "object",
            "required": ["question"],
            "properties": {
                "question": {"type": "string", "description": "Question to answer."},
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 12,
                    "description": "Maximum context items to retrieve.",
                },
                "provider": {
                    "type": ["string", "null"],
                    "description": "Optional synthesis provider override.",
                },
                "model": {
                    "type": ["string", "null"],
                    "description": "Optional synthesis model override.",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "sb_ingest",
        "title": "Ingest Into SecondBrain",
        "description": "Ingest a file path or inline text into SecondBrain.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": ["string", "null"],
                    "description": "File or directory path to ingest, or a source label for text.",
                },
                "text": {
                    "type": ["string", "null"],
                    "description": "Inline text to capture and route through the ingest pipeline.",
                },
                "recursive": {
                    "type": "boolean",
                    "default": True,
                    "description": "Recurse into directories when ingesting a path.",
                },
                "force": {
                    "type": "boolean",
                    "default": False,
                    "description": "Re-index unchanged files when ingesting a path.",
                },
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "sb_pack",
        "title": "Build Context Pack",
        "description": "Build a SecondBrain ContextPack for an intent or task.",
        "inputSchema": {
            "type": "object",
            "required": ["intent"],
            "properties": {
                "intent": {"type": "string", "description": "Task or question intent."},
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 12,
                    "description": "Maximum context items to retrieve.",
                },
                "persist": {
                    "type": "boolean",
                    "default": False,
                    "description": "Persist the context pack artifact under state/context_packs.",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "sb_open_loops",
        "title": "List Open Loops",
        "description": "List TODO and OPENLOOP markers plus distilled open-loop artifacts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 500,
                    "default": 100,
                    "description": "Maximum markdown markers to scan.",
                }
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "sb_decision_extract",
        "title": "Extract Decisions",
        "description": "Extract decisions, actions, and open questions from supplied content.",
        "inputSchema": {
            "type": "object",
            "required": ["content"],
            "properties": {
                "content": {
                    "type": "string",
                    "description": "Meeting notes, transcript text, or markdown content.",
                }
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "sb_grounded_answer",
        "title": "Grounded Answer",
        "description": "Run the grounded reasoning harness for a question.",
        "inputSchema": {
            "type": "object",
            "required": ["question"],
            "properties": {
                "question": {"type": "string", "description": "Question to answer."},
                "corpus_id": {
                    "type": "string",
                    "default": "default",
                    "description": "Grounded-reasoning corpus identifier.",
                },
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 5,
                    "description": "Chunks per retrieval step.",
                },
                "max_steps": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 30,
                    "default": 10,
                    "description": "Maximum reasoning steps.",
                },
                "provider": {"type": ["string", "null"], "description": "Optional provider."},
                "model": {"type": ["string", "null"], "description": "Optional model."},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "sb_recall",
        "title": "Recall From SecondBrain",
        "description": "Recall relevant vault and memory entries for a topic.",
        "inputSchema": {
            "type": "object",
            "required": ["topic"],
            "properties": {
                "topic": {"type": "string", "description": "Topic to retrieve."},
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 8,
                    "description": "Maximum vault and memory results per source.",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "sb_meeting_extract",
        "title": "Extract Meeting Output",
        "description": "Run the MeetingCopilotAgent extraction pipeline on transcript text.",
        "inputSchema": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string", "description": "Transcript or meeting notes."},
                "title": {
                    "type": ["string", "null"],
                    "description": "Optional meeting title.",
                },
                "participants": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Optional participant names.",
                },
                "date_hint": {
                    "type": ["string", "null"],
                    "description": "Optional ISO date hint.",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False},
    },
]


def _require_text(arguments: dict[str, Any], key: str) -> str:
    value = str(arguments.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} is required")
    return value


def _optional_text(arguments: dict[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _bounded_int(raw: Any, *, default: int, minimum: int, maximum: int, name: str) -> int:
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    return max(minimum, min(value, maximum))


def _bool_arg(arguments: dict[str, Any], key: str, *, default: bool) -> bool:
    value = arguments.get(key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if dataclasses.is_dataclass(value):
        return _jsonable(dataclasses.asdict(value))
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if hasattr(value, "to_dict"):
        return _jsonable(value.to_dict())
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return str(value)


def _payload_text(payload: dict[str, Any]) -> str:
    text = payload.get("text")
    if isinstance(text, str):
        return text
    return json.dumps(_jsonable(payload), indent=2, ensure_ascii=True)


def _text_result(payload: dict[str, Any]) -> dict[str, Any]:
    structured = _jsonable(payload)
    return {
        "content": [{"type": "text", "text": _payload_text(structured)}],
        "structuredContent": structured,
        "isError": bool(structured.get("error")),
    }


def _context_pack_service(token_budget: int = 1200):
    from brain.cli._factory import get_event_log, get_retriever
    from brain.config import get_settings
    from brain.context_packs import ContextPackService

    settings = get_settings()
    return ContextPackService(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
        vault_path=settings.paths.vault,
        retriever=get_retriever(),
        event_log=get_event_log(),
        token_budget=token_budget,
    )


def _handle_sb_ask(arguments: dict[str, Any]) -> dict[str, Any]:
    question = _require_text(arguments, "question")
    top_k = _bounded_int(arguments.get("top_k"), default=12, minimum=1, maximum=50, name="top_k")
    provider = _optional_text(arguments, "provider")
    model = _optional_text(arguments, "model")

    try:
        from brain.cli._factory import get_event_log
        from brain.config import get_settings
        from brain.data_agent import DataAgent

        settings = get_settings()
        result = DataAgent(
            settings=settings,
            event_log=get_event_log(),
            provider_name=provider,
            model=model,
            top_k=top_k,
            token_budget=3600,
        ).answer(question)
        payload = result.to_dict()
        payload["text"] = result.answer
        return payload
    except Exception as exc:
        pack = _handle_sb_pack({"intent": question, "top_k": top_k, "persist": False})
        answer = (
            "DataAgent synthesis was unavailable, so SecondBrain returned a context pack "
            f"instead. Error: {exc}"
        )
        return {
            "question": question,
            "answer": answer,
            "context_pack": pack.get("context_pack"),
            "error": str(exc),
            "text": answer,
        }


def _handle_sb_ingest(arguments: dict[str, Any]) -> dict[str, Any]:
    source_path = _optional_text(arguments, "path")
    inline_text = _optional_text(arguments, "text")
    recursive = _bool_arg(arguments, "recursive", default=True)
    force = _bool_arg(arguments, "force", default=False)

    from brain.cli._factory import (
        get_capture_store,
        get_event_log,
        get_file_hash_store,
        get_vector_store,
    )
    from brain.config import get_settings

    settings = get_settings()
    if inline_text:
        from brain.ingest.adapters.cli_text import capture_from_text
        from brain.ingest.models import UserIntent
        from brain.ingest.pipeline import process_capture

        title = Path(source_path).stem if source_path else "MCP capture"
        capture = capture_from_text(inline_text, title=title, intent=UserIntent.NOTE)
        if source_path:
            capture.source_ref = source_path
        result = process_capture(
            capture,
            capture_store=get_capture_store(),
            vault_root=settings.paths.vault,
            event_log=get_event_log(),
            vector_store=get_vector_store(),
            entity_registry_path=settings.capture.entity_registry_path,
        )
        payload = _jsonable(result)
        return {
            "mode": "capture_text",
            "capture_id": payload.get("capture_id"),
            "status": payload.get("status"),
            "vault_path": payload.get("vault_path"),
            "related_vault_paths": payload.get("related_vault_paths", []),
            "error": payload.get("error"),
            "text": json.dumps(payload, indent=2, ensure_ascii=True),
        }

    if not source_path:
        raise ValueError("path or text is required")

    from brain.ingest import IngestOptions, IngestService

    service = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
    options = IngestOptions(
        supported_extensions=tuple(settings.ingest.supported_extensions),
        recursive=recursive,
        skip_hidden=settings.ingest.skip_hidden,
        incremental=settings.ingest.incremental,
        force=force,
        max_chunk_size=settings.chunking.max_chunk_size,
        overlap=settings.chunking.overlap,
        continue_on_error=True,
    )
    summary = service.ingest_path(Path(source_path), options)
    payload = _jsonable(summary)
    return {
        "mode": "ingest_path",
        "path": source_path,
        "summary": payload,
        "text": json.dumps(payload, indent=2, ensure_ascii=True),
    }


def _handle_sb_pack(arguments: dict[str, Any]) -> dict[str, Any]:
    intent = _require_text(arguments, "intent")
    top_k = _bounded_int(arguments.get("top_k"), default=12, minimum=1, maximum=50, name="top_k")
    persist = _bool_arg(arguments, "persist", default=False)
    pack = _context_pack_service().build(intent, top_k=top_k, persist=persist)
    payload = _jsonable(pack)
    summary = {
        "pack_id": payload.get("pack_id"),
        "intent": payload.get("intent"),
        "strategy": payload.get("pack_strategy"),
        "facts": len(payload.get("relevant_facts") or []),
        "decisions": len(payload.get("prior_decisions") or []),
        "open_loops": len(payload.get("open_loops") or []),
    }
    return {
        "summary": summary,
        "context_pack": payload,
        "text": json.dumps(summary, indent=2, ensure_ascii=True),
    }


def _handle_sb_open_loops(arguments: dict[str, Any]) -> dict[str, Any]:
    limit = _bounded_int(arguments.get("limit"), default=100, minimum=1, maximum=500, name="limit")

    from brain.cli._factory import get_artifact_store
    from brain.config import get_settings
    from brain.open_loops import scan_open_loops

    settings = get_settings()
    markers = scan_open_loops(vault_path=settings.paths.vault, limit=limit)
    todos = [item for item in markers if item.get("kind") == "TODO"]
    openloops = [item for item in markers if item.get("kind") == "OPENLOOP"]
    distilled: list[Any] = []
    try:
        distilled = get_artifact_store().list_open_loops(limit=limit)
    except Exception:
        distilled = []
    payload = {
        "todo_count": len(todos),
        "open_loop_count": len(openloops),
        "distilled_open_loop_count": len(distilled),
        "todos": todos,
        "open_loops": openloops,
        "distilled_open_loops": _jsonable(distilled),
    }
    payload["text"] = (
        f"{payload['todo_count']} TODOs, {payload['open_loop_count']} OPENLOOP markers, "
        f"{payload['distilled_open_loop_count']} distilled open loops."
    )
    return payload


def _handle_sb_decision_extract(arguments: dict[str, Any]) -> dict[str, Any]:
    content = _require_text(arguments, "content")

    from brain.decisions.meeting import MeetingNotesExtractor

    extraction = MeetingNotesExtractor().extract(content)
    decisions = _jsonable(extraction.decisions)
    actions = _jsonable(extraction.actions)
    questions = _jsonable(extraction.questions)
    _merge_labeled_extractions(content, decisions=decisions, actions=actions, questions=questions)
    payload = {
        "decisions": decisions,
        "actions": actions,
        "questions": questions,
    }
    payload["decision_count"] = len(payload["decisions"])
    payload["action_count"] = len(payload["actions"])
    payload["question_count"] = len(payload["questions"])
    payload["text"] = (
        f"Extracted {payload['decision_count']} decisions, "
        f"{payload['action_count']} actions, and {payload['question_count']} questions."
    )
    return payload


def _merge_labeled_extractions(
    content: str,
    *,
    decisions: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    questions: list[dict[str, Any]],
) -> None:
    """Capture common label-prefixed lines missed when labels look like speakers."""
    seen_decisions = {str(item.get("text", "")).strip().lower() for item in decisions}
    seen_actions = {str(item.get("text", "")).strip().lower() for item in actions}
    seen_questions = {str(item.get("text", "")).strip().lower() for item in questions}
    for line_no, line in enumerate(content.splitlines(), 1):
        match = _LABELED_EXTRACTION_RE.match(line)
        if not match:
            continue
        label = match.group("label").strip().lower()
        text = match.group("body").strip()
        if not text:
            continue
        key = text.lower()
        if label in {"decision", "resolved", "resolution"}:
            if key not in seen_decisions:
                decisions.append({"text": text, "source_line": line_no, "extraction_mode": "label"})
                seen_decisions.add(key)
        elif label in {"action", "action item", "todo", "follow-up", "follow up"}:
            if key not in seen_actions:
                owner_match = _MENTION_RE.search(text)
                due_match = _ISO_DATE_RE.search(text)
                actions.append(
                    {
                        "text": text,
                        "owner": owner_match.group(1) if owner_match else None,
                        "due_date": due_match.group(1) if due_match else None,
                        "priority": "medium",
                        "source_line": line_no,
                        "extraction_mode": "label",
                    }
                )
                seen_actions.add(key)
        elif key not in seen_questions:
            questions.append({"text": text, "source_line": line_no, "extraction_mode": "label"})
            seen_questions.add(key)


def _handle_sb_grounded_answer(arguments: dict[str, Any]) -> dict[str, Any]:
    question = _require_text(arguments, "question")
    corpus_id = str(arguments.get("corpus_id") or "default")
    top_k = _bounded_int(arguments.get("top_k"), default=5, minimum=1, maximum=20, name="top_k")
    max_steps = _bounded_int(
        arguments.get("max_steps"), default=10, minimum=1, maximum=30, name="max_steps"
    )
    provider = _optional_text(arguments, "provider")
    model = _optional_text(arguments, "model")

    from brain.cli._factory import get_event_log
    from brain.config import get_settings
    from brain.grounded.harness.agent import GroundedAgent
    from brain.grounded.observability.metrics import compute_trajectory_metrics
    from brain.grounded.plugins import (
        CitationEnforcementPlugin,
        CompressionPlugin,
        TerminationPlugin,
    )

    settings = get_settings()
    resolved_provider = provider
    if resolved_provider is None and settings.resilience.providers:
        resolved_provider = settings.resilience.providers[0]
    agent = GroundedAgent(
        provider_name=resolved_provider,
        model=model,
        plugins=[
            TerminationPlugin(max_steps=max_steps, max_retrievals=5),
            CompressionPlugin(token_threshold=4000),
            CitationEnforcementPlugin(),
        ],
        max_steps=max_steps,
        corpus_id=corpus_id,
        persist_dir=settings.paths.chroma_dir,
        top_k=top_k,
        event_log=get_event_log(),
    )
    trajectory = agent.answer(question)
    payload = {
        "question": question,
        "answer": trajectory.final_answer,
        "citations": _jsonable(trajectory.citations),
        "metrics": compute_trajectory_metrics(trajectory),
        "trajectory_id": trajectory.trajectory_id,
        "termination_reason": trajectory.termination_reason,
        "text": trajectory.final_answer,
    }
    return payload


def _handle_sb_recall(arguments: dict[str, Any]) -> dict[str, Any]:
    topic = _require_text(arguments, "topic")
    top_k = _bounded_int(arguments.get("top_k"), default=8, minimum=1, maximum=50, name="top_k")

    from brain.cli._factory import get_memory_retriever, get_retriever

    vault_results = []
    memory_results = []
    errors: list[str] = []
    try:
        vault_results = get_retriever().search(topic, top_k=top_k)
    except Exception as exc:
        errors.append(f"vault recall failed: {exc}")
    try:
        memory_retriever = get_memory_retriever()
        if memory_retriever is not None:
            memory_results = memory_retriever.search(topic, top_k=top_k)
    except Exception as exc:
        errors.append(f"memory recall failed: {exc}")

    payload = {
        "topic": topic,
        "vault": _jsonable(vault_results),
        "memory": _jsonable(memory_results),
        "errors": errors,
    }
    lines = [f"Vault results: {len(vault_results)}", f"Memory results: {len(memory_results)}"]
    if errors:
        lines.extend(errors)
    payload["text"] = "\n".join(lines)
    return payload


def _handle_sb_meeting_extract(arguments: dict[str, Any]) -> dict[str, Any]:
    text = _require_text(arguments, "text")
    title = _optional_text(arguments, "title") or ""
    participants_raw = arguments.get("participants") or []
    if not isinstance(participants_raw, list):
        raise ValueError("participants must be an array")
    participants = [str(item).strip() for item in participants_raw if str(item).strip()]
    date_hint = _optional_text(arguments, "date_hint") or ""

    from brain.cli._factory import get_event_log
    from brain.meeting.agent import MeetingCopilotAgent
    from brain.meeting.models import MeetingInput

    result = MeetingCopilotAgent(event_log=get_event_log()).run(
        MeetingInput(
            transcript=text,
            meeting_title=title,
            participants=participants,
            date_hint=date_hint,
            context={"session_id": "mcp:secondbrain"},
        )
    )
    payload = _jsonable(result)
    payload["text"] = (
        f"{result.action_count()} actions, {result.risk_count()} risks, "
        f"{len(result.follow_ups)} follow-ups."
    )
    return payload


TOOL_HANDLERS: dict[str, _ToolHandler] = {
    "sb_ask": _handle_sb_ask,
    "sb_ingest": _handle_sb_ingest,
    "sb_pack": _handle_sb_pack,
    "sb_open_loops": _handle_sb_open_loops,
    "sb_decision_extract": _handle_sb_decision_extract,
    "sb_grounded_answer": _handle_sb_grounded_answer,
    "sb_recall": _handle_sb_recall,
    "sb_meeting_extract": _handle_sb_meeting_extract,
}


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"Unknown MCP tool: {name}")
    return handler(arguments)


def _server_capabilities() -> dict[str, Any]:
    return {
        "tools": {"listChanged": False},
        "resources": {"subscribe": False, "listChanged": False},
        "prompts": {"listChanged": False},
    }


def _instructions() -> str:
    return (
        "SecondBrain exposes local-first knowledge tools. Prefer read-only tools "
        "for recall, context packs, decisions, open loops, grounded answers, and "
        "meeting extraction. Use sb_ingest only when the user explicitly wants "
        "content added to the vault or index."
    )


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC message.

    Notifications return ``None`` because stdio MCP notifications do not require
    a response.
    """
    request_id = message.get("id")
    if message.get("jsonrpc") != MCP_JSONRPC_VERSION:
        return jsonrpc_error(request_id, JSONRPC_INVALID_REQUEST, "Invalid JSON-RPC version.")

    method = str(message.get("method") or "").strip()
    params = message.get("params") or {}
    if params and not isinstance(params, dict):
        return jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, "params must be an object.")

    if request_id is None:
        return None

    if method == "initialize":
        protocol_version = normalize_protocol_version(params.get("protocolVersion"))
        if not protocol_versions_match(protocol_version, MCP_PROTOCOL_VERSION):
            return supported_protocol_error(request_id, protocol_version)
        return jsonrpc_success(
            request_id,
            build_initialize_result(
                protocol_version=protocol_version,
                capabilities=_server_capabilities(),
                server_info=build_server_info(),
                instructions=_instructions(),
            ),
        )
    if method == "ping":
        return jsonrpc_success(request_id, {})
    if method == "tools/list":
        return jsonrpc_success(request_id, {"tools": TOOL_DEFS, "nextCursor": None})
    if method == "resources/list":
        return jsonrpc_success(request_id, {"resources": [], "nextCursor": None})
    if method == "resources/templates/list":
        return jsonrpc_success(request_id, {"resourceTemplates": [], "nextCursor": None})
    if method == "prompts/list":
        return jsonrpc_success(request_id, {"prompts": [], "nextCursor": None})
    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments") or {}
        if not tool_name:
            return jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, "tool name is required")
        if not isinstance(arguments, dict):
            return jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, "arguments must be an object")
        try:
            return jsonrpc_success(request_id, _text_result(call_tool(tool_name, arguments)))
        except ValueError as exc:
            return jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc))
        except Exception as exc:
            return jsonrpc_error(request_id, JSONRPC_INTERNAL_ERROR, str(exc))

    return jsonrpc_error(request_id, JSONRPC_METHOD_NOT_FOUND, f"Unknown MCP method: {method}")


def main() -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response = jsonrpc_error(None, JSONRPC_INVALID_REQUEST, f"Invalid JSON: {exc}")
        else:
            if not isinstance(message, dict):
                response = jsonrpc_error(
                    None, JSONRPC_INVALID_REQUEST, "MCP expects one JSON-RPC object."
                )
            else:
                response = handle_message(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=True, default=str) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

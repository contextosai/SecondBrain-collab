"""Local execution helpers for registry-backed A2A agents."""

from __future__ import annotations

import inspect
import json
from importlib import import_module
from pathlib import Path
from typing import Any, Callable

from brain.a2a.models import A2AMessage, A2AProtocolMessage
from brain.agent.governance import subagent_gate as _subagent_gate
from brain.agent.harness import AgentHarness
from brain.agent.prompts import PromptBuilder, PromptMode
from brain.agent.tools import AgentToolRegistry
from brain.config import get_settings
from brain.policies import PermissionMode
from brain.providers import make_provider
from brain.state import EventLog
from brain.web.adk_search import ADKSearchClient

from .models import AgentManifest
from .prompt_pack import load_prompt_pack
from .registry import AgentRegistry

LocalAgentExecutor = Callable[[AgentManifest, A2AMessage], dict[str, Any]]


class LocalA2AAgentExecutor:
    """Execute a locally registered agent against an A2A message."""

    def __init__(
        self,
        *,
        db_path: Path,
        event_log: EventLog | None = None,
    ) -> None:
        self._settings = get_settings()
        self._db_path = db_path
        self._event_log = event_log or EventLog(db_path)
        self._registry = AgentRegistry(db_path=db_path)

    def supports_manifest(self, manifest: AgentManifest) -> bool:
        return (
            manifest.entrypoint == "template_runtime"
            or self._entrypoint_handler(manifest) is not None
        )

    def execute(self, manifest: AgentManifest, message: A2AMessage) -> dict[str, Any]:
        if manifest.entrypoint != "template_runtime":
            handler = self._entrypoint_handler(manifest)
            if handler is None:
                raise ValueError(
                    f"Unsupported A2A entrypoint for local execution: {manifest.entrypoint}"
                )
            return self._normalize_result(handler(manifest, message))

        return self._execute_template_runtime(manifest, message)

    def _execute_template_runtime(
        self,
        manifest: AgentManifest,
        message: A2AMessage,
    ) -> dict[str, Any]:
        from brain.cli._factory import (
            get_autonomous_research_learner,
            get_file_hash_store,
            get_memory_extractor,
            get_memory_retriever,
            get_retriever,
        )

        retriever = get_retriever()
        vector_store = retriever.vector_store
        file_hash_store = get_file_hash_store()
        web_search_client = ADKSearchClient(
            model="gemini-2.0-flash",
            state_dir=self._settings.paths.state_dir,
        )

        tools = AgentToolRegistry(
            settings=self._settings,
            retriever=retriever,
            event_log=self._event_log,
            vector_store=vector_store,
            file_hash_store=file_hash_store,
            web_search_client=web_search_client,
            permission_mode=PermissionMode.PLAN,
        )
        self._apply_tool_allowlist(tools, manifest)

        provider_name = self._settings.chat.default_provider
        provider_model = (
            manifest.runtime.model_policy or [self._settings.chat.default_model or ""]
        )[0] or self._settings.chat.default_model
        provider = make_provider(provider_name=provider_name, model=provider_model)

        harness = AgentHarness(
            provider=provider,
            tools=tools,
            event_log=self._event_log,
            memory_retriever=get_memory_retriever(),
            memory_extractor=get_memory_extractor(),
            autonomous_research_learner=get_autonomous_research_learner(
                retriever=retriever,
                event_log=self._event_log,
            ),
            max_steps=max(1, int(manifest.runtime.max_turns or 1)),
            timeout_s=max(30, int(manifest.runtime.timeout_s or 30)),
            system_prompt=self._build_system_prompt(manifest, tools),
            trace_state_dir=self._settings.paths.state_dir,
            trace_surface="agent_builder",
            trace_runner_kind="agentic",
            governance=_subagent_gate(self._settings, "agent_builder"),
        )

        turn = harness.run_turn(
            session_id=message.correlation_id or message.task_id,
            history=[],
            user_message=self._build_user_message(message),
            top_k=5,
            web_mode="off",
            show_citations=False,
            runtime_provider=provider_name,
            runtime_model=str(provider_model or ""),
        )
        return {
            "agent_id": manifest.id,
            "agent_name": manifest.name,
            "entrypoint": manifest.entrypoint,
            "intent": self._intent_for_message(message),
            "text": turn.text,
            "local_citations": list(turn.local_citations),
            "web_citations": list(turn.web_citations),
            "rendered_content_paths": list(turn.rendered_content_paths),
            "terminal_reason": turn.terminal_reason,
            "elapsed_ms": int(turn.elapsed_ms),
            "input_tokens": int(turn.input_tokens),
            "output_tokens": int(turn.output_tokens),
            "cache_read_tokens": int(turn.cache_read_tokens),
            "cache_creation_tokens": int(turn.cache_creation_tokens),
        }

    def _build_system_prompt(self, manifest: AgentManifest, tools: AgentToolRegistry) -> str:
        prompt_builder = PromptBuilder(
            settings=self._settings,
            tools_registry=tools,
            db_path=self._settings.paths.db_path,
        )
        base_prompt = prompt_builder.build(
            profile_name="default",
            web_mode="off",
            permission_mode=PermissionMode.PLAN,
            mode=PromptMode.MINIMAL,
        )
        sections: list[str] = [base_prompt]

        pack_manifest = self._registry.get_prompt_pack_for_agent(manifest.id)
        if pack_manifest is not None:
            agents_dir = Path(self._settings.paths.state_dir) / "agents"
            pack = load_prompt_pack(pack_manifest, agents_dir)
            variables = dict(manifest.prompts.variables)
            if rendered := pack.render_system(variables):
                sections.append(f"[Agent system]\n{rendered}")
            if rendered := pack.render_instructions(variables):
                sections.append(f"[Agent instructions]\n{rendered}")
            if pack.examples:
                sections.append(f"[Agent examples]\n{pack.examples}")
            if pack.tool_guides:
                sections.append(f"[Agent tool guides]\n{pack.tool_guides}")

        sections.append(
            "[Agent manifest]\n"
            f"Name: {manifest.name}\n"
            f"Description: {manifest.description or '(none)'}\n"
            f"Intents: {', '.join(manifest.capabilities.intents) or '(none)'}\n"
            f"Tags: {', '.join(manifest.capabilities.tags) or '(none)'}"
        )
        return "\n\n".join(section for section in sections if section.strip())

    @staticmethod
    def _build_user_message(message: A2AMessage) -> str:
        protocol_message = LocalA2AAgentExecutor._embedded_protocol_message(message)
        if protocol_message is not None:
            return LocalA2AAgentExecutor._render_protocol_message(protocol_message)
        payload = dict(message.payload)
        envelope = payload.pop("envelope", None)
        lines = [f"Task: {message.task}"]
        if isinstance(envelope, dict):
            if isinstance(envelope.get("intent"), str) and envelope["intent"].strip():
                lines.append(f"Intent: {envelope['intent']}")
            if isinstance(envelope.get("from_agent_id"), str) and envelope["from_agent_id"].strip():
                lines.append(f"From agent: {envelope['from_agent_id']}")
            if (
                isinstance(envelope.get("conversation_id"), str)
                and envelope["conversation_id"].strip()
            ):
                lines.append(f"Conversation: {envelope['conversation_id']}")
        if payload:
            lines.append("Payload JSON:")
            lines.append(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True))
        return "\n\n".join(lines)

    @staticmethod
    def _embedded_protocol_message(message: A2AMessage) -> A2AProtocolMessage | None:
        candidate = message.payload.get("a2a_message")
        if not isinstance(candidate, dict):
            return None
        try:
            return A2AProtocolMessage.model_validate(candidate)
        except Exception:
            return None

    @staticmethod
    def _render_protocol_message(message: A2AProtocolMessage) -> str:
        lines: list[str] = []
        if message.context_id:
            lines.append(f"Context: {message.context_id}")
        if message.reference_task_ids:
            lines.append(f"References: {', '.join(message.reference_task_ids)}")
        for part in message.parts:
            if part.text:
                lines.append(part.text)
            elif part.data is not None:
                lines.append("Structured data:")
                lines.append(json.dumps(part.data, ensure_ascii=True, indent=2, sort_keys=True))
            elif part.url:
                lines.append(f"URL: {part.url}")
            elif part.raw is not None:
                lines.append(
                    f"Binary attachment: {part.filename or 'attachment'} ({part.media_type or 'application/octet-stream'})"  # noqa: E501
                )
        return "\n\n".join(line for line in lines if line.strip())

    @staticmethod
    def _intent_for_message(message: A2AMessage) -> str:
        envelope = message.payload.get("envelope")
        if isinstance(envelope, dict):
            intent = envelope.get("intent")
            if isinstance(intent, str) and intent.strip():
                return intent
        return message.task

    @staticmethod
    def _apply_tool_allowlist(tools: AgentToolRegistry, manifest: AgentManifest) -> None:
        allowlist = {
            tool_name.strip()
            for tool_name in manifest.tools.tool_allowlist
            if isinstance(tool_name, str) and tool_name.strip()
        }
        if not allowlist:
            return
        tools.tools = {name: spec for name, spec in tools.tools.items() if name in allowlist}
        for name in list(tools._deferred_tools.keys()):  # noqa: SLF001
            spec = tools._deferred_tools.pop(name)  # noqa: SLF001
            if name in allowlist:
                tools.tools[name] = spec

    def _entrypoint_handler(
        self,
        manifest: AgentManifest,
    ) -> Callable[[AgentManifest, A2AMessage], dict[str, Any]] | None:
        if manifest.entrypoint == "template_runtime":
            return None
        module_name, _, attr_name = manifest.entrypoint.rpartition(".")
        if not module_name or not attr_name:
            return None
        target = getattr(import_module(module_name), attr_name, None)
        if target is None:
            return None

        def _runner(resolved_manifest: AgentManifest, message: A2AMessage) -> dict[str, Any]:
            instance = target
            if inspect.isclass(target):
                if hasattr(target, "from_settings"):
                    instance = target.from_settings(self._settings)
                else:
                    instance = target()
            for method_name in ("execute_a2a", "handle_a2a"):
                method = getattr(instance, method_name, None)
                if callable(method):
                    return self._invoke_callable(method, resolved_manifest, message)
            if callable(instance) and not inspect.isclass(instance):
                return self._invoke_callable(instance, resolved_manifest, message)
            raise ValueError(
                f"Entrypoint {manifest.entrypoint} does not expose execute_a2a, handle_a2a, or a callable."  # noqa: E501
            )

        return _runner

    def _invoke_callable(
        self,
        fn: Callable[..., Any],
        manifest: AgentManifest,
        message: A2AMessage,
    ) -> dict[str, Any]:
        payload = dict(message.payload)
        kwargs_map: dict[str, Any] = {
            "manifest": manifest,
            "message": message,
            "payload": payload,
            "task": message.task,
            "intent": self._intent_for_message(message),
            "event_log": self._event_log,
            "settings": self._settings,
            "db_path": self._db_path,
        }
        kwargs: dict[str, Any] = {}
        for name, param in inspect.signature(fn).parameters.items():
            if param.kind in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}:
                continue
            if name in kwargs_map:
                kwargs[name] = kwargs_map[name]
        return self._normalize_result(fn(**kwargs))

    @staticmethod
    def _normalize_result(result: Any) -> dict[str, Any]:
        if isinstance(result, dict):
            return result
        if result is None:
            return {"status": "completed"}
        return {"text": str(result)}

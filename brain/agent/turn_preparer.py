"""TurnPreparer — assembles the message list for a single agent turn.

Extracted from ``AgentHarness._build_turn_messages``.  The key behaviour
change is that ``prompt_render_hash`` is now computed **per-turn** inside
``TurnPreparer.prepare()`` rather than being sticky on the AgentHarness
instance.  This means that if the system prompt or context changes mid-session
the hash correctly reflects the new content.

The returned ``TurnPreparation`` dataclass is immutable (frozen) so
collaborators that receive it cannot accidentally mutate shared preparation state.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Output dataclass (immutable)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TurnPreparation:
    """Everything the tool-call loop needs, assembled once per turn."""

    context_pack: dict[str, Any]
    context_hash: str
    messages: tuple[dict[str, Any], ...]  # immutable sequence
    resolved_provider: str
    resolved_model: str
    prompt_render_hash: str  # ← per-turn, not sticky on instance


# ---------------------------------------------------------------------------
# Preparer
# ---------------------------------------------------------------------------


class TurnPreparer:
    """Builds the initial message list for a turn.

    Owns all prompt-assembly logic previously scattered in
    ``AgentHarness._build_turn_messages`` and ``_infer_runtime_provider_model``.
    """

    def __init__(
        self,
        *,
        provider: Any,
        system_prompt: str | None,
        prompt_id: str,
        prompt_version: str,
        prompt_tags: frozenset[str],
        prompt_engine: str,
        prompt_variables: tuple[str, ...],
        run_context_metadata: dict[str, Any],
        event_log: Any,
    ) -> None:
        self._provider = provider
        self._system_prompt = system_prompt
        self._prompt_id = prompt_id
        self._prompt_version = prompt_version
        self._prompt_tags = prompt_tags
        self._prompt_engine = prompt_engine
        self._prompt_variables = prompt_variables
        self._run_context_metadata = run_context_metadata
        self._event_log = event_log

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def prepare(
        self,
        *,
        session_id: str,
        history: list[dict[str, Any]],
        user_message: str,
        context_pack: dict[str, Any],
        memory_context_text: str,
        runtime_provider: str,
        runtime_model: str,
        skill_context: str | None,
        system_prompt_override: str,  # already thinking-augmented, passed in from ThinkingManager
    ) -> TurnPreparation:
        """Build the turn messages and return an immutable TurnPreparation.

        Args:
            system_prompt_override: The (possibly thinking-augmented) system
                prompt to use; provided by the caller after calling
                ``ThinkingManager.get_thinking_prompt()``.
        """
        # Stable hash of the context pack for provenance tracking
        context_hash = hashlib.sha256(
            json.dumps(context_pack, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]

        self._event_log.log_action(
            action_type="chat_context_pack",
            description=f"Context pack for chat turn ({session_id})",
            input_data={"session_id": session_id, "intent": user_message},
            output_data={"context_hash": context_hash},
        )

        resolved_provider, resolved_model = self._resolve_provider_model(
            runtime_provider, runtime_model
        )

        # The base system prompt is the only stable system content in this
        # turn — runtime metadata (today's date, session id) and retrieved
        # context (memory, packs, skills) all change turn-to-turn. Marking it
        # ``cache_stable`` tells the Anthropic provider to anchor the
        # prompt-cache breakpoint here instead of on a later dynamic block.
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt_override, "cache_stable": True}
        ]

        runtime_meta = _runtime_metadata_message(
            session_id=session_id,
            provider=resolved_provider,
            model=resolved_model,
        )
        if runtime_meta:
            messages.append({"role": "system", "content": runtime_meta})

        if memory_context_text:
            messages.append({"role": "system", "content": memory_context_text})

        for msg in history:
            messages.append({"role": msg["role"], "content": msg["content"]})

        from brain.agent.prompt_hardening import untrusted_context_block

        if _context_pack_has_prompt_content(context_pack):
            messages.append(
                {
                    "role": "system",
                    "content": untrusted_context_block(
                        title="Context Pack for this turn:",
                        payload=context_pack,
                    ),
                }
            )

        if skill_context:
            messages.append({"role": "system", "content": skill_context})

        messages.append({"role": "user", "content": user_message})

        # Compute render hash per-turn (not sticky on instance)
        from brain.prompts.hashing import stable_render_hash

        render_hash = stable_render_hash({"text": system_prompt_override})

        if self._prompt_id:
            self._event_log.log_event(
                event_type="prompt.rendered",
                actor="agent_harness",
                session_id=session_id,
                inputs={
                    "prompt_id": self._prompt_id,
                    "prompt_version": self._prompt_version,
                    "engine": self._prompt_engine,
                    "variables": list(self._prompt_variables),
                },
                outputs={"render_hash": render_hash},
                trace_id=session_id,
                metadata={
                    "prompt_tags": sorted(self._prompt_tags),
                    "message_count": len(messages),
                },
            )

        return TurnPreparation(
            context_pack=context_pack,
            context_hash=context_hash,
            messages=tuple(messages),
            resolved_provider=resolved_provider,
            resolved_model=resolved_model,
            prompt_render_hash=render_hash,
        )

    # ------------------------------------------------------------------ #
    # Provider/model inference
    # ------------------------------------------------------------------ #

    def _resolve_provider_model(self, runtime_provider: str, runtime_model: str) -> tuple[str, str]:
        rp = str(runtime_provider or "").strip()
        rm = str(runtime_model or "").strip()
        if not rp or not rm:
            inferred_p, inferred_m = self._infer_from_provider()
            if not rp:
                rp = inferred_p
            if not rm:
                rm = inferred_m
        return rp, rm

    def _infer_from_provider(self) -> tuple[str, str]:
        provider_obj: Any = self._provider
        chain_children = getattr(provider_obj, "providers", None)
        if isinstance(chain_children, list) and chain_children:
            provider_obj = chain_children[0]

        provider_name = str(getattr(provider_obj, "name", "") or "").strip()
        model_name = str(getattr(provider_obj, "model", "") or "").strip()

        if ":" in provider_name:
            provider_token, _, model_token = provider_name.partition(":")
            if not model_name and model_token:
                model_name = model_token.strip()
            provider_name = provider_token.strip()

        if provider_name.startswith("ProviderChain("):
            provider_name = ""

        return provider_name, model_name


# ---------------------------------------------------------------------------
# Static helpers
# ---------------------------------------------------------------------------


def _runtime_metadata_message(*, session_id: str, provider: str, model: str) -> str:
    import datetime as _dt

    sid = str(session_id or "").strip()
    provider_name = str(provider or "").strip()
    model_name = str(model or "").strip()
    today = _dt.date.today().isoformat()
    tomorrow = (_dt.date.today() + _dt.timedelta(days=1)).isoformat()
    return (
        "Runtime metadata for this chat turn (authoritative):\n"
        f"- session_id: {sid or 'unknown'}\n"
        f"- provider: {provider_name or 'unknown'}\n"
        f"- model: {model_name or 'unknown'}\n"
        f"- today: {today}\n"
        f"- tomorrow: {tomorrow}\n"
        "Never call tools to find today's date; use the value above."
    )


_CONTEXT_PACK_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "created_at",
        "generated_at",
        "intent",
        "metadata",
        "pack_id",
        "quality",
        "query",
        "query_or_intent",
        "schema_version",
        "scope",
        "source",
        "updated_at",
    }
)


def _context_pack_has_prompt_content(context_pack: dict[str, Any]) -> bool:
    """Return True when a context pack contains substantive prompt payload."""
    if not context_pack:
        return False

    def _has_content(value: Any, *, key: str = "") -> bool:
        if key in _CONTEXT_PACK_METADATA_KEYS:
            return False
        if value is None or value is False:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, (int, float)):
            return False
        if isinstance(value, dict):
            return any(_has_content(item, key=str(item_key)) for item_key, item in value.items())
        if isinstance(value, (list, tuple, set)):
            return any(_has_content(item) for item in value)
        return bool(value)

    return _has_content(context_pack)

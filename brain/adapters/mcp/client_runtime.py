"""Client-side MCP runtime for nested server requests."""

from __future__ import annotations

import re
import webbrowser
from pathlib import Path
from threading import Event, Lock
from typing import Any, Callable
from urllib.parse import urlparse

from rich.console import Console

from brain.config import Settings, get_settings
from brain.interactive_prompt import prompt_confirm, prompt_text
from brain.mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_METHOD_NOT_FOUND,
    MCP_URL_ELICITATION_REQUIRED,
    jsonrpc_error,
    jsonrpc_request,
    jsonrpc_success,
)
from brain.providers import make_provider
from brain.providers.base import ProviderResult


PromptTextFn = Callable[..., str]
PromptConfirmFn = Callable[..., bool]
ProviderFactory = Callable[[str, str | None], Any]
BrowserOpenFn = Callable[..., bool]

_ACTION_CHOICES = {"accept", "decline", "cancel"}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class MCPClientRuntime:
    """Implements optional MCP client capabilities for nested server requests."""

    def __init__(
        self,
        *,
        server_name: str,
        settings: Settings | None = None,
        provider_factory: ProviderFactory = make_provider,
        prompt_text_fn: PromptTextFn = prompt_text,
        prompt_confirm_fn: PromptConfirmFn = prompt_confirm,
        browser_open_fn: BrowserOpenFn = webbrowser.open,
        console: Console | None = None,
    ) -> None:
        self.server_name = server_name
        self.settings = settings or get_settings()
        self._provider_factory = provider_factory
        self._prompt_text = prompt_text_fn
        self._prompt_confirm = prompt_confirm_fn
        self._browser_open = browser_open_fn
        self._console = console or Console()
        self._elicitation_lock = Lock()
        self._completed_elicitations: set[str] = set()
        self._pending_elicitations: dict[str, Event] = {}

    def capabilities(self) -> dict[str, Any]:
        return {
            "roots": {"listChanged": False},
            "sampling": {},
            "elicitation": {
                "form": {},
                "url": {},
            },
        }

    def handle_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        request_id = payload.get("id")
        method = str(payload.get("method", "")).strip()
        params = payload.get("params") or {}
        if params and not isinstance(params, dict):
            return jsonrpc_error(
                request_id,
                JSONRPC_INVALID_PARAMS,
                "params must be an object.",
            )
        try:
            if method == "roots/list":
                return jsonrpc_success(request_id, self._roots_list_result())
            if method == "sampling/createMessage":
                return jsonrpc_success(request_id, self._sampling_create_message(params))
            if method == "elicitation/create":
                return jsonrpc_success(request_id, self._elicitation_create(params))
        except ValueError as exc:
            return jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc))
        except Exception as exc:  # pragma: no cover - defensive boundary
            return jsonrpc_error(request_id, JSONRPC_INTERNAL_ERROR, str(exc))
        return jsonrpc_error(
            request_id,
            JSONRPC_METHOD_NOT_FOUND,
            f"Unsupported server request: {method}",
        )

    def handle_notification(self, payload: dict[str, Any]) -> bool:
        method = str(payload.get("method", "")).strip()
        params = payload.get("params") or {}
        if method == "notifications/elicitation/complete":
            elicitation_id = str((params or {}).get("elicitationId", "")).strip()
            if elicitation_id:
                self._mark_elicitation_completed(elicitation_id)
            return True
        return False

    def process_url_elicitation_requirement(
        self,
        error_payload: dict[str, Any],
        *,
        timeout_s: float = 300.0,
    ) -> bool:
        error = error_payload.get("error") or {}
        if int(error.get("code", 0) or 0) != MCP_URL_ELICITATION_REQUIRED:
            return False
        data = error.get("data") or {}
        raw_elicitations = data.get("elicitations") or []
        if not isinstance(raw_elicitations, list) or not raw_elicitations:
            return False
        accepted_ids: list[str] = []
        for index, item in enumerate(raw_elicitations, start=1):
            if not isinstance(item, dict):
                return False
            synthesized = jsonrpc_request(f"url-elicitation-{index}", "elicitation/create", item)
            response = self.handle_request(synthesized)
            if "error" in response:
                return False
            result = response.get("result") or {}
            if result.get("action") != "accept":
                return False
            elicitation_id = str(item.get("elicitationId", "")).strip()
            if elicitation_id:
                accepted_ids.append(elicitation_id)
        return all(
            self.wait_for_elicitation_completion(elicitation_id, timeout_s=timeout_s)
            for elicitation_id in accepted_ids
        )

    def wait_for_elicitation_completion(
        self,
        elicitation_id: str,
        *,
        timeout_s: float = 300.0,
    ) -> bool:
        tracker = self._ensure_elicitation_tracker(elicitation_id)
        if tracker.is_set():
            return True
        return tracker.wait(timeout_s)

    def has_completed_elicitation(self, elicitation_id: str) -> bool:
        with self._elicitation_lock:
            return elicitation_id in self._completed_elicitations

    def _roots_list_result(self) -> dict[str, Any]:
        roots: list[dict[str, Any]] = []
        seen: set[Path] = set()
        for raw_root in self.settings.allowed_file_roots:
            path = Path(str(raw_root)).expanduser().resolve()
            if path in seen:
                continue
            seen.add(path)
            roots.append(
                {
                    "uri": path.as_uri(),
                    "name": path.name or str(path),
                }
            )
        return {"roots": roots}

    def _sampling_create_message(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_messages = params.get("messages") or []
        if not isinstance(raw_messages, list):
            raise ValueError("messages must be an array")
        system_prompt = str(params.get("systemPrompt", "") or "").strip()
        provider_name, model_name = self._resolve_sampling_model(params)
        provider = self._provider_factory(provider_name, model_name)
        provider_messages: list[dict[str, Any]] = []
        if system_prompt:
            provider_messages.append({"role": "system", "content": system_prompt})
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "user") or "user").strip() or "user"
            text = self._content_to_text(item.get("content"))
            if not text:
                continue
            provider_messages.append({"role": role, "content": text})
        result = provider.generate(
            messages=provider_messages,
            tools=[],
            tool_choice="none",
            timeout_s=60,
        )
        normalized = self._normalize_provider_result(result)
        text = normalized.text.strip() or "No response generated."
        return {
            "model": model_name or self.settings.chat.default_model,
            "stopReason": "endTurn",
            "role": "assistant",
            "content": {"type": "text", "text": text},
            "usage": {
                "inputTokens": normalized.input_tokens,
                "outputTokens": normalized.output_tokens,
            },
        }

    def _resolve_sampling_model(self, params: dict[str, Any]) -> tuple[str, str | None]:
        preferences = params.get("modelPreferences") or params.get("model_preferences") or {}
        provider_name = self.settings.chat.default_provider
        model_name = self.settings.chat.default_model or None
        if isinstance(preferences, dict):
            preferred_name = preferences.get("model") or preferences.get("name")
            if isinstance(preferred_name, str) and preferred_name.strip():
                model_name = preferred_name.strip()
        return str(provider_name), str(model_name) if model_name else None

    @staticmethod
    def _normalize_provider_result(result: Any) -> ProviderResult:
        if isinstance(result, ProviderResult):
            return result
        if isinstance(result, str):
            return ProviderResult(text=result)
        if hasattr(result, "text"):
            return ProviderResult(
                text=str(getattr(result, "text", "") or ""),
                input_tokens=int(getattr(result, "input_tokens", 0) or 0),
                output_tokens=int(getattr(result, "output_tokens", 0) or 0),
            )
        return ProviderResult(text=str(result or ""))

    def _elicitation_create(self, params: dict[str, Any]) -> dict[str, Any]:
        mode = str(params.get("mode", "form") or "form").strip().lower()
        message = str(params.get("message", "") or "").strip()
        if not message:
            raise ValueError("message is required")
        if mode == "form":
            schema = params.get("requestedSchema") or params.get("requested_schema") or {}
            if not isinstance(schema, dict):
                raise ValueError("requestedSchema must be an object")
            return self._handle_form_elicitation(message, schema)
        if mode == "url":
            return self._handle_url_elicitation(message, params)
        raise ValueError("mode must be one of: form, url")

    def _handle_form_elicitation(self, message: str, schema: dict[str, Any]) -> dict[str, Any]:
        self._console.print(f"[bold]{self.server_name} requested information[/bold]\n{message}")
        action = self._prompt_action()
        if action != "accept":
            return {"action": action}
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        if not isinstance(properties, dict):
            raise ValueError("requestedSchema.properties must be an object")
        content: dict[str, Any] = {}
        for name, prop in properties.items():
            if not isinstance(prop, dict):
                continue
            content[name] = self._prompt_schema_value(
                name,
                prop,
                required=name in required,
            )
        self._console.print("[bold]Review response[/bold]")
        for name, value in content.items():
            self._console.print(f"- {name}: {value}")
        review_action = self._prompt_action(
            prompt="Submit [accept/decline/cancel]", default="accept"
        )
        if review_action != "accept":
            return {"action": review_action}
        return {"action": "accept", "content": content}

    def _handle_url_elicitation(self, message: str, params: dict[str, Any]) -> dict[str, Any]:
        elicitation_id = str(params.get("elicitationId", "") or "").strip()
        url = str(params.get("url", "") or "").strip()
        if not elicitation_id:
            raise ValueError("elicitationId is required for url mode")
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError("url must be a valid absolute URL")
        domain = parsed.netloc
        self._ensure_elicitation_tracker(elicitation_id)
        self._console.print(
            f"[bold]{self.server_name} requested a secure URL interaction[/bold]\n"
            f"{message}\nDomain: {domain}\nURL: {url}"
        )
        action = self._prompt_action()
        if action != "accept":
            return {"action": action}
        if not self._browser_open(url, new=2):
            return {"action": "cancel"}
        return {"action": "accept"}

    def _prompt_action(
        self,
        *,
        prompt: str = "Action [accept/decline/cancel]",
        default: str = "cancel",
    ) -> str:
        def _validate(value: str) -> str | None:
            lowered = value.strip().lower()
            if lowered in _ACTION_CHOICES:
                return None
            return "Enter accept, decline, or cancel."

        return (
            self._prompt_text(
                console=self._console,
                prompt=prompt,
                default=default,
                required=True,
                validator=_validate,
                history_name="mcp_elicitation_action",
            )
            .strip()
            .lower()
        )

    def _ensure_elicitation_tracker(self, elicitation_id: str) -> Event:
        with self._elicitation_lock:
            if elicitation_id in self._completed_elicitations:
                tracker = Event()
                tracker.set()
                return tracker
            tracker = self._pending_elicitations.get(elicitation_id)
            if tracker is None:
                tracker = Event()
                self._pending_elicitations[elicitation_id] = tracker
            return tracker

    def _mark_elicitation_completed(self, elicitation_id: str) -> None:
        with self._elicitation_lock:
            if elicitation_id in self._completed_elicitations:
                return
            self._completed_elicitations.add(elicitation_id)
            tracker = self._pending_elicitations.pop(elicitation_id, None)
            if tracker is None:
                self._completed_elicitations.discard(elicitation_id)
                return
        if tracker is not None:
            tracker.set()

    def _prompt_schema_value(self, name: str, schema: dict[str, Any], *, required: bool) -> Any:
        schema_type = str(schema.get("type", "string") or "string").strip().lower()
        prompt_label = str(schema.get("title", "") or "").strip() or name
        description = str(schema.get("description", "") or "").strip()
        prompt = f"{prompt_label} - {description}" if description else prompt_label
        if schema_type == "boolean":
            return self._prompt_confirm(
                console=self._console,
                prompt=prompt,
                default=bool(schema.get("default", False)),
                history_name=f"mcp_elicitation_{name}",
            )
        if schema_type == "array":
            return self._prompt_array_value(name, prompt, schema, required=required)
        return self._prompt_scalar_value(name, prompt, schema, required=required)

    def _prompt_array_value(
        self,
        name: str,
        prompt: str,
        schema: dict[str, Any],
        *,
        required: bool,
    ) -> list[Any]:
        items = schema.get("items") or {}
        options = self._enum_options(items)
        min_items = int(schema.get("minItems", 0) or 0)
        max_items = int(schema.get("maxItems", 0) or 0)
        default = schema.get("default") or []
        default_text = ", ".join(str(item) for item in default) if isinstance(default, list) else ""

        def _validate(value: str) -> str | None:
            raw = [item.strip() for item in value.split(",") if item.strip()]
            if required and not raw and min_items > 0:
                return "At least one value is required."
            if min_items and len(raw) < min_items:
                return f"Choose at least {min_items} item(s)."
            if max_items and len(raw) > max_items:
                return f"Choose at most {max_items} item(s)."
            if options:
                invalid = [item for item in raw if item not in options]
                if invalid:
                    return f"Allowed values: {', '.join(options)}."
            return None

        suffix = f" [{', '.join(options)}]" if options else ""
        raw_value = self._prompt_text(
            console=self._console,
            prompt=f"{prompt}{suffix} (comma-separated)",
            default=default_text,
            required=required,
            validator=_validate,
            history_name=f"mcp_elicitation_{name}",
        )
        values = [item.strip() for item in raw_value.split(",") if item.strip()]
        return values

    def _prompt_scalar_value(
        self,
        name: str,
        prompt: str,
        schema: dict[str, Any],
        *,
        required: bool,
    ) -> Any:
        options = self._enum_options(schema)
        default = schema.get("default")
        schema_type = str(schema.get("type", "string") or "string").strip().lower()
        suffix = f" [{', '.join(options)}]" if options else ""

        def _validate(value: str) -> str | None:
            if required and not value.strip():
                return "A value is required."
            if not value.strip():
                return None
            if options and value not in options:
                return f"Allowed values: {', '.join(options)}."
            if schema_type == "string":
                if len(value) < int(schema.get("minLength", 0) or 0):
                    return f"Minimum length is {schema.get('minLength')}."
                max_length = int(schema.get("maxLength", 0) or 0)
                if max_length and len(value) > max_length:
                    return f"Maximum length is {max_length}."
                pattern = schema.get("pattern")
                if isinstance(pattern, str) and pattern:
                    if re.match(pattern, value) is None:
                        return "Value does not match the required pattern."
                if schema.get("format") == "email" and _EMAIL_RE.match(value) is None:
                    return "Enter a valid email address."
                return None
            if schema_type in {"number", "integer"}:
                try:
                    parsed = int(value) if schema_type == "integer" else float(value)
                except ValueError:
                    return f"Enter a valid {schema_type}."
                minimum = schema.get("minimum")
                maximum = schema.get("maximum")
                if minimum is not None and parsed < minimum:
                    return f"Minimum value is {minimum}."
                if maximum is not None and parsed > maximum:
                    return f"Maximum value is {maximum}."
            return None

        raw_value = self._prompt_text(
            console=self._console,
            prompt=f"{prompt}{suffix}",
            default=str(default) if default is not None else None,
            required=required,
            validator=_validate,
            history_name=f"mcp_elicitation_{name}",
        )
        if not raw_value.strip():
            return raw_value
        if schema_type == "integer":
            return int(raw_value)
        if schema_type == "number":
            return float(raw_value)
        return raw_value

    @staticmethod
    def _enum_options(schema: dict[str, Any]) -> list[str]:
        values = schema.get("enum")
        if isinstance(values, list) and values:
            return [str(item) for item in values]
        one_of = schema.get("oneOf")
        if isinstance(one_of, list) and one_of:
            return [str(item.get("const")) for item in one_of if isinstance(item, dict)]
        any_of = schema.get("anyOf")
        if isinstance(any_of, list) and any_of:
            return [str(item.get("const")) for item in any_of if isinstance(item, dict)]
        return []

    @staticmethod
    def _content_to_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, dict):
            if content.get("type") == "text":
                return str(content.get("text", "") or "")
            return str(content.get("text", "") or "")
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict):
                    if item.get("type") == "text":
                        parts.append(str(item.get("text", "") or ""))
                    elif "text" in item:
                        parts.append(str(item.get("text", "") or ""))
                elif isinstance(item, str):
                    parts.append(item)
            return "\n".join(part for part in parts if part)
        return str(content or "")

"""Provider capability rendering and warnings for the chat REPL."""

from __future__ import annotations

from typing import Any

from rich.panel import Panel
from rich.table import Table

from brain.runtime.provider_diagnostics import (
    build_provider_capability,
    provider_matrix_payload,
)

CAPABILITY_DISPLAY_KEYS: tuple[str, ...] = (
    "streaming",
    "tool_calls",
    "structured_output",
    "model_discovery",
    "reasoning_controls",
    "thinking_trace",
    "prompt_caching",
    "usage_reporting",
)


def provider_capability(provider_name: str) -> dict[str, Any]:
    """Return a normalized capability row for a provider name."""
    row = build_provider_capability(provider_name)
    if row is not None:
        return row
    name = str(provider_name or "unknown").strip() or "unknown"
    return {
        "name": name,
        "provider": name,
        "family": "unknown",
        "default_model": None,
        "configured": True,
        "streaming": False,
        "tool_calls": False,
        "structured_output": False,
        "model_discovery": False,
        "embeddings": False,
        "local_offline": False,
        "api_key_required": False,
        "setup_requirements": {"ready": True, "detail": "unknown provider"},
        "capabilities": {},
        "limits": {},
        "limitations": ["Provider capabilities are unknown."],
    }


def provider_capability_rows(*, chat_only: bool = True) -> list[dict[str, Any]]:
    return list(provider_matrix_payload(chat_only=chat_only)["providers"])


def capability_state(row: dict[str, Any], key: str) -> str:
    capabilities = row.get("capabilities")
    if isinstance(capabilities, dict):
        value = str(capabilities.get(key) or "").strip()
        if value:
            return value
    value = row.get(key)
    if value is True:
        return "supported"
    if value is False:
        return "unsupported"
    return "unknown"


def capability_label(row: dict[str, Any], key: str) -> str:
    state = capability_state(row, key)
    if state == "supported":
        return "yes"
    if state == "unsupported":
        return "no"
    return state or "unknown"


def capability_summary(row: dict[str, Any]) -> str:
    bits = [
        f"stream={capability_label(row, 'streaming')}",
        f"tools={capability_label(row, 'tool_calls')}",
        f"schema={capability_label(row, 'structured_output')}",
        f"reason={capability_label(row, 'reasoning_controls')}",
        f"trace={capability_label(row, 'thinking_trace')}",
        f"cache={capability_label(row, 'prompt_caching')}",
        f"usage={capability_label(row, 'usage_reporting')}",
    ]
    if bool(row.get("local_offline")):
        bits.append("local/offline")
    return ", ".join(bits)


def provider_setup_detail(row: dict[str, Any]) -> str:
    setup = row.get("setup_requirements")
    if not isinstance(setup, dict):
        return ""
    return str(setup.get("detail") or "").strip()


def provider_control_warnings(
    row: dict[str, Any],
    *,
    think_level: str | None = None,
    tool_sets: tuple[str, ...] | list[str] | None = None,
    web_mode: str | None = None,
) -> list[str]:
    """Return warnings when active REPL controls exceed provider support."""
    name = str(row.get("name") or row.get("provider") or "provider")
    warnings: list[str] = []
    if row.get("configured") is False:
        warnings.append(provider_setup_detail(row) or f"{name} is not configured.")

    if think_level and think_level != "off":
        state = capability_state(row, "reasoning_controls")
        if state == "unsupported":
            warnings.append(f"{name} does not support reasoning controls in this adapter.")
        elif state == "unknown":
            warnings.append(f"{name} reasoning control support is unknown.")

    if tool_sets:
        state = capability_state(row, "tool_calls")
        if state == "unsupported":
            warnings.append(f"{name} cannot use native tool calls with selected tool sets.")
        elif state == "unknown":
            warnings.append(f"{name} tool-call support is unknown.")

    if web_mode and web_mode != "off":
        hosted = capability_state(row, "hosted_web_search")
        if hosted != "supported":
            warnings.append(
                "Web mode uses SecondBrain retrieval/tools, not provider-hosted web search."
            )

    if capability_state(row, "usage_reporting") == "unsupported":
        warnings.append("Usage and cost telemetry may be unavailable for this provider.")
    return list(dict.fromkeys(warnings))


def print_provider_warnings(
    console: Any,
    row: dict[str, Any],
    *,
    think_level: str | None = None,
    tool_sets: tuple[str, ...] | list[str] | None = None,
    web_mode: str | None = None,
) -> None:
    for warning in provider_control_warnings(
        row,
        think_level=think_level,
        tool_sets=tool_sets,
        web_mode=web_mode,
    ):
        console.print(f"[yellow]{warning}[/yellow]")


def print_state_provider_warnings(console: Any, state: Any, harness: Any) -> None:
    try:
        think_level = harness._thinking.config.level.value
    except Exception:
        think_level = None
    row = provider_capability(str(getattr(state, "provider_name", "") or ""))
    print_provider_warnings(
        console,
        row,
        think_level=think_level,
        tool_sets=tuple(getattr(state, "enabled_tool_sets", ()) or ()),
        web_mode=str(getattr(state, "web_mode", "") or ""),
    )


def capability_table(rows: list[dict[str, Any]]) -> Table:
    table = Table(title="Provider Capabilities")
    table.add_column("Provider", style="cyan")
    table.add_column("Family")
    table.add_column("Ready")
    table.add_column("Default model", overflow="fold")
    table.add_column("Stream")
    table.add_column("Tools")
    table.add_column("Schema")
    table.add_column("Reason")
    table.add_column("Trace")
    table.add_column("Cache")
    table.add_column("Usage")
    for row in rows:
        table.add_row(
            str(row.get("name") or row.get("provider") or ""),
            str(row.get("family") or "unknown"),
            "yes" if row.get("configured") else "setup",
            str(row.get("default_model") or "-"),
            capability_label(row, "streaming"),
            capability_label(row, "tool_calls"),
            capability_label(row, "structured_output"),
            capability_label(row, "reasoning_controls"),
            capability_label(row, "thinking_trace"),
            capability_label(row, "prompt_caching"),
            capability_label(row, "usage_reporting"),
        )
    return table


def provider_detail_panel(row: dict[str, Any]) -> Panel:
    setup = row.get("setup_requirements") if isinstance(row.get("setup_requirements"), dict) else {}
    limits = row.get("limits") if isinstance(row.get("limits"), dict) else {}
    limitations = row.get("limitations") if isinstance(row.get("limitations"), list) else []
    setup_bits = [
        f"key={setup.get('api_key_env')}" if setup.get("api_key_env") else "",
        f"model={setup.get('model_env')}" if setup.get("model_env") else "",
        f"base={setup.get('api_base_env')}" if setup.get("api_base_env") else "",
    ]
    limit_bits = [
        f"input={limits.get('input_tokens')}" if limits.get("input_tokens") else "",
        f"output={limits.get('output_tokens')}" if limits.get("output_tokens") else "",
    ]
    lines = [
        f"provider: {row.get('name') or row.get('provider')}",
        f"family: {row.get('family') or 'unknown'}",
        f"configured: {'yes' if row.get('configured') else 'no'}",
        f"default model: {row.get('default_model') or '-'}",
        f"capabilities: {capability_summary(row)}",
    ]
    detail = provider_setup_detail(row)
    if detail:
        lines.append(f"setup: {detail}")
    setup_line = " · ".join(bit for bit in setup_bits if bit)
    if setup_line:
        lines.append(f"env: {setup_line}")
    limit_line = " · ".join(bit for bit in limit_bits if bit)
    if limit_line:
        lines.append(f"limits: {limit_line}")
    if limitations:
        lines.append("limitations:")
        lines.extend(f"- {item}" for item in limitations[:4])
    return Panel("\n".join(lines), title="Provider Capability", border_style="cyan")

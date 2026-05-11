"""Browser automation tools backed by Playwright or an MCP browser server."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_browser_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["browser_run_flow"] = ToolSpec(
        name="browser_run_flow",
        description="Run a browser automation flow using Playwright or a browser MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "start_url": {"type": "string"},
                "steps": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of actions: goto/click/fill/wait_for/screenshot",
                },
                "session_id": {"type": "string"},
                "headless": {"type": "boolean"},
                "mcp_server": {"type": "string"},
                "mcp_tool": {"type": "string"},
                "allowed_domains": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Allowed hostnames for navigation. Defaults to start_url host.",
                },
                "risky_confirmed": {
                    "type": "boolean",
                    "description": "Set true after human confirmation for risky steps.",
                },
                "capture_accessibility": {
                    "type": "boolean",
                    "description": "Capture accessibility tree artifacts after each step.",
                },
            },
            "required": ["start_url"],
        },
        fn=lambda args: _browser_run_flow(registry, args),
    )
    registry._write_tools.add("browser_run_flow")


def _browser_run_flow(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    start_url = str(arguments.get("start_url", "")).strip()
    if not start_url:
        return {"error": "start_url is required"}
    steps = arguments.get("steps") or []
    if not isinstance(steps, list):
        return {"error": "steps must be a list"}

    mcp_server = str(arguments.get("mcp_server", "")).strip()
    if mcp_server:
        from brain.mcp.client import build_mcp_host

        mcp_tool = str(arguments.get("mcp_tool", "browser_run_flow")).strip() or "browser_run_flow"
        host = build_mcp_host(registry.settings)
        result = host.call_tool(
            server=mcp_server,
            tool_name=mcp_tool,
            arguments={
                "start_url": start_url,
                "steps": steps,
                "session_id": arguments.get("session_id"),
                "headless": bool(arguments.get("headless", True)),
            },
        )
        if not result.ok:
            return {"error": result.error_message or result.error_code or "MCP call failed"}
        return result.output

    return _run_playwright_flow(
        state_dir=registry.settings.paths.state_dir,
        start_url=start_url,
        steps=steps,
        session_id=str(arguments.get("session_id", "")).strip() or None,
        headless=bool(arguments.get("headless", True)),
        allowed_domains=_browser_allowed_domains(start_url, arguments.get("allowed_domains")),
        risky_confirmed=bool(arguments.get("risky_confirmed", False)),
        capture_accessibility=bool(arguments.get("capture_accessibility", True)),
    )


def _run_playwright_flow(
    *,
    state_dir: Path,
    start_url: str,
    steps: list[dict[str, Any]],
    session_id: str | None,
    headless: bool,
    allowed_domains: tuple[str, ...],
    risky_confirmed: bool,
    capture_accessibility: bool,
) -> dict[str, Any]:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {
            "error": (
                "Playwright is not available. Install `playwright` or configure an MCP browser "
                f"server. Details: {exc}"
            )
        }

    run_id = session_id or f"browser-{uuid.uuid4().hex[:8]}"
    artifacts_dir = state_dir.parent / "out" / "browser" / run_id
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    screenshot_paths: list[str] = []
    accessibility_paths: list[str] = []
    action_log: list[dict[str, Any]] = []

    domain_error = _domain_error(start_url, allowed_domains)
    if domain_error:
        return {"error": domain_error, "allowed_domains": list(allowed_domains)}
    confirmation_errors = _confirmation_errors(steps, risky_confirmed=risky_confirmed)
    if confirmation_errors:
        return {
            "error": "Risky browser action requires human confirmation",
            "blocked_steps": confirmation_errors,
        }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        page = browser.new_page()
        page.goto(start_url)
        for index, raw_step in enumerate(steps, start=1):
            action = str((raw_step or {}).get("action", "")).strip().lower()
            selector = str((raw_step or {}).get("selector", "")).strip()
            value = (raw_step or {}).get("value")
            if action == "goto":
                target_url = str(value or start_url)
                domain_error = _domain_error(target_url, allowed_domains)
                if domain_error:
                    browser.close()
                    return {
                        "error": domain_error,
                        "allowed_domains": list(allowed_domains),
                        "action_log": action_log,
                    }
                page.goto(target_url)
            elif action == "click":
                page.click(selector)
            elif action == "fill":
                page.fill(selector, str(value or ""))
            elif action == "wait_for":
                timeout_ms = int((raw_step or {}).get("timeout_ms", 5000) or 5000)
                if selector:
                    page.wait_for_selector(selector, timeout=timeout_ms)
                else:
                    page.wait_for_timeout(timeout_ms)
            elif action == "screenshot":
                path = artifacts_dir / f"step_{index:02d}.png"
                page.screenshot(
                    path=str(path), full_page=bool((raw_step or {}).get("full_page", True))
                )
                screenshot_paths.append(str(path))
            else:
                browser.close()
                return {"error": f"Unsupported browser action: {action}"}
            action_log.append(
                _browser_action_record(
                    index=index,
                    action=action,
                    selector=selector,
                    value=value,
                    url=page.url,
                )
            )
            domain_error = _domain_error(page.url, allowed_domains)
            if domain_error:
                browser.close()
                return {
                    "error": domain_error,
                    "allowed_domains": list(allowed_domains),
                    "action_log": action_log,
                }
            if capture_accessibility:
                path = artifacts_dir / f"step_{index:02d}_accessibility.json"
                path.write_text(
                    json.dumps(_accessibility_snapshot(page), ensure_ascii=True, indent=2),
                    encoding="utf-8",
                )
                accessibility_paths.append(str(path))

        final_path = artifacts_dir / f"final_{int(time.time())}.png"
        page.screenshot(path=str(final_path), full_page=True)
        screenshot_paths.append(str(final_path))
        if capture_accessibility:
            path = artifacts_dir / "final_accessibility.json"
            path.write_text(
                json.dumps(_accessibility_snapshot(page), ensure_ascii=True, indent=2),
                encoding="utf-8",
            )
            accessibility_paths.append(str(path))
        action_log_path = artifacts_dir / "actions.json"
        action_log_path.write_text(
            json.dumps(action_log, ensure_ascii=True, indent=2),
            encoding="utf-8",
        )
        output = {
            "session_id": run_id,
            "url": page.url,
            "title": page.title(),
            "artifacts": screenshot_paths,
            "accessibility_artifacts": accessibility_paths,
            "action_log": action_log,
            "action_log_path": str(action_log_path),
            "allowed_domains": list(allowed_domains),
        }
        browser.close()
        return output


def _browser_allowed_domains(start_url: str, raw_domains: Any) -> tuple[str, ...]:
    domains: list[str] = []
    if isinstance(raw_domains, list):
        domains.extend(str(item).strip().lower() for item in raw_domains if str(item).strip())
    elif isinstance(raw_domains, str) and raw_domains.strip():
        domains.extend(item.strip().lower() for item in raw_domains.split(",") if item.strip())
    if not domains:
        parsed = urlparse(start_url)
        if parsed.hostname:
            domains.append(parsed.hostname.lower())
    return tuple(dict.fromkeys(domains))


def _domain_error(url: str, allowed_domains: tuple[str, ...]) -> str:
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if not host:
        return "Browser navigation requires a URL with a hostname"
    if not allowed_domains:
        return "Browser navigation requires at least one allowed domain"
    if any(host == domain or host.endswith(f".{domain}") for domain in allowed_domains):
        return ""
    return f"Browser navigation blocked outside allowed domains: {host}"


def _confirmation_errors(
    steps: list[dict[str, Any]],
    *,
    risky_confirmed: bool,
) -> list[dict[str, Any]]:
    if risky_confirmed:
        return []
    blocked: list[dict[str, Any]] = []
    for index, raw_step in enumerate(steps, start=1):
        if not _step_requires_confirmation(raw_step or {}):
            continue
        blocked.append(
            {
                "step": index,
                "action": str((raw_step or {}).get("action", "")).strip().lower(),
                "selector": str((raw_step or {}).get("selector", "")).strip(),
            }
        )
    return blocked


def _step_requires_confirmation(step: dict[str, Any]) -> bool:
    action = str(step.get("action", "")).strip().lower()
    selector = str(step.get("selector", "")).strip().lower()
    if bool(step.get("risky") or step.get("requires_confirmation")):
        return True
    if action in {"submit", "download", "upload"}:
        return True
    risky_markers = ("delete", "remove", "purchase", "pay", "password", "token", "secret")
    return action in {"click", "fill"} and any(marker in selector for marker in risky_markers)


def _browser_action_record(
    *,
    index: int,
    action: str,
    selector: str,
    value: Any,
    url: str,
) -> dict[str, Any]:
    return {
        "step": index,
        "action": action,
        "selector": selector,
        "value": _redact_browser_value(selector, value),
        "url": url,
        "ts": int(time.time()),
    }


def _redact_browser_value(selector: str, value: Any) -> Any:
    if value is None:
        return None
    lowered = selector.lower()
    sensitive = ("password", "token", "secret", "authorization", "credit", "card")
    if any(marker in lowered for marker in sensitive):
        return "[REDACTED]"
    return str(value)


def _accessibility_snapshot(page: Any) -> dict[str, Any]:
    try:
        accessibility = getattr(page, "accessibility", None)
        if accessibility is not None:
            snapshot = accessibility.snapshot()
            if isinstance(snapshot, dict):
                return snapshot
    except Exception as exc:
        return {"error": str(exc)}
    return {"error": "accessibility snapshot unavailable"}

"""Outlook / Microsoft 365 MCP client for Ask My Life briefing enrichment.

Supports two server configurations:
- **Microsoft Agent 365 official servers** (Frontier preview):
    ``mcp_CalendarTools`` (calendar) + ``mcp_MailTools`` (mail) — separate servers
    hosted at ``https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/{name}``
    authenticated via Microsoft Entra ID bearer token.
- **Community alternatives** (e.g. ms-365-mcp-server, outlook-mcp) that expose
    ``search_emails`` / ``get_calendar`` / ``get_contact`` on a single server.

The client auto-detects which mode is active by probing available tool names at
runtime. Official Microsoft tool names are tried first; community names are used
as fallback. All failures are silently swallowed so the briefing still works from
vault data alone.

Configuration
-------------
In ``~/.config/secondbrain/config.yaml``:

    mcp_servers:
      # Outlook Calendar (both official and community paths)
      - name: mcp_CalendarTools
        transport: streamable_http
        url: "https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/mcp_CalendarTools"
        enabled: true
        auth_token_env: OUTLOOK_MCP_TOKEN

      # Outlook Mail — only needed for the official Microsoft path
      # Community servers handle mail on the same server as calendar.
      - name: mcp_MailTools
        transport: streamable_http
        url: "https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/mcp_MailTools"
        enabled: true
        auth_token_env: OUTLOOK_MCP_TOKEN   # same Entra ID token

Microsoft Agent 365 tool names (official)
-----------------------------------------
Calendar server (``mcp_CalendarTools``):
- ``mcp_CalendarTools_graph_listCalendarView``  → {startDateTime, endDateTime}
- ``mcp_CalendarTools_graph_listEvents``        → {startDateTime?, endDateTime?, top?}
- ``mcp_CalendarTools_graph_getSchedule``       → {schedules, startTime, endTime}

Mail server (``mcp_MailTools``):
- ``mcp_MailTools_graph_mail_searchMessages``   → {requests: [{entityTypes, query, size}]}
- ``mcp_MailTools_graph_mail_listSent``         → {top?, filter?, search?}

Community tool names (fallback):
- ``get_calendar``   → {days_ahead?, include_past_days?}
- ``search_emails``  → {query, max_results}
- ``get_contact``    → {name_or_email}
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_CALENDAR_SERVER = "mcp_CalendarTools"
_DEFAULT_MAIL_SERVER = "mcp_MailTools"

# ── Official Microsoft tool names ─────────────────────────────────────────────
_MS_CALENDAR_TOOLS = {
    "list_view": "mcp_CalendarTools_graph_listCalendarView",
    "list_events": "mcp_CalendarTools_graph_listEvents",
}
_MS_MAIL_TOOLS = {
    "search": "mcp_MailTools_graph_mail_searchMessages",
    "list_sent": "mcp_MailTools_graph_mail_listSent",
}


@dataclass
class OutlookContext:
    """Structured context returned from Outlook MCP."""

    emails: list[dict[str, Any]] = field(default_factory=list)
    """Recent email snippets: [{subject, from, date, snippet, ...}]"""

    calendar_events: list[dict[str, Any]] = field(default_factory=list)
    """Upcoming calendar events: [{title, start, end, attendees, ...}]"""

    contact: dict[str, Any] = field(default_factory=dict)
    """Contact profile: {name, email, title, department, ...}"""

    source: str = "outlook_mcp"

    def is_empty(self) -> bool:
        return not (self.emails or self.calendar_events or self.contact)

    def to_facts_block(self) -> str:
        """Render as a plain-text block suitable for injection into a prompt."""
        lines: list[str] = []

        if self.contact:
            name = self.contact.get("name", "")
            title = self.contact.get("title", "")
            dept = self.contact.get("department", "")
            email = self.contact.get("email", "")
            lines.append(
                f"[outlook/contact] {name}"
                + (f" — {title}" if title else "")
                + (f", {dept}" if dept else "")
                + (f" <{email}>" if email else "")
            )

        if self.calendar_events:
            lines.append("\n[outlook/calendar — upcoming]")
            for ev in self.calendar_events[:5]:
                title = ev.get("title", ev.get("subject", ""))
                start = ev.get("start", "")
                attendees = ", ".join(ev.get("attendees", [])[:4])
                lines.append(
                    f"  • {start} — {title}" + (f" (with {attendees})" if attendees else "")
                )

        if self.emails:
            lines.append("\n[outlook/recent-emails]")
            for em in self.emails[:5]:
                subj = em.get("subject", "")
                sender = em.get("from", "")
                date = em.get("date", "")
                snippet = em.get("snippet", em.get("body_preview", ""))[:200]
                lines.append(f"  • {date} | {sender} → {subj}")
                if snippet:
                    lines.append(f"    {snippet}")

        return "\n".join(lines)


class OutlookMCPClient:
    """Thin client around MCPHost for Outlook / Microsoft 365 context.

    Supports both the official Microsoft Agent 365 MCP servers (separate
    ``mcp_CalendarTools`` and ``mcp_MailTools`` servers) and community
    alternatives that expose all tools on a single server.

    Auto-detects the server type by probing available tool names at runtime.
    """

    def __init__(
        self,
        host: Any,  # brain.adapters.mcp.host.MCPHost  (calendar / community)
        *,
        server_name: str = _DEFAULT_CALENDAR_SERVER,
        mail_host: Any | None = None,  # separate host for mcp_MailTools (official MS)
        mail_server_name: str = _DEFAULT_MAIL_SERVER,
    ):
        self._host = host
        self._server = server_name
        self._mail_host = mail_host
        self._mail_server = mail_server_name
        self._available_tools: set[str] | None = None  # calendar server
        self._available_mail_tools: set[str] | None = None  # mail server

    # ── Public API ────────────────────────────────────────────────────────────

    def fetch_context(
        self,
        *,
        query: str,
        person_name: str = "",
        days_ahead: int = 7,
        max_emails: int = 10,
    ) -> OutlookContext:
        """Fetch Outlook context relevant to the moment prompt."""
        search_query = person_name or query

        emails = self._search_emails(search_query, max_results=max_emails)
        calendar = self._get_calendar(days_ahead=days_ahead)
        contact = self._get_contact(person_name) if person_name else {}

        return OutlookContext(
            emails=emails,
            calendar_events=calendar,
            contact=contact,
        )

    # ── Tool probing ──────────────────────────────────────────────────────────

    def _tools(self) -> set[str]:
        """Available tools on the calendar/community server."""
        if self._available_tools is None:
            try:
                tool_map = self._host.list_tools(self._server)
                self._available_tools = {t.name for t in tool_map.get(self._server, [])}
            except Exception as exc:
                logger.debug("outlook_mcp: could not list tools from %s: %s", self._server, exc)
                self._available_tools = set()
        return self._available_tools

    def _mail_tools(self) -> set[str]:
        """Available tools on the mail server (official MS path)."""
        if self._available_mail_tools is None:
            if self._mail_host is None:
                self._available_mail_tools = set()
                return self._available_mail_tools
            try:
                tool_map = self._mail_host.list_tools(self._mail_server)
                self._available_mail_tools = {t.name for t in tool_map.get(self._mail_server, [])}
            except Exception as exc:
                logger.debug(
                    "outlook_mcp: could not list mail tools from %s: %s",
                    self._mail_server,
                    exc,
                )
                self._available_mail_tools = set()
        return self._available_mail_tools

    # ── Low-level call ────────────────────────────────────────────────────────

    def _call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call a tool on the calendar/community server."""
        if tool_name not in self._tools():
            logger.debug("outlook_mcp: tool %r not available on %s", tool_name, self._server)
            return {}
        try:
            result = self._host.call_tool(
                server=self._server,
                tool_name=tool_name,
                arguments=arguments,
            )
            if result.ok:
                return result.output
            logger.debug(
                "outlook_mcp: tool %r error %s: %s",
                tool_name,
                result.error_code,
                result.error_message,
            )
            return {}
        except Exception as exc:
            logger.debug("outlook_mcp: call to %r failed: %s", tool_name, exc)
            return {}

    def _call_mail(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call a tool on the mail server (official MS path)."""
        if self._mail_host is None or tool_name not in self._mail_tools():
            return {}
        try:
            result = self._mail_host.call_tool(
                server=self._mail_server,
                tool_name=tool_name,
                arguments=arguments,
            )
            if result.ok:
                return result.output
            return {}
        except Exception as exc:
            logger.debug("outlook_mcp: mail call to %r failed: %s", tool_name, exc)
            return {}

    # ── Email search ──────────────────────────────────────────────────────────

    def _search_emails(self, query: str, *, max_results: int) -> list[dict[str, Any]]:
        # Path 1 — Official Microsoft: mcp_MailTools server
        if _MS_MAIL_TOOLS["search"] in self._mail_tools():
            out = self._call_mail(
                _MS_MAIL_TOOLS["search"],
                {
                    "requests": [
                        {
                            "entityTypes": ["message"],
                            "query": {"queryString": query},
                            "from": 0,
                            "size": max_results,
                        }
                    ]
                },
            )
            emails = self._normalize_ms_mail_search(out)
            if emails:
                return emails

        # Path 2 — Community: search_emails on calendar/community server
        out = self._call("search_emails", {"query": query, "max_results": max_results})
        emails = out.get("emails", out.get("results", out.get("messages", [])))
        return emails if isinstance(emails, list) else []

    def _normalize_ms_mail_search(self, out: dict[str, Any]) -> list[dict[str, Any]]:
        """Normalize Microsoft Graph Search API mail response to internal format."""
        # Response shape: {value: [{hitsContainers: [{hits: [{resource: {...}}]}]}]}
        results = []
        for container_group in out.get("value", []):
            for container in container_group.get("hitsContainers", []):
                for hit in container.get("hits", []):
                    resource = hit.get("resource", {})
                    if not resource:
                        continue
                    sender_obj = resource.get("from", resource.get("sender", {}))
                    sender_email = (
                        sender_obj.get("emailAddress", {}).get("address", "")
                        if isinstance(sender_obj, dict)
                        else str(sender_obj)
                    )
                    results.append(
                        {
                            "subject": resource.get("subject", ""),
                            "from": sender_email,
                            "date": resource.get(
                                "receivedDateTime", resource.get("sentDateTime", "")
                            )[:10],
                            "snippet": resource.get("bodyPreview", ""),
                        }
                    )
        return results

    # ── Calendar ──────────────────────────────────────────────────────────────

    def _get_calendar(self, *, days_ahead: int) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        start_dt = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        end_dt = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Path 1 — Official Microsoft: listCalendarView
        if _MS_CALENDAR_TOOLS["list_view"] in self._tools():
            out = self._call(
                _MS_CALENDAR_TOOLS["list_view"],
                {"startDateTime": start_dt, "endDateTime": end_dt},
            )
            events = self._normalize_ms_events(out.get("value", []))
            if events:
                return events

        # Path 1b — Official Microsoft: listEvents
        if _MS_CALENDAR_TOOLS["list_events"] in self._tools():
            out = self._call(
                _MS_CALENDAR_TOOLS["list_events"],
                {"startDateTime": start_dt, "endDateTime": end_dt, "top": 10},
            )
            events = self._normalize_ms_events(out.get("value", []))
            if events:
                return events

        # Path 2 — Community
        out = self._call("get_calendar", {"days_ahead": days_ahead, "include_past_days": 1})
        events = out.get("events", out.get("calendar_events", out.get("items", [])))
        return events if isinstance(events, list) else []

    def _normalize_ms_events(self, raw: list[Any]) -> list[dict[str, Any]]:
        """Normalize Microsoft Graph event objects to internal format."""
        events = []
        for ev in raw:
            if not isinstance(ev, dict):
                continue
            start = ev.get("start", {})
            start_str = (
                start.get("dateTime", "")[:16].replace("T", " ")
                if isinstance(start, dict)
                else str(start)[:16]
            )
            attendees = [
                a.get("emailAddress", {}).get("address", "")
                for a in ev.get("attendees", [])
                if isinstance(a, dict)
            ]
            events.append(
                {
                    "title": ev.get("subject", ev.get("title", "")),
                    "start": start_str,
                    "attendees": [a for a in attendees if a],
                }
            )
        return events

    # ── Contact lookup ────────────────────────────────────────────────────────

    def _get_contact(self, name_or_email: str) -> dict[str, Any]:
        # Only available on community servers; official MS uses UserProfile MCP
        out = self._call("get_contact", {"name_or_email": name_or_email})
        return out.get("contact", out) if out else {}


# ── Factory ───────────────────────────────────────────────────────────────────


def build_outlook_client_from_config(
    settings: Any,
    *,
    calendar_server_name: str = _DEFAULT_CALENDAR_SERVER,
    mail_server_name: str = _DEFAULT_MAIL_SERVER,
) -> OutlookMCPClient | None:
    """Build an ``OutlookMCPClient`` from SecondBrain settings.

    Looks for ``mcp_CalendarTools`` (calendar) and optionally ``mcp_MailTools``
    (mail — official Microsoft path only) in ``mcp_servers``.

    Returns ``None`` if the calendar server is disabled or not configured.

    Official Microsoft Agent 365 path
    ----------------------------------
    Requires joining the Frontier preview program. Config example::

        mcp_servers:
          - name: mcp_CalendarTools
            transport: streamable_http
            url: "https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/mcp_CalendarTools"
            enabled: true
            auth_token_env: OUTLOOK_MCP_TOKEN   # Entra ID bearer token

          - name: mcp_MailTools
            transport: streamable_http
            url: "https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/mcp_MailTools"
            enabled: true
            auth_token_env: OUTLOOK_MCP_TOKEN

    Community alternative path
    --------------------------
    Works for personal Microsoft accounts. Run a local MCP server that wraps
    Microsoft Graph API, e.g.::

        npx ms-365-mcp-server   # https://github.com/Softeria/ms-365-mcp-server

    Then configure::

        mcp_servers:
          - name: mcp_CalendarTools
            transport: streamable_http
            url: "http://localhost:3000/mcp/"
            enabled: true
            auth_token_env: MS365_MCP_TOKEN   # token from the community server
    """
    try:
        from brain.mcp.client import build_mcp_host
        from brain.mcp.registry import MCPServerRegistry

        registry = MCPServerRegistry.from_settings(settings)

        cal_server = registry.get(calendar_server_name)
        if cal_server is None:
            logger.debug("outlook_mcp: no config entry for %r", calendar_server_name)
            return None

        if not cal_server.enabled or not cal_server.url:
            logger.debug(
                "outlook_mcp: %r is %s — skipping",
                calendar_server_name,
                "disabled" if not cal_server.enabled else "has no URL",
            )
            return None

        cal_host = build_mcp_host(settings, server_ids=[calendar_server_name])

        # Optional: separate mail server (official Microsoft path)
        mail_host = None
        mail_server = registry.get(mail_server_name)
        if mail_server:
            if mail_server.enabled and mail_server.url:
                try:
                    mail_host = build_mcp_host(settings, server_ids=[mail_server_name])
                    logger.debug("outlook_mcp: mail server %r connected", mail_server_name)
                except Exception as exc:
                    logger.debug("outlook_mcp: mail host construction failed: %s", exc)

        return OutlookMCPClient(
            cal_host,
            server_name=calendar_server_name,
            mail_host=mail_host,
            mail_server_name=mail_server_name,
        )

    except Exception as exc:
        logger.debug("outlook_mcp: client construction failed (non-fatal): %s", exc)
        return None

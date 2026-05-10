"""SharePoint / OneDrive (ODSP) MCP client for Ask My Life briefing enrichment.

Supports two server configurations:
- **Microsoft Agent 365 official server** (Frontier preview):
    ``mcp_ODSPRemoteServer`` — hosted at
    ``https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/mcp_ODSPRemoteServer``
    authenticated via Microsoft Entra ID bearer token.
- **Community alternatives** that expose ``search_documents`` / ``get_recent_files``
    on the same server.

The client auto-detects which mode is active by probing available tool names.

Microsoft Agent 365 tool names (official, mcp_ODSPRemoteServer)
---------------------------------------------------------------
- ``findFileOrFolder``               → {searchQuery}           → DriveItem list
- ``findSite``                       → {searchQuery?}          → site list
- ``getFolderChildren``              → {documentLibraryId, parentFolderId?}
- ``getFileOrFolderMetadata``        → {FileOrFolderId, documentLibraryId}
- ``listDocumentLibrariesInSite``    → {siteId?}

Community tool names (fallback)
--------------------------------
- ``search_documents``   → {query, max_results, site?}
- ``get_recent_files``   → {max_results?}

Configuration
-------------
In ``~/.config/secondbrain/config.yaml``:

    mcp_servers:
      - name: mcp_ODSPRemoteServer
        transport: streamable_http
        url: "https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/mcp_ODSPRemoteServer"
        enabled: true
        auth_token_env: SHAREPOINT_MCP_TOKEN   # same Entra ID token as Outlook

For the community alternative, run a local MCP server (e.g. ms-365-mcp-server)
and point the URL at it with a local token.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_SERVER = "mcp_ODSPRemoteServer"

# ── Official Microsoft tool names ─────────────────────────────────────────────
_MS_SP_TOOLS = {
    "find_file": "findFileOrFolder",
    "find_site": "findSite",
    "folder_children": "getFolderChildren",
    "list_libraries": "listDocumentLibrariesInSite",
}


@dataclass
class SharePointContext:
    """Structured context returned from SharePoint / OneDrive MCP."""

    documents: list[dict[str, Any]] = field(default_factory=list)
    """Matching documents: [{title, url, snippet, modified_by, modified_at, ...}]"""

    recent_files: list[dict[str, Any]] = field(default_factory=list)
    """Recently modified/accessed files: [{name, url, modified_at, ...}]"""

    source: str = "sharepoint_mcp"

    def is_empty(self) -> bool:
        return not (self.documents or self.recent_files)

    def to_facts_block(self) -> str:
        """Render as a plain-text block suitable for injection into a prompt."""
        lines: list[str] = []

        if self.documents:
            lines.append("[sharepoint/search-results]")
            for doc in self.documents[:6]:
                title = doc.get("title", doc.get("name", ""))
                url = doc.get("url", doc.get("path", ""))
                snippet = doc.get("snippet", doc.get("summary", ""))[:300]
                modified = doc.get("modified_at", doc.get("last_modified", ""))
                author = doc.get("modified_by", doc.get("author", ""))
                lines.append(
                    f"  [{title}]"
                    + (f" — {author}" if author else "")
                    + (f" ({modified})" if modified else "")
                )
                if snippet:
                    lines.append(f"    {snippet}")
                if url:
                    lines.append(f"    source: {url}")

        if self.recent_files:
            lines.append("\n[sharepoint/recent-files]")
            for f in self.recent_files[:5]:
                name = f.get("name", f.get("title", ""))
                modified = f.get("modified_at", f.get("last_modified", ""))
                url = f.get("url", "")
                lines.append(
                    f"  • {name}"
                    + (f" ({modified})" if modified else "")
                    + (f" — {url}" if url else "")
                )

        return "\n".join(lines)


class SharePointMCPClient:
    """Thin client around MCPHost for SharePoint / OneDrive context.

    Supports both the official Microsoft Agent 365 MCP server
    (``mcp_ODSPRemoteServer``) and community alternatives.
    """

    def __init__(
        self,
        host: Any,  # brain.adapters.mcp.host.MCPHost
        *,
        server_name: str = _DEFAULT_SERVER,
    ):
        self._host = host
        self._server = server_name
        self._available_tools: set[str] | None = None

    # ── Public API ────────────────────────────────────────────────────────────

    def fetch_context(
        self,
        *,
        query: str,
        site: str = "",
        max_docs: int = 8,
        include_recent: bool = True,
    ) -> SharePointContext:
        """Fetch SharePoint context relevant to the moment prompt."""
        documents = self._search_documents(query, site=site, max_results=max_docs)
        recent: list[dict[str, Any]] = []
        if include_recent:
            recent = self._get_recent_files(max_results=5)

        return SharePointContext(
            documents=documents,
            recent_files=recent,
        )

    # ── Tool probing ──────────────────────────────────────────────────────────

    def _tools(self) -> set[str]:
        if self._available_tools is None:
            try:
                tool_map = self._host.list_tools(self._server)
                self._available_tools = {t.name for t in tool_map.get(self._server, [])}
            except Exception as exc:
                logger.debug("sharepoint_mcp: could not list tools from %s: %s", self._server, exc)
                self._available_tools = set()
        return self._available_tools

    def _call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool_name not in self._tools():
            logger.debug("sharepoint_mcp: tool %r not available on %s", tool_name, self._server)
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
                "sharepoint_mcp: tool %r error %s: %s",
                tool_name,
                result.error_code,
                result.error_message,
            )
            return {}
        except Exception as exc:
            logger.debug("sharepoint_mcp: call to %r failed: %s", tool_name, exc)
            return {}

    # ── Document search ───────────────────────────────────────────────────────

    def _search_documents(
        self,
        query: str,
        *,
        site: str = "",
        max_results: int,
    ) -> list[dict[str, Any]]:
        # Path 1 — Official Microsoft: findFileOrFolder (name/keyword search)
        if _MS_SP_TOOLS["find_file"] in self._tools():
            out = self._call(_MS_SP_TOOLS["find_file"], {"searchQuery": query})
            docs = self._normalize_ms_drive_items(out)
            if docs:
                return docs[:max_results]

        # Path 2 — Community: search_documents
        args: dict[str, Any] = {"query": query, "max_results": max_results}
        if site:
            args["site"] = site
        out = self._call("search_documents", args)
        docs = out.get("documents", out.get("results", out.get("items", [])))
        return docs if isinstance(docs, list) else []

    def _normalize_ms_drive_items(self, out: dict[str, Any]) -> list[dict[str, Any]]:
        """Normalize Microsoft Graph DriveItem objects to internal format."""
        # Response shape from findFileOrFolder: {DriveItems: [{name, id, webUrl,
        #   lastModifiedDateTime, lastModifiedBy: {user: {displayName}}, ...}]}
        raw = out.get("DriveItems", out.get("value", out.get("items", [])))
        results = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            modified_by = ""
            lm_by = item.get("lastModifiedBy", {})
            if isinstance(lm_by, dict):
                modified_by = lm_by.get("user", {}).get("displayName", "")
            results.append(
                {
                    "title": item.get("name", item.get("displayName", "")),
                    "url": item.get("webUrl", item.get("url", "")),
                    "snippet": "",  # DriveItem metadata doesn't include content snippets
                    "modified_by": modified_by,
                    "modified_at": item.get("lastModifiedDateTime", "")[:10],
                }
            )
        return results

    # ── Recent files ──────────────────────────────────────────────────────────

    def _get_recent_files(self, *, max_results: int = 5) -> list[dict[str, Any]]:
        # Path 1 — Official Microsoft: getFolderChildren on OneDrive root
        if _MS_SP_TOOLS["folder_children"] in self._tools():
            out = self._call(
                _MS_SP_TOOLS["folder_children"],
                {"documentLibraryId": "me", "parentFolderId": "root"},
            )
            items = self._normalize_ms_drive_items(out)
            if items:
                return items[:max_results]

        # Path 2 — Community: get_recent_files
        out = self._call("get_recent_files", {"max_results": max_results})
        files = out.get("files", out.get("results", out.get("items", [])))
        return files if isinstance(files, list) else []


# ── Factory ───────────────────────────────────────────────────────────────────


def build_sharepoint_client_from_config(
    settings: Any,
    *,
    server_name: str = _DEFAULT_SERVER,
) -> SharePointMCPClient | None:
    """Build a ``SharePointMCPClient`` from SecondBrain settings.

    Returns ``None`` if the server is disabled or not configured.

    Official Microsoft Agent 365 path
    ----------------------------------
    Requires Frontier preview access. Config example::

        mcp_servers:
          - name: mcp_ODSPRemoteServer
            transport: streamable_http
            url: "https://agent365.svc.cloud.microsoft/mcp/environments/{envId}/servers/mcp_ODSPRemoteServer"
            enabled: true
            auth_token_env: SHAREPOINT_MCP_TOKEN

    Set the environment variable::

        export SHAREPOINT_MCP_TOKEN="Bearer eyJ..."   # Entra ID token

    Community alternative
    ---------------------
    Run a community MCP server locally::

        npx ms-365-mcp-server   # https://github.com/Softeria/ms-365-mcp-server

        mcp_servers:
          - name: mcp_ODSPRemoteServer
            transport: streamable_http
            url: "http://localhost:3000/mcp/"
            enabled: true
    """
    try:
        from brain.mcp.client import build_mcp_host
        from brain.mcp.registry import MCPServerRegistry

        registry = MCPServerRegistry.from_settings(settings)
        server = registry.get(server_name)
        if server is None:
            logger.debug("sharepoint_mcp: no config entry for server %r", server_name)
            return None

        if not server.enabled or not server.url:
            logger.debug(
                "sharepoint_mcp: server %r is %s — skipping",
                server_name,
                "disabled" if not server.enabled else "has no URL",
            )
            return None

        host = build_mcp_host(settings, server_ids=[server_name])
        return SharePointMCPClient(host, server_name=server_name)

    except Exception as exc:
        logger.debug("sharepoint_mcp: client construction failed (non-fatal): %s", exc)
        return None

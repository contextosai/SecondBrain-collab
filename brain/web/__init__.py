"""Web integrations."""

from .adk_search import ADKSearchClient, WebSearchResult, WebSearchUnavailableError

__all__ = ["ADKSearchClient", "WebSearchResult", "WebSearchUnavailableError"]

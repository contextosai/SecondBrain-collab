from __future__ import annotations

from datetime import UTC, datetime

from brain.apple.mcp_server import _dispatch_tool
from brain.apple.providers.native import (
    _get_message_script,
    _list_mailboxes_script,
    _search_mail_script,
)


class _FakeNativeProvider:
    def __init__(self) -> None:
        self.last_search_args: dict[str, object] | None = None
        self.last_reminder_args: dict[str, object] | None = None

    def list_mailboxes(self, *, account: str | None = None):
        return []

    def search_mail(
        self,
        query: str,
        *,
        account: str | None = None,
        mailbox: str | None = None,
        unread_only: bool | None = None,
        flagged_only: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 20,
    ):
        self.last_search_args = {
            "query": query,
            "account": account,
            "mailbox": mailbox,
            "unread_only": unread_only,
            "flagged_only": flagged_only,
            "sender": sender,
            "subject": subject,
            "date_from": date_from,
            "date_to": date_to,
            "limit": limit,
        }
        return []

    def list_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        include_completed: bool = False,
        due_before: datetime | None = None,
        limit: int = 20,
    ):
        self.last_reminder_args = {
            "list_names": list_names,
            "include_completed": include_completed,
            "due_before": due_before,
            "limit": limit,
        }
        return []

    def get_reminder(self, identifier: str):
        self.last_reminder_args = {"identifier": identifier}
        return None


def test_search_mail_script_is_null_safe_for_mail_collections() -> None:
    script = _search_mail_script(
        query="review prep",
        account=None,
        mailbox=None,
        unread_only=True,
        flagged_only=None,
        sender=None,
        subject=None,
        date_from=datetime.now(UTC),
        date_to=None,
        limit=10,
        preferred_accounts=(),
        body_preview_limit=280,
    )
    assert "function ensureArray(value)" in script
    assert "var accounts = ensureArray(Mail.accounts());" in script
    assert "ensureArray(accountObj.mailboxes()).forEach(function(box)" in script
    assert "messages = ensureArray(box.messages());" in script


def test_get_message_script_is_null_safe_for_mail_collections() -> None:
    script = _get_message_script(identifier="Work/Inbox/123", body_preview_limit=280)
    assert "function ensureArray(value)" in script
    assert "var accounts = ensureArray(Mail.accounts());" in script
    assert "var mailboxes = ensureArray(accountObj.mailboxes());" in script
    assert "messages = ensureArray(box.messages());" in script


def test_list_mailboxes_script_is_null_safe_for_mail_collections() -> None:
    script = _list_mailboxes_script(account=None, preferred_accounts=("Work Exchange",))
    assert "function ensureArray(value)" in script
    assert "var accounts = ensureArray(Mail.accounts());" in script
    assert "ensureArray(accountObj.mailboxes()).forEach(function(box)" in script


def test_mcp_server_search_mail_schema_includes_flagged_only() -> None:
    """Regression: flagged_only must be in the search_mail tool schema so MCP clients can pass it."""  # noqa: E501
    from brain.apple.mcp_server import TOOL_DEFS

    search_tool = next(t for t in TOOL_DEFS if t["name"] == "search_mail")
    properties = search_tool["inputSchema"]["properties"]
    assert "flagged_only" in properties, "flagged_only missing from search_mail tool schema"


def test_mcp_server_search_mail_forwards_flagged_only() -> None:
    provider = _FakeNativeProvider()
    payload = _dispatch_tool(
        provider,  # type: ignore[arg-type]
        "search_mail",
        {
            "query": "follow up",
            "flagged_only": True,
            "unread_only": True,
            "limit": 5,
        },
    )
    assert payload == {"messages": []}
    assert provider.last_search_args is not None
    assert provider.last_search_args["flagged_only"] is True
    assert provider.last_search_args["unread_only"] is True
    assert provider.last_search_args["limit"] == 5


def test_mcp_server_list_reminders_schema_present() -> None:
    from brain.apple.mcp_server import TOOL_DEFS

    reminder_tool = next(t for t in TOOL_DEFS if t["name"] == "list_reminders")
    properties = reminder_tool["inputSchema"]["properties"]
    assert "include_completed" in properties
    assert "due_before" in properties


def test_mcp_server_list_reminders_forwards_filters() -> None:
    provider = _FakeNativeProvider()
    payload = _dispatch_tool(
        provider,  # type: ignore[arg-type]
        "list_reminders",
        {
            "list_names": ["Personal"],
            "include_completed": True,
            "due_before": "2026-03-31T00:00:00+00:00",
            "limit": 10,
        },
    )
    assert payload == {"reminders": []}
    assert provider.last_reminder_args is not None
    assert provider.last_reminder_args["list_names"] == ["Personal"]
    assert provider.last_reminder_args["include_completed"] is True
    assert provider.last_reminder_args["limit"] == 10


def test_mcp_server_get_reminder_forwards_identifier() -> None:
    provider = _FakeNativeProvider()
    payload = _dispatch_tool(
        provider,  # type: ignore[arg-type]
        "get_reminder",
        {"identifier": "Personal/rem_1"},
    )
    assert payload == {"reminder": None}
    assert provider.last_reminder_args == {"identifier": "Personal/rem_1"}

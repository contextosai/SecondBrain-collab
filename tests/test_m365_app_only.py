"""Hermetic tests for the Microsoft 365 connector's app-only additions.

No network: covers the ``/users/{upn}`` targeting, client-credentials guard,
and that an enriched mail row surfaces the fields the Outcome Factory needs.
"""

from __future__ import annotations

from unittest.mock import patch

from brain.connectors import teams_tokens
from brain.connectors.cache import ConnectorCache
from brain.connectors.microsoft365 import Microsoft365Connector, _mail_to_item
from brain.connectors.teams_tokens import TeamsTokenResolution


def test_user_root_app_only_vs_me() -> None:
    # Delegated (no mailbox) ⇒ /me; app-only (mailbox set) ⇒ /users/{upn}.
    assert Microsoft365Connector()._user_root() == "/me"
    conn = Microsoft365Connector(auth_provider="client_secret", mailbox="operator@example.com")
    assert conn._user_root() == "/users/operator%40example.com"


def test_client_secret_provider_is_allowed() -> None:
    assert teams_tokens.normalize_auth_provider("client_secret") == "client_secret"
    assert teams_tokens.normalize_auth_provider("client-secret") == "client_secret"


def test_client_credentials_incomplete_is_missing() -> None:
    # No network call when creds are incomplete — guard returns 'missing'.
    res = teams_tokens.fetch_client_credentials_token(client_id="", client_secret="", tenant="")
    assert res.token == "" and res.source == "missing"


def test_mail_to_item_carries_triage_fields() -> None:
    row = {
        "id": "1",
        "subject": "Re: pilot",
        "bodyPreview": "can you review?",
        "from": {"emailAddress": {"address": "cl@example.com", "name": "Casey Lee"}},
        "toRecipients": [{"emailAddress": {"address": "you@example.com", "name": "You"}}],
        "receivedDateTime": "2026-05-26T09:00:00Z",
        "isRead": False,
        "importance": "high",
        "flag": {"flagStatus": "flagged"},
        "conversationId": "abc",
        "webLink": "https://outlook/x",
    }
    item = _mail_to_item(row, folder_id="inbox")
    md = item.metadata
    assert md["is_read"] is False
    assert md["flag_status"] == "flagged"
    assert md["web_link"] == "https://outlook/x"
    assert any("you@example.com" in r for r in md["to_recipients"])
    assert md["body_preview"] == "can you review?"


def test_app_only_token_is_cached_across_calls(tmp_path) -> None:
    """Second ``_resolve_token`` within TTL must not re-hit the IdP.

    Asserted by counting calls into ``resolve_teams_token`` — the cache
    short-circuits before that call is made on the second invocation.
    """

    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=3600.0)
    conn = Microsoft365Connector(
        auth_provider="client_secret",
        mailbox="operator@example.com",
        client_secret="dummy-secret",
        cache=cache,
    )
    fake = TeamsTokenResolution(token="AT", source="client_secret", detail="", expires_in_s=3600)
    with patch("brain.connectors.microsoft365.resolve_teams_token", return_value=fake) as mocked:
        first = conn._resolve_token()
        second = conn._resolve_token()
    assert first.token == "AT"
    assert second.token == "AT"
    # First call hits the IdP; second is served from the in-memory cache.
    assert mocked.call_count == 1


def test_app_only_token_cache_survives_new_connector(tmp_path) -> None:
    """Cache row reaches a freshly constructed connector via the on-disk tier."""

    cache_a = ConnectorCache(cache_dir=tmp_path, default_ttl_s=3600.0)
    conn_a = Microsoft365Connector(
        auth_provider="client_secret",
        mailbox="operator@example.com",
        client_secret="dummy-secret",
        cache=cache_a,
    )
    fake = TeamsTokenResolution(token="AT", source="client_secret", detail="", expires_in_s=3600)
    with patch("brain.connectors.microsoft365.resolve_teams_token", return_value=fake) as mocked:
        conn_a._resolve_token()
        cache_b = ConnectorCache(cache_dir=tmp_path, default_ttl_s=3600.0)
        conn_b = Microsoft365Connector(
            auth_provider="client_secret",
            mailbox="operator@example.com",
            client_secret="dummy-secret",
            cache=cache_b,
        )
        assert conn_b._resolve_token().token == "AT"
    assert mocked.call_count == 1


def test_delegated_flow_token_is_not_cached(tmp_path) -> None:
    """Delegated tokens have refresh-token machinery; we must not cache them."""

    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=3600.0)
    # No mailbox + no client_secret ⇒ delegated path, token_cache_key is None.
    conn = Microsoft365Connector(cache=cache)
    assert conn._token_cache_key() is None
    fake = TeamsTokenResolution(token="AT", source="env", expires_in_s=0)
    with patch("brain.connectors.microsoft365.resolve_teams_token", return_value=fake) as mocked:
        conn._resolve_token()
        conn._resolve_token()
    # Both calls go through — no caching for delegated flow.
    assert mocked.call_count == 2


def test_cached_directory_call_short_circuits_second_call(tmp_path) -> None:
    """Directory-style lookups are cached transparently via cached_directory_call."""

    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=3600.0)
    conn = Microsoft365Connector(
        auth_provider="client_secret",
        mailbox="operator@example.com",
        client_secret="dummy-secret",
        cache=cache,
    )
    with patch.object(
        Microsoft365Connector,
        "_graph_json",
        return_value={"value": [{"id": "mb1"}]},
    ) as graph_mock:
        a = conn.cached_directory_call("mailboxes", path="/users")
        b = conn.cached_directory_call("mailboxes", path="/users")
    assert a == b == {"value": [{"id": "mb1"}]}
    assert graph_mock.call_count == 1

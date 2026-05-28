"""Hermetic tests for :mod:`brain.connectors.oauth_flow`."""

from __future__ import annotations

import asyncio

import pytest

from brain.connectors.oauth_flow import (
    OAuthFlowManager,
    OAuthFlowState,
    get_default_oauth_flow_manager,
    reset_default_oauth_flow_manager,
)


# ---------------------------------------------------------------------------
# start()
# ---------------------------------------------------------------------------


def test_start_requires_provider() -> None:
    manager = OAuthFlowManager()
    with pytest.raises(ValueError):
        manager.start("", ["s"], authorize_url="https://x")


def test_start_requires_authorize_url() -> None:
    manager = OAuthFlowManager()
    with pytest.raises(ValueError):
        manager.start("m365", ["s"], authorize_url="")


def test_start_rejects_duplicate_request_id() -> None:
    manager = OAuthFlowManager()
    manager.start("m365", [], authorize_url="https://x", request_id="r1")
    with pytest.raises(ValueError):
        manager.start("m365", [], authorize_url="https://x", request_id="r1")


def test_start_populates_public_dict() -> None:
    manager = OAuthFlowManager()
    req = manager.start(
        "m365",
        ["Mail.Read"],
        authorize_url="https://login/auth",
        user_code="ABCD",
        verification_uri="https://login/verify",
    )
    pub = req.to_public_dict()
    assert pub["provider"] == "m365"
    assert pub["user_code"] == "ABCD"
    assert pub["verification_uri"] == "https://login/verify"
    assert pub["state"] == "pending"
    assert "request_id" in pub


# ---------------------------------------------------------------------------
# deliver_token / wait_for_token
# ---------------------------------------------------------------------------


def test_happy_path_wait_for_token_returns_token() -> None:
    async def _run() -> dict | None:
        manager = OAuthFlowManager()
        req = manager.start("m365", ["s"], authorize_url="https://x", ttl_s=10.0)
        token = {"access_token": "AT", "expires_in": 3600}

        async def deliver_later() -> None:
            await asyncio.sleep(0.01)
            manager.deliver_token(req.request_id, token)

        asyncio.create_task(deliver_later())
        return await manager.wait_for_token(req.request_id, timeout=1.0)

    result = asyncio.run(_run())
    assert result == {"access_token": "AT", "expires_in": 3600}


def test_wait_for_token_returns_none_on_timeout() -> None:
    async def _run() -> dict | None:
        manager = OAuthFlowManager()
        req = manager.start("m365", ["s"], authorize_url="https://x", ttl_s=10.0)
        return await manager.wait_for_token(req.request_id, timeout=0.02)

    assert asyncio.run(_run()) is None


def test_wait_for_token_returns_none_on_denial() -> None:
    async def _run() -> dict | None:
        manager = OAuthFlowManager()
        req = manager.start("m365", ["s"], authorize_url="https://x", ttl_s=10.0)

        async def deny_later() -> None:
            await asyncio.sleep(0.01)
            manager.deny(req.request_id, "user said no")

        asyncio.create_task(deny_later())
        return await manager.wait_for_token(req.request_id, timeout=1.0)

    assert asyncio.run(_run()) is None


def test_wait_for_token_after_already_authorized_returns_token() -> None:
    async def _run() -> dict | None:
        manager = OAuthFlowManager()
        req = manager.start("m365", ["s"], authorize_url="https://x", ttl_s=10.0)
        manager.deliver_token(req.request_id, {"access_token": "AT"})
        # Late waiter — flow has already terminated.
        return await manager.wait_for_token(req.request_id, timeout=0.1)

    assert asyncio.run(_run()) == {"access_token": "AT"}


def test_wait_for_token_after_already_denied_returns_none() -> None:
    async def _run() -> dict | None:
        manager = OAuthFlowManager()
        req = manager.start("m365", ["s"], authorize_url="https://x", ttl_s=10.0)
        manager.deny(req.request_id, "nope")
        return await manager.wait_for_token(req.request_id, timeout=0.1)

    assert asyncio.run(_run()) is None


def test_concurrent_waiters_all_resolve_with_same_answer() -> None:
    async def _run() -> list[dict | None]:
        manager = OAuthFlowManager()
        req = manager.start("m365", ["s"], authorize_url="https://x", ttl_s=10.0)

        async def deliver_later() -> None:
            await asyncio.sleep(0.02)
            manager.deliver_token(req.request_id, {"access_token": "AT"})

        waiters = [
            asyncio.create_task(manager.wait_for_token(req.request_id, timeout=1.0))
            for _ in range(5)
        ]
        asyncio.create_task(deliver_later())
        return await asyncio.gather(*waiters)

    results = asyncio.run(_run())
    assert all(r == {"access_token": "AT"} for r in results)


def test_wait_for_unknown_request_id_raises_key_error() -> None:
    async def _run() -> None:
        manager = OAuthFlowManager()
        await manager.wait_for_token("nope", timeout=0.01)

    with pytest.raises(KeyError):
        asyncio.run(_run())


def test_deliver_token_unknown_raises_key_error() -> None:
    manager = OAuthFlowManager()
    with pytest.raises(KeyError):
        manager.deliver_token("nope", {"access_token": "AT"})


def test_deny_unknown_raises_key_error() -> None:
    manager = OAuthFlowManager()
    with pytest.raises(KeyError):
        manager.deny("nope", "x")


def test_deliver_token_is_idempotent_after_terminal() -> None:
    manager = OAuthFlowManager()
    req = manager.start("m365", [], authorize_url="https://x", ttl_s=10.0)
    manager.deliver_token(req.request_id, {"access_token": "first"})
    # Second call must not overwrite or raise.
    manager.deliver_token(req.request_id, {"access_token": "second"})
    assert manager.get(req.request_id).token == {"access_token": "first"}


# ---------------------------------------------------------------------------
# Expiry / cleanup
# ---------------------------------------------------------------------------


def test_pending_lists_only_pending_flows(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("brain.connectors.oauth_flow.time.monotonic", lambda: clock[0])
    manager = OAuthFlowManager()
    req_a = manager.start("m365", [], authorize_url="https://x", ttl_s=100.0, request_id="a")
    req_b = manager.start("m365", [], authorize_url="https://x", ttl_s=100.0, request_id="b")
    manager.deliver_token(req_b.request_id, {"access_token": "AT"})
    assert [r.request_id for r in manager.pending()] == [req_a.request_id]


def test_cleanup_expired_drops_only_past_deadline(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("brain.connectors.oauth_flow.time.monotonic", lambda: clock[0])
    manager = OAuthFlowManager()
    short = manager.start("m365", [], authorize_url="https://x", ttl_s=1.0, request_id="short")
    long_lived = manager.start(  # noqa: F841 - asserted via manager.get below
        "m365", [], authorize_url="https://x", ttl_s=10000.0, request_id="long"
    )
    # Authorize the short one so it's terminal but its deadline isn't reached yet.
    manager.deliver_token(short.request_id, {"access_token": "AT"})
    assert manager.cleanup_expired() == 0  # short still recent
    # Advance past short's deadline.
    clock[0] = 1005.0
    assert manager.cleanup_expired() == 1
    assert manager.get("short") is None
    assert manager.get("long") is not None


def test_get_marks_expired_lazily(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("brain.connectors.oauth_flow.time.monotonic", lambda: clock[0])
    manager = OAuthFlowManager()
    req = manager.start("m365", [], authorize_url="https://x", ttl_s=1.0)
    clock[0] = 1002.0
    flow = manager.get(req.request_id)
    assert flow is not None
    assert flow.state is OAuthFlowState.EXPIRED


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------


def test_default_manager_is_singleton() -> None:
    reset_default_oauth_flow_manager()
    a = get_default_oauth_flow_manager()
    b = get_default_oauth_flow_manager()
    assert a is b
    reset_default_oauth_flow_manager()
    c = get_default_oauth_flow_manager()
    assert c is not a

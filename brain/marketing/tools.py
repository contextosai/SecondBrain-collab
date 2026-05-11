"""Marketing tool stubs — MCP-ready mock implementations.

All tools default to safe mock responses. No real sending by default.
To wire real connectors, replace the mock implementations with MCP adapters.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

# ── Tool result types ─────────────────────────────────────────────────────────


@dataclass
class PricingHistoryResult:
    last_seen_price: float | None
    lowest_30d_price: float | None
    drop_percent: float | None
    currency: str = "INR"
    confirmed: bool = False


@dataclass
class InventoryHoldResult:
    hold_confirmed: bool
    ttl_seconds: int | None
    hold_id: str | None
    note: str = ""


@dataclass
class ConsentResult:
    opted_in_push: bool
    opted_in_email: bool
    opted_in_whatsapp: bool
    dnd_active: bool
    dnd_channels: list[str]


@dataclass
class FraudRiskResult:
    risk_score: float  # 0.0 low, 1.0 high
    allow_retry: bool
    note: str = ""


@dataclass
class UserProfileResult:
    """Preference signals — no PII returned."""

    preferred_channels: list[str]
    price_sensitivity: str | None  # "high" | "medium" | "low"
    travel_frequency: str | None
    last_lob: str | None


@dataclass
class CampaignStoreResult:
    campaign_id: str
    stored: bool
    db_path: str | None = None


# ── Mock implementations ──────────────────────────────────────────────────────


def pricing_history_tool(
    route_or_item: str,
    lob: str = "flights",
) -> PricingHistoryResult:
    """Mock: Return stable deterministic pricing history."""
    # Deterministic based on input hash
    h = int(hashlib.md5(f"{route_or_item}:{lob}".encode()).hexdigest(), 16)
    base = 5000 + (h % 10000)
    drop = (h % 30) + 5  # 5-35% drop
    return PricingHistoryResult(
        last_seen_price=float(base),
        lowest_30d_price=float(int(base * (1 - drop / 100))),
        drop_percent=float(drop),
        currency="INR",
        confirmed=True,
    )


def inventory_hold_tool(
    item_id: str,
    hold_duration_seconds: int = 900,
) -> InventoryHoldResult:
    """Mock: Inventory hold — NOT confirmed by default.

    IMPORTANT: Hold language in creatives must ONLY appear if this returns
    hold_confirmed=True.
    """
    # In mock mode: hold is NOT confirmed (safe default)
    return InventoryHoldResult(
        hold_confirmed=False,
        ttl_seconds=None,
        hold_id=None,
        note="Mock tool: hold not confirmed. Do not promise holds in creatives.",
    )


def consent_tool(
    user_segment: str,
    channels: list[str] | None = None,
) -> ConsentResult:
    """Mock: Return consent status for a user segment."""
    channels = channels or ["push", "email"]
    return ConsentResult(
        opted_in_push="push" in channels,
        opted_in_email="email" in channels,
        opted_in_whatsapp=False,  # WhatsApp requires explicit opt-in
        dnd_active=False,
        dnd_channels=[],
    )


def fraud_risk_tool(
    user_segment: str,
    action: str = "campaign_send",
) -> FraudRiskResult:
    """Mock: Return fraud risk score."""
    return FraudRiskResult(
        risk_score=0.05,  # Low risk by default
        allow_retry=True,
        note="Mock tool: low risk assumed",
    )


def user_profile_tool(
    user_segment: str,
) -> UserProfileResult:
    """Mock: Return preference signals without PII."""
    return UserProfileResult(
        preferred_channels=["push", "email"],
        price_sensitivity="medium",
        travel_frequency="occasional",
        last_lob=None,
    )


def campaign_store_tool(
    campaign_spec: dict[str, Any],
    creatives: dict[str, Any] | None = None,
    decision_records: list[dict[str, Any]] | None = None,
    db_path: str | None = None,
) -> CampaignStoreResult:
    """Persist campaign artifacts to SQLite/memory store."""
    import json
    import sqlite3

    from brain.config import get_settings

    if db_path is None:
        db_path = str(get_settings().paths.runtime_db_path)

    campaign_id = campaign_spec.get("campaign_id", "unknown")

    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS marketing_campaigns (
                    campaign_id TEXT PRIMARY KEY,
                    spec_json TEXT,
                    creatives_json TEXT,
                    stored_at TEXT
                )"""
            )
            from datetime import datetime, timezone

            conn.execute(
                """INSERT OR REPLACE INTO marketing_campaigns
                   (campaign_id, spec_json, creatives_json, stored_at)
                   VALUES (?, ?, ?, ?)""",
                (
                    campaign_id,
                    json.dumps(campaign_spec),
                    json.dumps(creatives or {}),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return CampaignStoreResult(campaign_id=campaign_id, stored=True, db_path=db_path)
    except Exception:
        return CampaignStoreResult(campaign_id=campaign_id, stored=False, db_path=db_path)


# ── MCP adapter shim ──────────────────────────────────────────────────────────


class MarketingToolKit:
    """Registry of marketing tools with MCP-ready interface."""

    def __init__(self, use_mcp: bool = False, mcp_config: dict | None = None):
        self._use_mcp = use_mcp
        self._mcp_config = mcp_config or {}

    def pricing_history(self, route_or_item: str, lob: str = "flights") -> PricingHistoryResult:
        if self._use_mcp:
            raise NotImplementedError("MCP connector not wired")
        return pricing_history_tool(route_or_item, lob)

    def inventory_hold(self, item_id: str, duration_s: int = 900) -> InventoryHoldResult:
        if self._use_mcp:
            raise NotImplementedError("MCP connector not wired")
        return inventory_hold_tool(item_id, duration_s)

    def consent(self, user_segment: str, channels: list[str] | None = None) -> ConsentResult:
        if self._use_mcp:
            raise NotImplementedError("MCP connector not wired")
        return consent_tool(user_segment, channels)

    def fraud_risk(self, user_segment: str, action: str = "campaign_send") -> FraudRiskResult:
        if self._use_mcp:
            raise NotImplementedError("MCP connector not wired")
        return fraud_risk_tool(user_segment, action)

    def user_profile(self, user_segment: str) -> UserProfileResult:
        if self._use_mcp:
            raise NotImplementedError("MCP connector not wired")
        return user_profile_tool(user_segment)

    def campaign_store(
        self,
        campaign_spec: dict,
        creatives: dict | None = None,
        decision_records: list | None = None,
        db_path: str | None = None,
    ) -> CampaignStoreResult:
        return campaign_store_tool(campaign_spec, creatives, decision_records, db_path)

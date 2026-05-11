"""BriefExtractorAgent — agent.marketer.extractor

Extracts a Draft CampaignSpec from a brief text + ContextPack.

STRICT RULES:
- NEVER invent fields. If missing → null + needs_clarification.
- Never ask interactive questions; populate needs_clarification[] instead.
- Especially NEVER fabricate "email IDs to notify" or ops routing fields.
- Audience NEVER defaults to "All Users" unless explicit.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import (
    AudienceSpec,
    CampaignSpec,
    Channel,
    ChannelSpec,
    ContentSpec,
    ExtractionMeta,
    MeasurementSpec,
    OfferSpec,
    TriggerSpec,
)
from brain.marketing.normalize import (
    normalize_geo,
    normalize_kpi,
    normalize_lob,
)

AGENT_ID = "agent.marketer.extractor"


class BriefExtractorAgent:
    """Extract a Draft CampaignSpec from brief text.

    Input:  brief_text + ContextPack
    Output: Draft CampaignSpec (many nulls OK) + ExtractionMeta
    """

    # Channel keyword patterns
    _CHANNEL_PATTERNS: dict[Channel, list[str]] = {
        Channel.PUSH: ["push", "push notification", "push notif"],
        Channel.EMAIL: ["email", "e-mail", "mail"],
        Channel.WHATSAPP: ["whatsapp", "wa", "wapp"],
        Channel.IN_APP: ["in-app", "in_app", "inapp", "in app", "banner", "in-application"],
        Channel.SMS: ["sms", "text message", "text msg"],
    }

    # LOB keyword patterns
    _LOB_PATTERNS: dict[str, list[str]] = {
        "flights": ["flight", "flights", "air", "plane"],
        "hotels": ["hotel", "hotels", "accommodation", "stay"],
        "packages": ["package", "packages", "bundle"],
        "experiences": ["experience", "experiences", "activity", "activities", "things to do"],
        "payment": ["payment", "pay", "checkout", "wallet", "transaction"],
    }

    # Campaign type patterns
    _CAMPAIGN_TYPE_PATTERNS: dict[str, list[str]] = {
        "transactional": ["price drop", "price alert", "fare drop", "price fell"],
        "promotional": ["offer", "discount", "deal", "promo", "sale", "off"],
        "lifecycle": ["add-on", "addon", "upsell", "cross-sell", "upgrade"],
        "rescue": ["abandoned", "rescue", "recover", "incomplete", "left behind", "checkout"],
    }

    # Trigger event patterns
    _TRIGGER_PATTERNS: dict[str, list[str]] = {
        "search": ["searched", "search", "looked for", "browsed"],
        "view": ["viewed", "visited", "saw"],
        "cart_add": ["added to cart", "cart", "wishlist"],
        "booking": ["booked", "book", "reservation", "reserve"],
        "payment_abandoned": [
            "abandoned payment",
            "abandoned checkout",
            "payment not completed",
            "checkout not completed",
        ],
        "purchase": ["purchased", "bought", "completed booking"],
    }

    def run(
        self,
        brief_text: str,
        context_pack: ContextPack,
        campaign_id: str | None = None,
    ) -> CampaignSpec:
        """Extract CampaignSpec from brief. Never hallucinates."""
        needs_clarification: list[str] = []
        brief_lower = brief_text.lower()

        # --- Campaign ID and name
        from uuid import uuid4

        cid = campaign_id or f"camp_{uuid4().hex[:12]}"
        name = self._extract_name(brief_text) or None

        # --- Trigger
        trigger = self._extract_trigger(brief_lower, needs_clarification)

        # --- LOBs
        trigger_lobs, offer_lob = self._extract_lobs(brief_lower, needs_clarification)

        # --- Channels (preserve sequence)
        channels = self._extract_channels(brief_text, brief_lower, needs_clarification)
        if not channels:
            needs_clarification.append("No channels specified. Which channels should be used?")

        # --- Audience (never default to "All Users")
        audience = self._extract_audience(brief_lower, needs_clarification)

        # --- Offer
        offer = self._extract_offer(brief_lower, needs_clarification)

        # --- Content
        content = self._extract_content(brief_lower)

        # --- Measurement
        measurement = self._extract_measurement(brief_lower, needs_clarification)

        # --- Campaign type
        campaign_type = self._extract_campaign_type(brief_lower)

        # --- Geo
        geo_raw = normalize_geo(self._extract_geo(brief_text))

        meta = ExtractionMeta(
            needs_clarification=needs_clarification,
            confidence=self._estimate_confidence(brief_text, needs_clarification),
            raw_brief=brief_text,
            extracted_at=datetime.now(timezone.utc).isoformat(),
        )

        return CampaignSpec(
            campaign_id=cid,
            name=name,
            brief_summary=brief_text[:200],
            trigger=trigger,
            audience=audience,
            channels=channels,
            offer=offer,
            content=content,
            measurement=measurement,
            trigger_lobs=trigger_lobs,
            offer_lob=offer_lob,
            geo_raw=geo_raw,
            campaign_type=campaign_type,
            meta=meta,
        )

    def _extract_name(self, brief: str) -> str | None:
        """Try to extract a short campaign name from the brief."""
        # No reliable extraction without LLM; return None
        return None

    def _extract_trigger(
        self, brief_lower: str, needs_clarification: list[str]
    ) -> TriggerSpec | None:
        """Extract trigger event and lookback window."""
        event: str | None = None
        lookback_hours: int | None = None

        # Detect trigger event
        for ev, patterns in self._TRIGGER_PATTERNS.items():
            if any(p in brief_lower for p in patterns):
                event = ev
                break

        # Detect lookback window (e.g. "in the last 7 days", "last 2 weeks")
        lookback_match = re.search(
            r"(?:last|past|in\s+the\s+last|within)\s+(\d+)\s+(hour|day|week|month)s?",
            brief_lower,
        )
        if lookback_match:
            val = int(lookback_match.group(1))
            unit = lookback_match.group(2)
            if unit == "hour":
                lookback_hours = val
            elif unit == "day":
                lookback_hours = val * 24
            elif unit == "week":
                lookback_hours = val * 24 * 7
            elif unit == "month":
                lookback_hours = val * 24 * 30

        if event is None and lookback_hours is None:
            return None

        return TriggerSpec(event=event, lookback_hours=lookback_hours)

    def _extract_lobs(
        self, brief_lower: str, needs_clarification: list[str]
    ) -> tuple[list[str], str | None]:
        """Extract trigger_lobs and offer_lob."""
        found_lobs: list[str] = []
        for lob, patterns in self._LOB_PATTERNS.items():
            if any(p in brief_lower for p in patterns):
                n = normalize_lob(lob)
                if n and n not in found_lobs:
                    found_lobs.append(n)

        offer_lob: str | None = None
        if len(found_lobs) == 1:
            offer_lob = found_lobs[0]
        elif len(found_lobs) > 1:
            offer_lob = "MULTI"

        return found_lobs, offer_lob

    def _extract_channels(
        self, brief_text: str, brief_lower: str, needs_clarification: list[str]
    ) -> list[ChannelSpec]:
        """Extract channels and preserve stated sequencing order."""
        found: list[tuple[int, Channel]] = []

        for channel, patterns in self._CHANNEL_PATTERNS.items():
            for pattern in patterns:
                idx = brief_lower.find(pattern)
                if idx != -1:
                    found.append((idx, channel))
                    break

        if not found:
            return []

        # Sort by position in text to preserve sequence
        found.sort(key=lambda x: x[0])
        seen_channels: set[Channel] = set()
        channels: list[ChannelSpec] = []
        order = 1

        for pos, channel in found:
            if channel in seen_channels:
                continue
            seen_channels.add(channel)

            # Look for timing hints near channel mention
            context = brief_lower[max(0, pos - 50) : pos + 100]
            delay_hours: float | None = None

            delay_match = re.search(
                r"(?:after|wait|then|delay)\s+(\d+(?:\.\d+)?)\s*(h|hour|hr|m|min|minute|d|day)s?",
                context,
            )
            if delay_match:
                val = float(delay_match.group(1))
                unit = delay_match.group(2).lower()
                if unit.startswith("m"):
                    delay_hours = val / 60
                elif unit.startswith("d"):
                    delay_hours = val * 24
                else:
                    delay_hours = val

            channels.append(
                ChannelSpec(
                    channel=channel,
                    order=order,
                    delay_after_previous_hours=delay_hours if order > 1 else None,
                )
            )
            order += 1

        # Check for "immediately" → first channel has no delay
        if "immediately" in brief_lower and channels:
            channels[0] = ChannelSpec(
                channel=channels[0].channel,
                order=channels[0].order,
                delay_after_previous_hours=None,
            )

        return channels

    def _extract_audience(
        self, brief_lower: str, needs_clarification: list[str]
    ) -> AudienceSpec | None:
        """Extract audience definition. NEVER defaults to 'All Users'."""
        criteria: list[str] = []
        definition: str | None = None

        # Detect explicit "all users" — only valid if explicitly stated
        if "all users" in brief_lower or "everyone" in brief_lower:
            definition = "All Users (explicit)"
            criteria.append("all_users_explicit")
        else:
            # Extract behavioral criteria
            if "searched" in brief_lower or "search" in brief_lower:
                criteria.append("users_who_searched")
            if "viewed" in brief_lower or "view" in brief_lower:
                criteria.append("users_who_viewed")
            if "booked" in brief_lower or "booking" in brief_lower:
                criteria.append("users_who_booked")
            if "abandoned" in brief_lower:
                criteria.append("users_who_abandoned_checkout")
            if "purchased" in brief_lower:
                criteria.append("users_who_purchased")

            # Price range criteria
            price_match = re.search(
                r"(?:price|fare|amount)\s*(?:below|above|under|over|less than|more than)\s*[₹$€]?\s*(\d[\d,]*)",  # noqa: E501
                brief_lower,
            )
            if price_match:
                criteria.append(f"price_filter:{price_match.group(0).strip()}")

            if not criteria:
                needs_clarification.append(
                    "Audience not specified. Who should receive this campaign?"
                )
                return None

        return AudienceSpec(
            definition=definition,
            criteria=criteria,
        )

    def _extract_offer(self, brief_lower: str, needs_clarification: list[str]) -> OfferSpec | None:
        """Extract offer type and value rules."""
        raw_type: str | None = None
        value_rules: list[str] = []
        truthfulness_constraints: list[str] = []

        # Detect offer type
        if "price drop" in brief_lower or "price fell" in brief_lower or "fare drop" in brief_lower:
            raw_type = "price_drop"
            truthfulness_constraints.append("Price must be verified via pricing_history_tool")
        elif "discount" in brief_lower:
            raw_type = "discount"
        elif "upgrade" in brief_lower:
            raw_type = "upgrade"
        elif "cashback" in brief_lower:
            raw_type = "cashback"
        elif "add-on" in brief_lower or "addon" in brief_lower:
            raw_type = "add_on"
        elif "rescue" in brief_lower or "abandoned" in brief_lower:
            raw_type = "rescue"

        # Extract percentage
        pct_match = re.search(r"(\d+(?:\.\d+)?)\s*%", brief_lower)
        if pct_match:
            value_rules.append(f"value_percent:{pct_match.group(1)}")

        # Extract absolute values
        amt_match = re.search(r"[₹$€]\s*(\d[\d,]*)", brief_lower)
        if amt_match:
            value_rules.append(f"value_amount:{amt_match.group(0).strip()}")

        if raw_type is None and not value_rules:
            needs_clarification.append("Offer type and value not clearly specified.")
            return None

        return OfferSpec(
            raw_type=raw_type,
            value_rules=value_rules,
            truthfulness_constraints=truthfulness_constraints,
            hold_confirmed=None,  # Never assume; requires inventory_hold_tool confirmation
        )

    def _extract_content(self, brief_lower: str) -> ContentSpec:
        """Extract content requirements."""
        why_this = "why this" in brief_lower or "why" in brief_lower
        return ContentSpec(
            intent=None,  # Not deterministically extractable
            tone=None,
            why_this_required=why_this,
            personalization_signals=[],
            pii_policy="mask",
        )

    def _extract_measurement(
        self, brief_lower: str, needs_clarification: list[str]
    ) -> MeasurementSpec | None:
        """Extract KPIs from brief."""
        kpi_keywords = [
            "conversion rate",
            "conversion",
            "attach rate",
            "attach-rate",
            "incremental",
            "revenue",
            "margin",
            "click rate",
            "ctr",
            "open rate",
            "retention",
        ]
        raw_kpi: str | None = None
        for kw in kpi_keywords:
            if kw in brief_lower:
                raw_kpi = kw
                break

        if raw_kpi is None:
            return None

        kpi_type, kpi_subtype = normalize_kpi(raw_kpi)
        if kpi_type is None:
            needs_clarification.append(f"KPI '{raw_kpi}' could not be normalized.")

        return MeasurementSpec(
            primary_kpi=raw_kpi,
            primary_kpi_type=kpi_type,
            primary_kpi_subtype=kpi_subtype,
        )

    def _extract_campaign_type(self, brief_lower: str) -> str | None:
        """Detect campaign type from brief."""
        for ctype, patterns in self._CAMPAIGN_TYPE_PATTERNS.items():
            if any(p in brief_lower for p in patterns):
                return ctype
        return None

    def _extract_geo(self, brief_text: str) -> str | None:
        """Extract geographic scope if mentioned."""
        # Look for route patterns (e.g. BOM-DEL, Mumbai to Delhi)
        route_match = re.search(
            r"\b([A-Z]{3})\s*[-–]\s*([A-Z]{3})\b",
            brief_text,
        )
        if route_match:
            return route_match.group(0)

        # Look for city names
        city_match = re.search(
            r"(?:from|to|in|for)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)",
            brief_text,
        )
        if city_match:
            return city_match.group(1)

        return None

    def _estimate_confidence(self, brief: str, needs_clarification: list[str]) -> float:
        """Estimate extraction confidence based on how much is missing."""
        if not needs_clarification:
            return 0.95
        penalty = min(len(needs_clarification) * 0.1, 0.6)
        return round(max(0.1, 0.95 - penalty), 2)

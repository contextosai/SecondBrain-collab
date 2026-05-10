"""Marketing Context Pack compiler.

Produces a ContextPack from:
  a) vault docs (brand voice, channel policies, compliance guardrails)
  b) config (allowed channels, DND defaults)
  c) optional connectors (pricing/inventory mocks)

Stable API:
  compile(brief_text, user_id?, session_id?) -> MarketingContextPack
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ── Default policy content ────────────────────────────────────────────────────

_BRAND_VOICE_DEFAULT = """
Brand Voice: Warm, helpful, never pushy. Use clear, simple language.
Tone: Positive and reassuring. No scarcity pressure tactics.
Why-this-required: Always explain the value to the customer.
Avoid: Urgency manipulation, false scarcity, jargon.
""".strip()

_CHANNEL_POLICIES_DEFAULT = """
Push: Max 2 per day per user. Require opt-in.
Email: Max 1 per day per user. CAN-SPAM compliant. Unsubscribe link required.
WhatsApp: Require WhatsApp opt-in. Template approval required. Max 1 per 24h.
In-App: No frequency cap but respect session context.
SMS: Require SMS opt-in. TCPA compliant.
Channel Sequencing: Preserve stated order (immediately → then → after).
""".strip()

_COMPLIANCE_GUARDRAILS_DEFAULT = """
Consent: All channels require prior opt-in.
DND: Honor Do-Not-Disturb lists. Check before every send.
Frequency Cap: Respect per-channel daily limits.
Truthfulness: No invented facts. Prices/holds only if tool-confirmed.
Safety: No content targeting minors. No health/financial guarantees.
PII: Mask name/email/phone in logs. No PII in image prompts.
Regulatory: GDPR, CAN-SPAM, TCPA, TRAI compliant.
""".strip()

_CAMPAIGN_EXAMPLES_DEFAULT = """
Example 1: Price Drop Alert (push + email)
Brief: "Alert users who searched BOM-DEL in last 7 days about a 20% price drop."
KPI: Conversion rate (booking). No "All Users".

Example 2: Experiences Add-On (in_app + push)
Brief: "Show experiences add-on to users who booked a hotel in the last 2 weeks."
KPI: Attach rate. LOB: HOTELS + EXPERIENCES.

Example 3: Payment Rescue (push + email)
Brief: "Recover abandoned payment checkout. Send push immediately, email after 1h."
KPI: Conversion rate (payment completion). Channel sequence preserved.
""".strip()


# ── Models ────────────────────────────────────────────────────────────────────


@dataclass
class ContentPack:
    """Static domain facts loaded from vault or defaults."""

    brand_voice: str = ""
    channel_policies: str = ""
    compliance_guardrails: str = ""
    campaign_examples: str = ""
    allowed_channels: list[str] = field(default_factory=list)


@dataclass
class ContextPack:
    """Assembled context for a single marketer run."""

    content_pack: ContentPack = field(default_factory=ContentPack)
    policy_pack: dict[str, Any] = field(default_factory=dict)
    tools_pack: dict[str, Any] = field(default_factory=dict)
    telemetry_pack: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    user_id: str | None = None


# ── Compiler ─────────────────────────────────────────────────────────────────


class ContextPackCompiler:
    """Compile a MarketingContextPack from vault + config + connectors."""

    _VAULT_BASE = Path("vault/contextos/marketing")

    def __init__(
        self,
        vault_root: Path | None = None,
        config: dict[str, Any] | None = None,
    ):
        self._vault_root = vault_root or Path("vault/contextos/marketing")
        self._config = config or {}

    def compile(
        self,
        brief_text: str,
        user_id: str | None = None,
        session_id: str | None = None,
    ) -> ContextPack:
        """Assemble full context pack for a marketer run."""
        content = self._load_content_pack()
        policy = self._build_policy_pack(content)
        tools = self._build_tools_pack()
        telemetry = {"brief_length": len(brief_text), "user_id": user_id}

        return ContextPack(
            content_pack=content,
            policy_pack=policy,
            tools_pack=tools,
            telemetry_pack=telemetry,
            session_id=session_id,
            user_id=user_id,
        )

    def _load_content_pack(self) -> ContentPack:
        return ContentPack(
            brand_voice=self._read_vault_file("brand_voice.md", _BRAND_VOICE_DEFAULT),
            channel_policies=self._read_vault_file(
                "channel_policies.md", _CHANNEL_POLICIES_DEFAULT
            ),
            compliance_guardrails=self._read_vault_file(
                "compliance_guardrails.md", _COMPLIANCE_GUARDRAILS_DEFAULT
            ),
            campaign_examples=self._read_vault_file(
                "campaign_examples.md", _CAMPAIGN_EXAMPLES_DEFAULT
            ),
            allowed_channels=self._config.get(
                "allowed_channels", ["push", "email", "whatsapp", "in_app", "sms"]
            ),
        )

    def _build_policy_pack(self, content: ContentPack) -> dict[str, Any]:
        return {
            "dnd_enabled": self._config.get("dnd_enabled", True),
            "frequency_caps": self._config.get(
                "frequency_caps",
                {"push": 2, "email": 1, "whatsapp": 1, "sms": 1},
            ),
            "pii_masking": self._config.get("pii_masking", True),
            "consent_required": self._config.get("consent_required", True),
            "raw_compliance": content.compliance_guardrails,
        }

    def _build_tools_pack(self) -> dict[str, Any]:
        return {
            "pricing_history_tool": "mock",
            "inventory_hold_tool": "mock",
            "consent_tool": "mock",
            "fraud_risk_tool": "mock",
            "user_profile_tool": "mock",
            "campaign_store_tool": "mock",
        }

    def _read_vault_file(self, filename: str, default: str) -> str:
        path = self._vault_root / filename
        if path.exists():
            try:
                return path.read_text(encoding="utf-8").strip()
            except Exception:
                pass
        return default

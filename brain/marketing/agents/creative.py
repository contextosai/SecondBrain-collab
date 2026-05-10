"""CreativeStudioAgent — agent.marketer.creative_studio

Generates channel creatives from CampaignSpec + brand voice.
Produces copy variants + image prompt variants (no image generation).
"""

from __future__ import annotations

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import (
    CampaignSpec,
    Channel,
    ChannelCreatives,
    ChannelSpec,
    EmailCreative,
    InAppCreative,
    OfferSpec,
    PushCreative,
    WhatsAppCreative,
)

AGENT_ID = "agent.marketer.creative_studio"


class CreativeStudioAgent:
    """Generate channel creatives from CampaignSpec.

    Input:  CampaignSpec + brand_voice + channel specs
    Output: List[ChannelCreatives] with copy and image prompts
    """

    def run(
        self,
        spec: CampaignSpec,
        context_pack: ContextPack,
    ) -> list[ChannelCreatives]:
        """Generate creatives for all specified channels."""
        creatives: list[ChannelCreatives] = []

        for ch_spec in spec.channels:
            if ch_spec.channel is None:
                continue
            creative = self._generate_for_channel(ch_spec, spec, context_pack)
            if creative:
                creatives.append(creative)

        return creatives

    def _generate_for_channel(
        self,
        ch_spec: ChannelSpec,
        spec: CampaignSpec,
        context_pack: ContextPack,
    ) -> ChannelCreatives | None:
        """Generate creative content for a single channel."""
        ch = ch_spec.channel

        offer_desc = self._offer_description(spec.offer)
        lob_label = " + ".join(spec.trigger_lobs).upper() if spec.trigger_lobs else "travel"
        context_pack.content_pack.brand_voice  # noqa: B018 — access for side-effect validation
        why_this = self._why_this(spec) if spec.content and spec.content.why_this_required else None

        if ch == Channel.PUSH:
            return ChannelCreatives(
                channel=ch,
                push=self._push(offer_desc, lob_label, why_this, spec),
            )
        elif ch == Channel.EMAIL:
            return ChannelCreatives(
                channel=ch,
                email=self._email(offer_desc, lob_label, why_this, spec),
            )
        elif ch == Channel.WHATSAPP:
            return ChannelCreatives(
                channel=ch,
                whatsapp=self._whatsapp(offer_desc, lob_label, why_this, spec),
            )
        elif ch == Channel.IN_APP:
            return ChannelCreatives(
                channel=ch,
                in_app=self._in_app(offer_desc, lob_label, why_this, spec),
            )
        return None

    def _offer_description(self, offer: OfferSpec | None) -> str:
        """Produce safe offer description respecting truthfulness constraints."""
        if offer is None:
            return "great deal"

        # Check hold constraint
        hold_language_allowed = offer.hold_confirmed is True
        raw = offer.raw_type or "offer"

        if raw == "price_drop":
            # Find verified drop percent if available
            drop = None
            for r in offer.value_rules:
                if r.startswith("verified_drop_pct:"):
                    drop = r.split(":")[1]
                    break
            if drop:
                return f"prices dropped by {drop}%"
            else:
                # Use conditional language when not verified
                return "prices may have dropped — check latest fares"
        elif raw == "discount":
            pct = next(
                (r.split(":")[1] for r in offer.value_rules if r.startswith("value_percent:")),
                None,
            )
            return f"{pct}% off" if pct else "special discount"
        elif raw == "add_on":
            return "add experiences to your trip"
        elif raw == "rescue":
            return "complete your booking"
        elif raw == "upgrade":
            base = "upgrade available"
            if hold_language_allowed:
                base += " — we've held a spot for you"
            return base
        return raw.replace("_", " ")

    def _why_this(self, spec: CampaignSpec) -> str:
        """Generate 'why this' explanation line."""
        if spec.trigger and spec.trigger.event == "search":
            return "Based on your recent search"
        elif spec.trigger and spec.trigger.event == "booking":
            return "For your upcoming trip"
        elif spec.trigger and spec.trigger.event == "payment_abandoned":
            return "You left something in your cart"
        return "Personalized for you"

    def _push(
        self, offer_desc: str, lob: str, why_this: str | None, spec: CampaignSpec
    ) -> PushCreative:
        title_variants = [
            f"{lob.title()} update for you",
            f"Don't miss this — {offer_desc}",
        ]
        body_variants = [
            f"Tap to see {offer_desc} on {lob}.",
            f"We found {offer_desc} that matches your interest.",
        ]
        if why_this:
            body_variants = [f"{why_this}. {b}" for b in body_variants]

        return PushCreative(
            title_variants=title_variants,
            body_variants=body_variants,
            image_prompt_variants=[
                f"Lifestyle travel photo for {lob} with warm tones, no text overlay, horizontal",
                f"Minimalist {lob} icon on gradient background, no faces, no PII",
            ],
            why_this=why_this,
        )

    def _email(
        self, offer_desc: str, lob: str, why_this: str | None, spec: CampaignSpec
    ) -> EmailCreative:
        subject_variants = [
            f"We found {offer_desc} on {lob.title()}",
            f"Your {lob.title()} opportunity",
        ]
        body_outline = (
            f"Opening: {why_this or 'Great news'}.\n"
            f"Offer: {offer_desc}.\n"
            "CTA: View details button.\n"
            "Footer: Unsubscribe link required."
        )
        return EmailCreative(
            subject_variants=subject_variants,
            body_outline=body_outline,
            cta_variants=["View Deal", "See Details", "Check It Out"],
            image_prompt_variants=[
                f"Hero banner for {lob} email, wide aspect ratio, no text, vibrant",
            ],
            why_this=why_this,
        )

    def _whatsapp(
        self, offer_desc: str, lob: str, why_this: str | None, spec: CampaignSpec
    ) -> WhatsAppCreative:
        prefix = f"{why_this}. " if why_this else ""
        return WhatsAppCreative(
            message_variants=[
                f"{prefix}Hi! We found {offer_desc} on {lob.title()}. Tap to view.",
                f"{prefix}Quick update: {offer_desc} available now. Don't miss it.",
            ],
            why_this=why_this,
        )

    def _in_app(
        self, offer_desc: str, lob: str, why_this: str | None, spec: CampaignSpec
    ) -> InAppCreative:
        return InAppCreative(
            banner_copy_variants=[
                f"{offer_desc.capitalize()} — tap to explore",
                f"Special {lob.title()} update for you",
            ],
            image_prompt_variants=[
                f"Compact banner illustration for {lob}, colorful, no text, square crop",
            ],
            why_this=why_this,
        )

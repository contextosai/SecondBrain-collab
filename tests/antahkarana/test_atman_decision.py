"""Atma decision-authority tests (Vedic alignment).

Per Vedic learnings from Swami Ram Swarup Ji: Buddhi (intellect, non-alive
Prakriti) *presents* an organized plan to Atma (Soul, the only sentient
entity); the Soul makes the final decision. Under Maya the Soul is bound
by Chitta vritti (stored karmic tendencies) — which we model as
`chitta_vritti_pull`. Rising moksha_index attenuates that pull and restores
the Soul's independent judgment.
"""

from __future__ import annotations

import uuid

from brain.antahkarana.atman import AtmanWitness
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID


def _impulse(kind: str, payload: dict) -> Impulse:
    return Impulse(
        source=LayerID.BUDDHI,
        target=LayerID.ATMAN,
        kind=kind,
        payload=payload,
        trace_id=uuid.uuid4().hex[:12],
    )


def _accepted_impression(layer: LayerID, confidence: float = 0.8) -> Impression:
    return Impression(
        impulse_id=uuid.uuid4().hex[:12],
        layer=layer,
        outcome="accepted",
        residue={},
        confidence=confidence,
    )


class TestAtmanRatifies:
    def test_atma_ratifies_normal_buddhi_plan(self):
        """When context is fresh (not Chitta-sourced), Atma ratifies as-is."""
        witness = AtmanWitness(AntahkaranaConfig())
        # Seed witness with healthy observations so report.quality > 0
        for _ in range(5):
            witness.observe(_accepted_impression(LayerID.BUDDHI, confidence=0.8))

        plan = {"action": "respond", "summary": "fresh perception"}
        imp = _impulse(
            "decide",
            {
                "plan": plan,
                "confidence": 0.75,
                "context_items": [
                    {"source": "indriya", "content": "x"},
                    {"source": "manas", "content": "y"},
                ],
            },
        )

        result = witness.handle(imp)

        assert result.outcome == "accepted"
        assert result.residue["ratified"] is True
        assert result.residue["ratified_plan"] == plan
        assert result.residue["chitta_vritti_pull"] == 0.0
        assert result.residue["vritti_bound"] is False
        # Confidence preserved when not vritti-bound
        assert abs(result.residue["ratified_confidence"] - 0.75) < 1e-6

    def test_atma_records_witness_metadata(self):
        witness = AtmanWitness(AntahkaranaConfig())
        witness.observe(_accepted_impression(LayerID.BUDDHI))
        result = witness.handle(_impulse("decide", {"plan": {"x": 1}, "confidence": 0.5}))
        assert "moksha_index" in result.residue
        assert "samadhi_achieved" in result.residue
        assert "witness_quality" in result.residue


class TestChittaVrittiPull:
    def test_chitta_sourced_context_creates_pull(self):
        """When most context is Chitta-sourced and moksha is low, vritti pull rises."""
        witness = AtmanWitness(AntahkaranaConfig(chitta_vritti_pull_threshold=0.3))
        for _ in range(5):
            witness.observe(_accepted_impression(LayerID.BUDDHI, confidence=0.6))

        imp = _impulse(
            "decide",
            {
                "plan": {"action": "act on stored habit"},
                "confidence": 0.8,
                "context_items": [
                    {"source": "chitta", "content": "old habit"},
                    {"source": "memory", "content": "past pattern"},
                    {"source": "episodic", "content": "what I did before"},
                ],
            },
        )
        result = witness.handle(imp)

        assert result.residue["chitta_vritti_pull"] > 0.5
        assert result.residue["vritti_bound"] is True
        # Vritti-bound decisions get attenuated confidence
        assert result.residue["ratified_confidence"] < 0.8

    def test_fresh_perception_has_zero_vritti_pull(self):
        witness = AtmanWitness(AntahkaranaConfig())
        witness.observe(_accepted_impression(LayerID.BUDDHI))
        result = witness.handle(
            _impulse(
                "decide",
                {
                    "plan": {"action": "respond"},
                    "confidence": 0.7,
                    "context_items": [
                        {"source": "indriya", "content": "now"},
                    ],
                },
            )
        )
        assert result.residue["chitta_vritti_pull"] == 0.0
        assert result.residue["vritti_bound"] is False


class TestSamadhiOverridesVritti:
    def test_samadhi_grants_full_confidence_and_blocks_veto(self):
        """When the Soul achieves samadhi, vritti pull cannot bind it."""
        witness = AtmanWitness(
            AntahkaranaConfig(
                atman_veto_on_low_quality=True,
                atman_veto_quality_threshold=0.99,  # would normally veto
            )
        )
        # Force samadhi by injecting impressions with ego_attachment=0
        # and karma effects with no regret (purity_ratio = 1.0).
        for i in range(5):
            witness.observe(
                Impression(
                    impulse_id=f"a{i}",
                    layer=LayerID.AHAMKARA,
                    outcome="accepted",
                    residue={"ego_attachment": 0.0},
                    confidence=0.9,
                )
            )
            witness.observe(
                Impression(
                    impulse_id=f"k{i}",
                    layer=LayerID.KARMA,
                    outcome="accepted",
                    residue={"effects": {"regret": False}},
                    confidence=0.9,
                )
            )

        report = witness.report()
        assert report.samadhi_achieved is True

        result = witness.handle(
            _impulse(
                "decide",
                {
                    "plan": {"action": "act with clarity"},
                    "confidence": 0.4,
                    "context_items": [
                        {"source": "chitta", "content": "old"},
                        {"source": "chitta", "content": "older"},
                    ],
                },
            )
        )

        # Samadhi blocks the veto path entirely
        assert result.outcome == "accepted"
        # Samadhi attenuates raw vritti pull to zero (moksha=1 → pull=0)
        assert result.residue["chitta_vritti_pull"] == 0.0
        # And lifts confidence to a clarity floor
        assert result.residue["ratified_confidence"] >= 0.9


class TestAtmanVeto:
    def test_atma_vetoes_on_low_quality_when_enabled(self):
        witness = AtmanWitness(
            AntahkaranaConfig(
                atman_veto_on_low_quality=True,
                atman_veto_quality_threshold=0.5,
            )
        )
        # Seed with rejected outcomes → low coherence → low quality
        for _ in range(5):
            witness.observe(
                Impression(
                    impulse_id=uuid.uuid4().hex[:8],
                    layer=LayerID.BUDDHI,
                    outcome="rejected",
                    residue={},
                    confidence=0.1,
                )
            )

        result = witness.handle(_impulse("decide", {"plan": {"x": 1}, "confidence": 0.5}))
        assert result.outcome == "rejected"
        assert result.residue["ratified"] is False
        assert result.residue["ratified_plan"] is None
        assert "veto_reason" in result.residue

    def test_atma_does_not_veto_when_flag_disabled(self):
        """Default behaviour: Atma never vetoes; only flags vritti pull."""
        witness = AtmanWitness(AntahkaranaConfig())  # veto disabled by default
        for _ in range(5):
            witness.observe(
                Impression(
                    impulse_id=uuid.uuid4().hex[:8],
                    layer=LayerID.BUDDHI,
                    outcome="rejected",
                    residue={},
                    confidence=0.1,
                )
            )

        result = witness.handle(_impulse("decide", {"plan": {"x": 1}, "confidence": 0.5}))
        assert result.outcome == "accepted"
        assert result.residue["ratified"] is True

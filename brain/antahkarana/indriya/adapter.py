"""IndriyaAdapter — sensory input normalization layer."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impulse, Impression, LayerID

_SUPPORTED_SOURCES = [
    "cli",
    "api",
    "webhook",
    "file",
    "email",
    "calendar",
    "message",
    "sensor",
    "vision",
    "context",
    "unknown",
]


class IndriyaAdapter:
    """Sensory perception layer that normalizes incoming impulse payloads."""

    layer_id: LayerID = LayerID.INDRIYA

    def __init__(
        self,
        config: AntahkaranaConfig,
        connectors: list[Any] | None = None,
    ) -> None:
        self._config = config
        self._connectors: list[Any] = connectors or []

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Normalize the impulse payload and return an accepted impression."""
        payload = dict(impulse.payload)
        connector_signals = self.poll_connectors()

        # Normalize content
        if "raw_text" in payload and "content" not in payload:
            payload["content"] = payload["raw_text"]

        # Ensure required fields
        if "source_type" not in payload:
            payload["source_type"] = "unknown"
        if "content" not in payload:
            payload["content"] = ""
        if "timestamp" not in payload:
            payload["timestamp"] = datetime.now(timezone.utc).isoformat()
        if connector_signals:
            payload["connector_signals"] = connector_signals
            if payload["source_type"] == "unknown" and len(connector_signals) == 1:
                payload["source_type"] = connector_signals[0].get("source_type", "unknown")

        # Phase 9: Dynamic Triguna Tagging (Semantic LLM Classification)
        from brain.antahkarana.contracts import Guna
        from brain.antahkarana.prompting import complete_json_prompt

        explicit_guna = payload.get("guna")
        if explicit_guna:
            try:
                guna = Guna(str(explicit_guna).lower())
            except ValueError:
                try:
                    guna = Guna[str(explicit_guna).upper()]
                except KeyError:
                    guna = Guna.RAJAS
        # If payload content is present, use LLM to classify intent
        elif payload.get("content"):
            prompt_invocation = complete_json_prompt(
                "antahkarana.indriya.guna_classification",
                variables={"input_text": payload["content"]},
                ctx=ctx,
            )
            response = prompt_invocation.response or {}
            guna_str = response.get("guna", "RAJAS").upper()
            try:
                guna = Guna[guna_str]
            except KeyError:
                guna = Guna.RAJAS
        else:
            # Fallback to deterministic heuristics if no text content
            if payload.get("source_type") in ("cli", "context") and impulse.priority >= 0.8:
                guna = Guna.SATTVA
            elif (
                payload.get("source_type") in ("sensor", "background", "unknown")
                and impulse.priority < 0.4
            ):
                guna = Guna.TAMAS
            else:
                guna = Guna.RAJAS

        payload["guna"] = guna.value

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="accepted",
            residue=payload,
            confidence=0.8,
        )

    def poll_connectors(self) -> list[dict[str, Any]]:
        """Poll all registered connectors and return their combined signals."""
        signals: list[dict[str, Any]] = []
        for conn in self._connectors:
            try:
                signals.extend(conn.poll())
            except Exception:
                pass
        return signals

    def health(self) -> dict[str, Any]:
        """Return health/status information for the Indriya layer."""
        return {
            "status": "active",
            "supported_sources": list(_SUPPORTED_SOURCES),
            "connectors": [getattr(c, "name", "unknown") for c in self._connectors],
        }

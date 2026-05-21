"""Antahkarana Stack — central coordination bus.

Layers register handlers; impulses flow between them.  Every impulse and
impression is persisted to the audit trail (antahkarana_impulses /
antahkarana_impressions tables).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import (
    Impression,
    Impulse,
    LayerHandler,
    LayerID,
    layer_display_name,
    layer_metadata,
    layer_runtime_responsibility,
    layer_source_status,
)
from brain.antahkarana.db import ensure_schema, get_connection

log = logging.getLogger(__name__)


class AntahkaranaStack:
    """Central coordination bus for the Antahkarana runtime responsibility map."""

    def __init__(
        self,
        db_path: Path | str,
        config: AntahkaranaConfig | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.config = config or AntahkaranaConfig()
        self._handlers: dict[LayerID, LayerHandler] = {}
        ensure_schema(self.db_path)

    # -- registration ---------------------------------------------------------

    def register(self, handler: LayerHandler) -> None:
        """Register a layer handler."""
        self._handlers[handler.layer_id] = handler
        log.debug("registered layer %s", handler.layer_id.value)

    def get_handler(self, layer_id: LayerID) -> LayerHandler | None:
        return self._handlers.get(layer_id)

    @property
    def registered_layers(self) -> list[LayerID]:
        return list(self._handlers.keys())

    # -- impulse routing ------------------------------------------------------

    def send(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Route an impulse to its target layer and return the impression."""
        self._persist_impulse(impulse)

        handler = self._handlers.get(impulse.target)
        if handler is None:
            imp = Impression(
                impulse_id=impulse.impulse_id,
                layer=impulse.target,
                outcome="rejected",
                residue={"reason": f"no handler for {impulse.target.value}"},
                confidence=0.0,
            )
            self._persist_impression(imp)
            return imp

        try:
            impression = handler.handle(impulse, ctx)
        except Exception as exc:
            log.exception("layer %s failed on impulse %s", impulse.target.value, impulse.impulse_id)
            impression = Impression(
                impulse_id=impulse.impulse_id,
                layer=impulse.target,
                outcome="rejected",
                residue={"error": str(exc)},
                confidence=0.0,
            )

        witness = self._handlers.get(LayerID.ATMAN)
        if witness is not None and impulse.target != LayerID.ATMAN and hasattr(witness, "observe"):
            try:
                witness.observe(impression)
            except Exception:
                log.debug("failed to forward impression to atman", exc_info=True)

        self._persist_impression(impression)
        return impression

    def broadcast(self, impulse: Impulse) -> list[Impression]:
        """Send an impulse to *all* registered layers (ignoring target)."""
        results: list[Impression] = []
        for layer_id, handler in self._handlers.items():
            tweaked = Impulse(
                source=impulse.source,
                target=layer_id,
                kind=impulse.kind,
                payload=impulse.payload,
                trace_id=impulse.trace_id,
                priority=impulse.priority,
                ttl_ms=impulse.ttl_ms,
            )
            results.append(self.send(tweaked))
        return results

    def pipeline(self, impulse: Impulse, ctx: Any = None) -> list[Impression]:
        """Execute the canonical cognitive flow:

        Indriya → Manas → Buddhi → Viveka → Karma → Chitta (consolidate)
        """
        flow = [
            LayerID.INDRIYA,
            LayerID.MANAS,
            LayerID.BUDDHI,
            LayerID.VIVEKA,
            LayerID.KARMA,
            LayerID.CHITTA,
        ]
        results: list[Impression] = []
        current_payload = dict(impulse.payload)

        for i, target in enumerate(flow):
            if target not in self._handlers:
                continue
            source = flow[i - 1] if i > 0 else impulse.source
            step = Impulse(
                source=source,
                target=target,
                kind=impulse.kind,
                payload=current_payload,
                trace_id=impulse.trace_id,
                priority=impulse.priority,
            )
            imp = self.send(step, ctx)
            results.append(imp)
            # Carry residue forward
            if imp.residue:
                current_payload = {**current_payload, **imp.residue}
            # Stop if rejected
            if imp.outcome == "rejected":
                break
        return results

    # -- health ---------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "registered_layers": [lid.value for lid in self._handlers],
            "config_enabled": self.config.enabled,
            "layer_health": {},
            "layer_display_names": {lid.value: layer_display_name(lid) for lid in self._handlers},
            "layer_source_status": {lid.value: layer_source_status(lid) for lid in self._handlers},
            "layer_runtime_responsibilities": {
                lid.value: layer_runtime_responsibility(lid) for lid in self._handlers
            },
        }
        for lid, handler in self._handlers.items():
            try:
                raw_health = handler.health()
                if isinstance(raw_health, dict):
                    info["layer_health"][lid.value] = {
                        **layer_metadata(lid),
                        **raw_health,
                    }
                else:
                    info["layer_health"][lid.value] = raw_health
            except Exception as exc:
                info["layer_health"][lid.value] = {**layer_metadata(lid), "error": str(exc)}
        return info

    # -- persistence ----------------------------------------------------------

    def _persist_impulse(self, impulse: Impulse) -> None:
        try:
            with get_connection(self.db_path) as conn:
                conn.execute(
                    """INSERT OR IGNORE INTO antahkarana_impulses
                       (id, source, target, kind, payload_json, trace_id, priority, ttl_ms)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        impulse.impulse_id,
                        impulse.source.value,
                        impulse.target.value,
                        impulse.kind,
                        json.dumps(impulse.payload, default=str),
                        impulse.trace_id,
                        impulse.priority,
                        impulse.ttl_ms,
                    ),
                )
                conn.commit()
        except Exception:
            log.debug("failed to persist impulse %s", impulse.impulse_id, exc_info=True)

    def _persist_impression(self, impression: Impression) -> None:
        try:
            with get_connection(self.db_path) as conn:
                conn.execute(
                    """INSERT OR IGNORE INTO antahkarana_impressions
                       (id, impulse_id, layer, outcome, residue_json, confidence)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        impression.impression_id,
                        impression.impulse_id,
                        impression.layer.value,
                        impression.outcome,
                        json.dumps(impression.residue, default=str),
                        impression.confidence,
                    ),
                )
                conn.commit()
        except Exception:
            log.debug("failed to persist impression %s", impression.impression_id, exc_info=True)

    # -- query helpers --------------------------------------------------------

    def get_trace(self, trace_id: str) -> list[dict[str, Any]]:
        """Return all impulses and impressions for a trace, ordered by time."""
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                """SELECT i.id as impulse_id, i.source, i.target, i.kind,
                          i.payload_json, i.priority, i.created_at as impulse_at,
                          im.id as impression_id, im.layer, im.outcome,
                          im.residue_json, im.confidence, im.created_at as impression_at
                   FROM antahkarana_impulses i
                   LEFT JOIN antahkarana_impressions im ON im.impulse_id = i.id
                   WHERE i.trace_id = ?
                   ORDER BY i.created_at""",
                (trace_id,),
            ).fetchall()
            traces: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["payload"] = _json_dict(item.pop("payload_json", None))
                item["residue"] = _json_dict(item.pop("residue_json", None))
                item["source_display_name"] = layer_display_name(str(item.get("source", "")))
                item["target_display_name"] = layer_display_name(str(item.get("target", "")))
                if item.get("layer"):
                    item["layer_display_name"] = layer_display_name(str(item["layer"]))
                traces.append(item)
            return traces

    def impulse_count(self) -> int:
        with get_connection(self.db_path) as conn:
            return conn.execute("SELECT COUNT(*) FROM antahkarana_impulses").fetchone()[0]


def _json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}
    return value if isinstance(value, dict) else {"value": value}

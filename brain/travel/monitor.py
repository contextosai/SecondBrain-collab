"""Active trip disruption monitoring for the travel system."""

from __future__ import annotations

import logging
import random
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from brain.state.event_log import EventLog
from brain.travel.goal_store import TravelGoalStore
from brain.travel.models import DisruptionAlert, TravelEvent

logger = logging.getLogger(__name__)

_DISRUPTION_TYPES = [
    {
        "type": "flight_delayed",
        "severity": "medium",
        "description": "Flight departure delayed by {mins} minutes",
    },
    {
        "type": "flight_cancelled",
        "severity": "critical",
        "description": "Flight has been cancelled by airline",
    },
    {
        "type": "weather_alert",
        "severity": "high",
        "description": "Severe weather warning for {location}",
    },
]

# Disruption types that warrant repricing checks
_REPRICE_TRIGGERS = frozenset({"flight_cancelled", "flight_delayed"})


class TripMonitor:
    """Monitors active trips for disruptions (mock implementation)."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
        disruption_probability: float = 0.05,
    ):
        self.goal_store = TravelGoalStore(db_path, event_log=event_log)
        self.event_log = event_log
        self.disruption_probability = disruption_probability

    def check_disruptions(self, *, seed: int | None = None) -> list[DisruptionAlert]:
        """Scan all monitoring goals for disruptions.

        When flight disruptions are detected, attempts a live repricing search
        via MCP and emits a ``repricing_opportunity`` event with alternative options.
        """
        goals = self.goal_store.list_goals(status="monitoring")
        alerts: list[DisruptionAlert] = []
        rng = random.Random(seed)

        for goal in goals:
            if rng.random() < self.disruption_probability:
                disruption = rng.choice(_DISRUPTION_TYPES)
                now = datetime.now(timezone.utc).isoformat()

                description = disruption["description"].format(
                    mins=rng.randint(30, 180),
                    location=goal.destination,
                )

                # Fetch repricing alternatives for flight disruptions
                repricing_meta: dict = {}
                if disruption["type"] in _REPRICE_TRIGGERS:
                    repricing_meta = self._fetch_repricing_options(
                        origin=goal.origin or "",
                        destination=goal.destination or "",
                        date_start=goal.date_start or "",
                    )

                alert_meta: dict = {
                    "destination": goal.destination,
                    "origin": goal.origin,
                }
                if repricing_meta:
                    alert_meta["repricing"] = repricing_meta

                alert = DisruptionAlert(
                    alert_id=f"alert_{uuid4().hex[:12]}",
                    goal_id=goal.goal_id,
                    alert_type=disruption["type"],
                    severity=disruption["severity"],
                    description=description,
                    metadata=alert_meta,
                    created_at=now,
                )
                alerts.append(alert)

                # Log event on goal
                self.goal_store.append_event(
                    TravelEvent(
                        event_id="",
                        goal_id=goal.goal_id,
                        event_type="disruption_detected",
                        user_id=goal.user_id,
                        payload=alert.to_dict(),
                    )
                )

                if self.event_log:
                    self.event_log.log_event(
                        event_type="travel_disruption",
                        actor="system",
                        inputs={"goal_id": goal.goal_id, "alert_type": alert.alert_type},
                        outputs={"alert_id": alert.alert_id, "severity": alert.severity},
                        status="completed",
                        trace_id=f"travel:disruption:{alert.alert_id}",
                        metadata={"source": "TripMonitor"},
                    )

                # Emit repricing_opportunity event when alternatives are available
                if repricing_meta.get("alternatives"):
                    if self.event_log:
                        self.event_log.log_event(
                            event_type="repricing_opportunity",
                            actor="system",
                            inputs={"goal_id": goal.goal_id, "alert_id": alert.alert_id},
                            outputs=repricing_meta,
                            status="completed",
                            trace_id=f"travel:reprice:{alert.alert_id}",
                            metadata={"source": "TripMonitor"},
                        )

        return alerts

    def _fetch_repricing_options(
        self,
        *,
        origin: str,
        destination: str,
        date_start: str,
    ) -> dict:
        """Attempt a live MCP price search for alternative flights.

        Returns a dict with ``alternatives`` (list of flight text summaries)
        and ``source`` ('flights_mcp' or 'unavailable').  Never raises.
        """
        if not origin or not destination or not date_start:
            return {"source": "unavailable", "reason": "missing_route_info", "alternatives": []}

        try:
            import uuid as _uuid

            from brain.travel.flights_mcp import FlightsMCPClient

            client = FlightsMCPClient.from_config()
            if not client.is_available():
                return {"source": "unavailable", "reason": "mcp_not_reachable", "alternatives": []}

            date_compact = date_start.replace("-", "")[:8]
            intent = f"{origin.upper()}-{destination.upper()}-{date_compact}"
            result = client.search_flights(
                session_id=f"monitor_{_uuid.uuid4().hex[:8]}",
                user_id="monitor",
                user_query=f"alternate flights {origin} to {destination} on {date_start}",
                intent=intent,
            )
            if not result.ok:
                return {"source": "flights_mcp", "reason": "search_failed", "alternatives": []}

            import json as _json

            output = result.output or {}
            content = output.get("content") or []
            text_payload = (
                content[0].get("text", "{}") if content and isinstance(content[0], dict) else "{}"
            )
            parsed = _json.loads(text_payload) if text_payload else {}

            rcd = (parsed.get("data") or {}).get("resource_context_data") or []
            alternatives = [item for item in rcd if isinstance(item, str)][:5]

            return {
                "source": "flights_mcp",
                "intent": intent,
                "alternatives": alternatives,
                "alternative_count": len(alternatives),
            }

        except Exception as exc:
            logger.debug("monitor: repricing fetch failed (non-fatal): %s", exc)
            return {"source": "unavailable", "reason": str(exc)[:120], "alternatives": []}

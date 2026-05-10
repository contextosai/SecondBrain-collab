"""PranaManager — runtime energy, load-shedding, and scheduling."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impulse, Impression, LayerID
from brain.antahkarana.prana.budget_bridge import BudgetBridge
from brain.antahkarana.prana.energy import EnergyEstimator, EnergyCost, Vayu, _VAYU_TABLE


class PranaManager:
    """Runtime energy layer for the Antahkarana Stack.

    Tracks energy state (mode), pending impulse count, and decides
    whether the system has capacity to accept new work.
    """

    layer_id: LayerID = LayerID.PRANA

    def __init__(
        self,
        config: AntahkaranaConfig,
        db_path: str | None = None,
        kernel_ctx: Any = None,
    ) -> None:
        self._config = config
        self.mode: str = "active"
        self._pending_count: int = 0
        self._total_energy: float = 0.0
        self._vayu_energy: dict[Vayu, float] = {v: 0.0 for v in Vayu}
        self._estimator = EnergyEstimator() if config.prana_energy_estimation else None
        self._budget_bridge = BudgetBridge(kernel_ctx) if config.prana_budget_bridge else None
        self._reminder_queue = None
        if config.prana_reminders_enabled and db_path:
            from brain.antahkarana.prana.reminders import ReminderQueue

            self._reminder_queue = ReminderQueue(db_path)

    # ------------------------------------------------------------------
    # Energy management
    # ------------------------------------------------------------------

    def energy_check(self, budget: dict[str, Any] | None = None) -> bool:
        """Return True if the system has energy to accept work."""
        if self.mode == "sleep":
            return False
        if budget and budget.get("exceeded"):
            return False
        # Check kernel budget bridge
        if self._budget_bridge is not None and not self._budget_bridge.has_budget():
            return False
        if self._pending_count > self._config.overload_threshold:
            self.shed_load()
            return False
        return True

    def estimate_cost(self, impulse: Impulse) -> EnergyCost:
        """Estimate energy cost for an impulse."""
        if self._estimator is None:
            vayu = _VAYU_TABLE.get(impulse.kind, Vayu.VYANA)
            return EnergyCost(base_cost=1.0, size_penalty=0.0, total=1.0, vayu=vayu)
        return self._estimator.estimate(impulse.kind, impulse.payload)

    def get_prana_percentage(self) -> float:
        """Return the percentage of Prana remaining (0.0 to 1.0)."""
        if self._budget_bridge is None:
            return 1.0
        snap = self._budget_bridge.snapshot()
        if snap.tool_calls_max <= 0:
            return 1.0
        return max(0.0, 1.0 - (snap.tool_calls_used / snap.tool_calls_max))

    @property
    def total_energy_spent(self) -> float:
        return self._total_energy

    @property
    def vayu_energy_spent(self) -> dict[Vayu, float]:
        return dict(self._vayu_energy)

    @property
    def reminder_queue(self) -> Any:
        return self._reminder_queue

    def set_mode(self, mode: str) -> None:
        """Set the operating mode ('active', 'passive', 'sleep', 'dhyana')."""
        self.mode = mode

    def set_kernel_context(self, kernel_ctx: Any) -> None:
        """Attach or replace the kernel context used for budget checks."""
        if self._budget_bridge is not None:
            self._budget_bridge.set_context(kernel_ctx)

    def shed_load(self) -> int:
        """Reset pending count and return how many were shed."""
        shed = self._pending_count
        self._pending_count = 0
        return shed

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------

    def schedule_time(self, impulse: Impulse) -> str:
        """Decide when an impulse should be processed."""
        if self.mode == "sleep":
            return "deferred_to_wake"
        if self.mode == "dhyana" and impulse.priority < 0.9:
            return "deferred_to_after_dhyana"
        return "now"

    def _retry_at(self, schedule: str) -> datetime:
        now = datetime.now(timezone.utc)
        if schedule == "deferred_to_wake":
            return now + timedelta(hours=1)
        if schedule == "deferred_to_after_dhyana":
            return now + timedelta(minutes=15)
        return now + timedelta(minutes=5)

    def _defer(
        self,
        impulse: Impulse,
        *,
        reason: str,
        schedule: str,
    ) -> Impression:
        residue: dict[str, Any] = {"reason": reason, "schedule": schedule, "mode": self.mode}
        if self._reminder_queue is not None:
            retry_at = self._retry_at(schedule)
            reminder_id = self._reminder_queue.push(impulse.to_dict(), reason, retry_at)
            residue["reminder_id"] = reminder_id
            residue["retry_at"] = retry_at.isoformat()
        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="deferred",
            residue=residue,
            confidence=0.3,
        )

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Process an impulse through the Prana energy gate."""
        self._pending_count += 1
        try:
            if not self.energy_check():
                if self.mode == "sleep":
                    return self._defer(
                        impulse,
                        reason="sleeping",
                        schedule="deferred_to_wake",
                    )
                if self._budget_bridge is not None and not self._budget_bridge.has_budget():
                    return self._defer(
                        impulse,
                        reason="budget_exceeded",
                        schedule="deferred_for_budget",
                    )
                return self._defer(
                    impulse,
                    reason="overloaded",
                    schedule="deferred_for_capacity",
                )

            schedule = self.schedule_time(impulse)
            if schedule != "now":
                return self._defer(
                    impulse,
                    reason=schedule,
                    schedule=schedule,
                )

            cost_obj = self.estimate_cost(impulse)
            self._total_energy += cost_obj.total
            self._vayu_energy[cost_obj.vayu] += cost_obj.total
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={
                    "mode": self.mode,
                    "schedule": schedule,
                    "energy_cost": cost_obj.total,
                    "vayu": cost_obj.vayu.value,
                },
                confidence=0.8,
            )
        finally:
            self._pending_count = max(0, self._pending_count - 1)

    def health(self) -> dict[str, Any]:
        """Return health/status information for the Prana layer."""
        info: dict[str, Any] = {
            "mode": self.mode,
            "pending_count": self._pending_count,
            "overload_threshold": self._config.overload_threshold,
            "total_energy_spent": round(self._total_energy, 2),
            "vayu_breakdown": {v.value: round(amt, 2) for v, amt in self._vayu_energy.items()},
        }
        if self._reminder_queue is not None:
            info["pending_reminders"] = self._reminder_queue.pending_count()
        return info

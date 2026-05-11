"""ExperimentDesignerAgent — agent.marketer.experiment_designer

Designs A/B test structure: holdout %, AB variant dimensions,
attribution window, and KPI alignment.
"""

from __future__ import annotations

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import (
    CampaignSpec,
    KpiType,
    MeasurementSpec,
    VariationSpec,
)

AGENT_ID = "agent.marketer.experiment_designer"

_DEFAULT_ATTRIBUTION_DAYS = {
    KpiType.CONVERSION_RATE: 7,
    KpiType.ATTACH_RATE: 7,
    KpiType.CLICK_RATE: 1,
    KpiType.OPEN_RATE: 1,
    KpiType.REVENUE: 14,
    KpiType.MARGIN: 14,
    KpiType.RETENTION: 30,
    KpiType.INCREMENTAL: 14,
}


class ExperimentDesignerAgent:
    """Design experiment structure for a campaign.

    Input:  CampaignSpec
    Output: (VariationSpec, updated MeasurementSpec)
    """

    def run(
        self,
        spec: CampaignSpec,
        context_pack: ContextPack,
    ) -> tuple[VariationSpec, MeasurementSpec | None]:
        """Design AB test and attribution plan."""
        measurement = spec.measurement

        # Holdout size
        holdout_pct = self._holdout_percent(spec)

        # Variation dimensions
        dimensions = self._variation_dimensions(spec)

        # Attribution window
        attribution_days = self._attribution_window(measurement)

        # Update measurement with attribution
        updated_measurement: MeasurementSpec | None = None
        if measurement:
            updated_measurement = MeasurementSpec(
                primary_kpi=measurement.primary_kpi,
                primary_kpi_type=measurement.primary_kpi_type,
                primary_kpi_subtype=measurement.primary_kpi_subtype,
                secondary_kpis=self._secondary_kpis(spec, measurement),
                attribution_window_days=attribution_days,
                holdout_percent=holdout_pct,
            )
        else:
            updated_measurement = MeasurementSpec(
                primary_kpi=None,
                attribution_window_days=attribution_days,
                holdout_percent=holdout_pct,
            )

        variation = VariationSpec(
            dimensions=dimensions,
            variant_count=2,
            holdout_percent=holdout_pct,
        )

        return variation, updated_measurement

    def _holdout_percent(self, spec: CampaignSpec) -> float:
        """Determine holdout percent based on campaign type."""
        defaults = {
            "transactional": 10.0,
            "promotional": 20.0,
            "lifecycle": 15.0,
            "rescue": 10.0,
        }
        return defaults.get(spec.campaign_type or "promotional", 10.0)

    def _variation_dimensions(self, spec: CampaignSpec) -> list[str]:
        """Determine AB variation dimensions."""
        dims = ["creative_copy"]
        if len(spec.channels) > 1:
            dims.append("channel_sequence")
        if spec.offer and spec.offer.raw_type == "discount":
            dims.append("offer_value")
        return dims

    def _attribution_window(self, measurement: MeasurementSpec | None) -> int:
        """Suggest attribution window in days."""
        if measurement is None:
            return 7
        kpi_type = measurement.primary_kpi_type
        if kpi_type and kpi_type in _DEFAULT_ATTRIBUTION_DAYS:
            return _DEFAULT_ATTRIBUTION_DAYS[kpi_type]
        return 7

    def _secondary_kpis(self, spec: CampaignSpec, measurement: MeasurementSpec) -> list[str]:
        """Add secondary KPIs aligned with primary. Guardrails NOT included here."""
        secondary: list[str] = list(measurement.secondary_kpis)

        # Add standard secondary KPIs by campaign type
        if spec.campaign_type == "transactional":
            if "click_rate" not in secondary:
                secondary.append("click_rate")
        elif spec.campaign_type == "promotional":
            if "open_rate" not in secondary:
                secondary.append("open_rate")
        elif spec.campaign_type == "rescue":
            if "click_rate" not in secondary:
                secondary.append("click_rate")
            if "conversion_rate" not in secondary:
                secondary.append("conversion_rate")

        # Remove any guardrail-like entries that might have crept in
        guardrail_like = {"consent", "dnd", "frequency_cap", "truthfulness", "safety", "pii"}
        secondary = [k for k in secondary if k.lower() not in guardrail_like]

        return secondary

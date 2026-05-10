"""Materialized MCP intelligence snapshots and recommendations."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .models import CapabilityQualityScore, McpIntelligenceSnapshot, ServerReputationScore


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MCPReportService:
    """Create and persist MCP intelligence snapshots."""

    def __init__(self, *, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.report_dir = self.state_dir / "mcp_reports"
        self.report_dir.mkdir(parents=True, exist_ok=True)

    def build_snapshot(
        self,
        *,
        capability_scores: list[CapabilityQualityScore],
        server_scores: list[ServerReputationScore],
        approval_stats: dict[str, int],
        feedback_summary: dict[str, int],
    ) -> McpIntelligenceSnapshot:
        recommendations: list[str] = []
        low_caps = [item for item in capability_scores if item.composite_score < 45][:5]
        for item in low_caps:
            recommendations.append(f"downrank:{item.qualified_name}")
        degraded = [
            item for item in server_scores if item.state in {"degraded", "quarantined", "blocked"}
        ]
        for item in degraded[:5]:
            recommendations.append(f"review_server:{item.server_id}:{item.state}")
        if feedback_summary.get("failure", 0) > feedback_summary.get("success", 0):
            recommendations.append("review_mcp_task_fit")
        return McpIntelligenceSnapshot(
            created_at=utc_now_iso(),
            capability_scores=tuple(capability_scores),
            server_scores=tuple(server_scores),
            approval_stats=approval_stats,
            feedback_summary=feedback_summary,
            recommendations=tuple(recommendations),
        )

    def write_snapshot(self, snapshot: McpIntelligenceSnapshot) -> McpIntelligenceSnapshot:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        json_path = self.report_dir / f"mcp_snapshot_{stamp}.json"
        md_path = self.report_dir / f"mcp_snapshot_{stamp}.md"
        json_path.write_text(json.dumps(snapshot.to_dict(), indent=2), encoding="utf-8")
        md_path.write_text(self._to_markdown(snapshot), encoding="utf-8")
        return McpIntelligenceSnapshot(
            created_at=snapshot.created_at,
            capability_scores=snapshot.capability_scores,
            server_scores=snapshot.server_scores,
            approval_stats=snapshot.approval_stats,
            feedback_summary=snapshot.feedback_summary,
            recommendations=snapshot.recommendations,
            json_path=str(json_path),
            markdown_path=str(md_path),
        )

    def latest_snapshot(self) -> dict[str, str] | None:
        candidates = sorted(self.report_dir.glob("mcp_snapshot_*.json"))
        if not candidates:
            return None
        latest = candidates[-1]
        return {
            "json_path": str(latest),
            "markdown_path": str(latest.with_suffix(".md")),
        }

    @staticmethod
    def _to_markdown(snapshot: McpIntelligenceSnapshot) -> str:
        lines = ["# MCP Intelligence Snapshot", "", f"Created: {snapshot.created_at}", ""]
        lines.append("## Recommendations")
        if snapshot.recommendations:
            for item in snapshot.recommendations:
                lines.append(f"- {item}")
        else:
            lines.append("- no immediate action")
        lines.extend(["", "## Top Capabilities"])
        for item in snapshot.capability_scores[:10]:
            lines.append(f"- {item.qualified_name}: {item.composite_score:.2f}")
        lines.extend(["", "## Server States"])
        for item in snapshot.server_scores[:10]:
            lines.append(f"- {item.server_id}: {item.state} ({item.reputation_score:.2f})")
        lines.extend(
            [
                "",
                "## Approval Stats",
                json.dumps(snapshot.approval_stats, indent=2),
                "",
                "## Feedback Summary",
                json.dumps(snapshot.feedback_summary, indent=2),
            ]
        )
        return "\n".join(lines) + "\n"

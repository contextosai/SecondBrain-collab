"""ReportBuilder — fluent API for assembling structured reports.

Also contains factory functions for building reports from dataset analysis results.
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from brain.reports.models import Report, Section, TableBlock

if TYPE_CHECKING:
    from brain.datasets.models import DataProfile, JoinReport


class ReportBuilder:
    """Fluent builder for structured reports.

    Example::

        report = (
            ReportBuilder("Weekly Sales Report", summary="Summary text.", source="sales.csv")
            .add_section("Overview", "Revenue was up 12% vs last week.")
            .add_table_section(
                "Top Products",
                "Ranked by units sold.",
                headers=["Product", "Units", "Revenue"],
                rows=[["Widget A", "1,200", "$24,000"]],
            )
            .add_caveat("Data excludes refunds processed after cutoff.")
            .build()
        )
    """

    def __init__(self, title: str, summary: str = "", source: str = "") -> None:
        self._title = title
        self._summary = summary
        self._source = source
        self._sections: list[Section] = []
        self._caveats: list[str] = []

    def add_section(
        self,
        title: str,
        body: str,
        caveats: list[str] | None = None,
    ) -> "ReportBuilder":
        """Add a text-only section."""
        self._sections.append(Section(title=title, body=body, caveats=caveats or []))
        return self

    def add_table_section(
        self,
        title: str,
        body: str,
        headers: list[str],
        rows: list[list[str]],
        caption: str = "",
        caveats: list[str] | None = None,
    ) -> "ReportBuilder":
        """Add a section containing a table."""
        table = TableBlock(headers=headers, rows=rows, caption=caption)
        self._sections.append(Section(title=title, body=body, table=table, caveats=caveats or []))
        return self

    def add_caveat(self, caveat: str) -> "ReportBuilder":
        """Add a top-level caveat to the report."""
        self._caveats.append(caveat)
        return self

    def build(self) -> Report:
        """Assemble and return the Report."""
        return Report(
            title=self._title,
            summary=self._summary,
            sections=self._sections,
            caveats=self._caveats,
            generated_at=datetime.datetime.now(datetime.timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z"),
            source=self._source,
        )


# ---------------------------------------------------------------------------
# Factory functions
# ---------------------------------------------------------------------------


def report_from_profile(profile: "DataProfile", title: str | None = None) -> Report:
    """Build a Report from a DataProfile."""
    import os

    fname = os.path.basename(profile.path)
    report_title = title or f"Dataset Profile — {fname}"
    summary = (
        f"Profile of **{fname}**: {profile.rows:,} rows × {profile.cols} columns "
        f"({profile.format.upper()}, {_fmt_bytes(profile.file_size_bytes)})."
    )

    builder = ReportBuilder(report_title, summary=summary, source=profile.path)

    # Overview section
    overview = (
        f"- **Rows:** {profile.rows:,}\n"
        f"- **Columns:** {profile.cols}\n"
        f"- **Format:** {profile.format.upper()}\n"
        f"- **File size:** {_fmt_bytes(profile.file_size_bytes)}\n"
        f"- **Candidate keys:** {', '.join(profile.candidate_keys) or 'none detected'}\n"
        f"- **Profiled at:** {profile.profiled_at}"
    )
    builder.add_section("Overview", overview)

    # Column stats table
    if profile.columns:
        col_rows = [
            [
                c.name,
                c.dtype,
                f"{c.null_count} ({c.null_rate:.1%})",
                str(c.unique_count),
                "yes" if c.is_candidate_key else "",
                ", ".join(str(v) for v in c.sample_values[:3]),
            ]
            for c in profile.columns
        ]
        builder.add_table_section(
            title="Column Statistics",
            body="Per-column null rates, unique counts, data types, and sample values.",
            headers=["Column", "Type", "Nulls", "Unique", "Key?", "Samples"],
            rows=col_rows,
            caption="Null rate shown as count (percentage of total rows).",
        )

    # Numeric ranges section
    numeric_cols = [c for c in profile.columns if c.dtype in ("int", "float")]
    if numeric_cols:
        num_rows = [[c.name, c.dtype, str(c.min_val), str(c.max_val)] for c in numeric_cols]
        builder.add_table_section(
            title="Numeric Ranges",
            body="Min/max values for numeric columns.",
            headers=["Column", "Type", "Min", "Max"],
            rows=num_rows,
        )

    # Caveats
    for cav in profile.caveats:
        builder.add_caveat(cav)

    return builder.build()


def report_from_join(join: "JoinReport", title: str | None = None) -> Report:
    """Build a Report from a JoinReport."""
    import os

    left_name = os.path.basename(join.left_path)
    right_name = os.path.basename(join.right_path)
    report_title = title or f"Join Coverage — {left_name} ⋈ {right_name} on '{join.join_key}'"
    summary = (
        f"Join quality analysis for **{left_name}** ← {join.join_key} → **{right_name}**. "
        f"Cardinality: **{join.cardinality}**. "
        f"Left match rate: **{join.match_rate_left:.1%}**, "
        f"Right match rate: **{join.match_rate_right:.1%}**."
    )

    builder = ReportBuilder(report_title, summary=summary)

    # Summary table
    summary_rows = [
        ["Left rows", str(join.left_rows)],
        ["Right rows", str(join.right_rows)],
        ["Matched keys", str(join.matched_rows)],
        ["Left orphans", str(join.left_orphans)],
        ["Right orphans", str(join.right_orphans)],
        ["Left match rate", f"{join.match_rate_left:.1%}"],
        ["Right match rate", f"{join.match_rate_right:.1%}"],
        ["Cardinality", join.cardinality],
    ]
    builder.add_table_section(
        title="Join Coverage Summary",
        body=(
            f"Key column: `{join.join_key}`. "
            "Orphans are keys present in one dataset but absent in the other."
        ),
        headers=["Metric", "Value"],
        rows=summary_rows,
    )

    verdict = _join_verdict(join)
    builder.add_section("Recommendation", verdict)

    for cav in join.caveats:
        builder.add_caveat(cav)

    return builder.build()


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n //= 1024
    return f"{n:.1f} TB"


def _join_verdict(join: "JoinReport") -> str:
    if (
        join.match_rate_left >= 0.95
        and join.match_rate_right >= 0.95
        and join.cardinality in ("1:1", "1:N", "M:1")
    ):
        return (
            "Join quality looks **good**. Match rates are high and cardinality is well-defined. "
            "Safe to proceed with an INNER JOIN."
        )
    issues = []
    if join.match_rate_left < 0.8:
        issues.append(f"low left match rate ({join.match_rate_left:.1%})")
    if join.match_rate_right < 0.8:
        issues.append(f"low right match rate ({join.match_rate_right:.1%})")
    if join.cardinality == "M:N":
        issues.append("M:N cardinality will explode row count")
    if issues:
        return (
            f"Join has **potential issues**: {'; '.join(issues)}. "
            "Consider using a LEFT JOIN to preserve left rows, or investigate the orphan keys "
            "before merging."
        )
    return "Join quality is **acceptable** but review caveats above before proceeding."

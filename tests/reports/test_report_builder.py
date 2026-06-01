"""Tests for brain.reports — builder, renderer (md/html/docx), factory functions."""

from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path

import pytest

from brain.reports.builder import ReportBuilder, report_from_join, report_from_profile
from brain.reports.models import Report
from brain.reports.renderer import export, render_docx, render_html, render_markdown

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def simple_report() -> Report:
    return (
        ReportBuilder("Test Report", summary="A test summary.", source="data.csv")
        .add_section("Overview", "This is the overview section.")
        .add_table_section(
            "Metrics",
            "Key metrics.",
            headers=["Name", "Value"],
            rows=[["Revenue", "$1,000"], ["Users", "50"]],
            caption="Q1 2026",
        )
        .add_caveat("Data is preliminary.")
        .build()
    )


@pytest.fixture
def sample_profile():
    import csv as _csv

    from brain.datasets.profiler import profile_dataset

    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "data.csv"
        rows = [
            {"id": "1", "name": "Alice", "score": "95.5"},
            {"id": "2", "name": "Bob", "score": "80.0"},
            {"id": "3", "name": "Carol", "score": "72.3"},
        ]
        with open(path, "w", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=["id", "name", "score"])
            w.writeheader()
            w.writerows(rows)
        yield profile_dataset(path)


@pytest.fixture
def sample_join():
    import csv as _csv

    from brain.datasets.joiner import check_join

    with tempfile.TemporaryDirectory() as tmpdir:
        left = Path(tmpdir) / "left.csv"
        right = Path(tmpdir) / "right.csv"
        with open(left, "w", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=["id", "a"])
            w.writeheader()
            w.writerows([{"id": "1", "a": "x"}, {"id": "2", "a": "y"}, {"id": "3", "a": "z"}])
        with open(right, "w", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=["id", "b"])
            w.writeheader()
            w.writerows([{"id": "1", "b": "p"}, {"id": "2", "b": "q"}])
        yield check_join(left, right, "id")


# ===========================================================================
# ReportBuilder tests
# ===========================================================================


class TestReportBuilder:
    def test_builds_report(self, simple_report: Report) -> None:
        assert isinstance(simple_report, Report)
        assert simple_report.title == "Test Report"
        assert simple_report.summary == "A test summary."

    def test_sections_added(self, simple_report: Report) -> None:
        assert len(simple_report.sections) == 2
        assert simple_report.sections[0].title == "Overview"
        assert simple_report.sections[1].title == "Metrics"

    def test_table_in_section(self, simple_report: Report) -> None:
        metrics_section = simple_report.sections[1]
        assert metrics_section.table is not None
        assert metrics_section.table.headers == ["Name", "Value"]
        assert metrics_section.table.rows[0] == ["Revenue", "$1,000"]

    def test_caveats_added(self, simple_report: Report) -> None:
        assert "Data is preliminary." in simple_report.caveats

    def test_generated_at_set(self, simple_report: Report) -> None:
        assert simple_report.generated_at != ""
        assert "Z" in simple_report.generated_at  # ISO format

    def test_source_set(self, simple_report: Report) -> None:
        assert simple_report.source == "data.csv"

    def test_author_default(self, simple_report: Report) -> None:
        assert simple_report.author == "SecondBrain"

    def test_to_dict(self, simple_report: Report) -> None:
        d = simple_report.to_dict()
        assert "title" in d
        assert "sections" in d
        assert len(d["sections"]) == 2

    def test_to_json(self, simple_report: Report) -> None:
        j = simple_report.to_json()
        parsed = json.loads(j)
        assert parsed["title"] == "Test Report"

    def test_section_caveats(self) -> None:
        r = ReportBuilder("T").add_section("S", "body", caveats=["caveat1"]).build()
        assert r.sections[0].caveats == ["caveat1"]

    def test_empty_report(self) -> None:
        r = ReportBuilder("Empty").build()
        assert r.sections == []
        assert r.caveats == []


# ===========================================================================
# Factory function tests
# ===========================================================================


class TestFactoryFunctions:
    def test_report_from_profile_has_sections(self, sample_profile) -> None:
        r = report_from_profile(sample_profile)
        assert r.title.startswith("Dataset Profile")
        assert len(r.sections) >= 2  # Overview + Column Statistics

    def test_report_from_profile_column_table(self, sample_profile) -> None:
        r = report_from_profile(sample_profile)
        col_section = next(s for s in r.sections if "Column" in s.title)
        assert col_section.table is not None
        assert "Column" in col_section.table.headers

    def test_report_from_profile_custom_title(self, sample_profile) -> None:
        r = report_from_profile(sample_profile, title="My Custom Title")
        assert r.title == "My Custom Title"

    def test_report_from_join_has_sections(self, sample_join) -> None:
        r = report_from_join(sample_join)
        assert len(r.sections) >= 2  # Summary + Recommendation

    def test_report_from_join_summary_table(self, sample_join) -> None:
        r = report_from_join(sample_join)
        summary = r.sections[0]
        assert summary.table is not None
        assert "Cardinality" in [row[0] for row in summary.table.rows]

    def test_report_from_join_caveats_propagated(self, sample_join) -> None:
        r = report_from_join(sample_join)
        # sample_join has left_orphans=1, so caveats should exist
        assert len(r.caveats) > 0


# ===========================================================================
# Renderer tests
# ===========================================================================


class TestMarkdownRenderer:
    def test_title_in_output(self, simple_report: Report) -> None:
        md = render_markdown(simple_report)
        assert "# Test Report" in md

    def test_section_headings(self, simple_report: Report) -> None:
        md = render_markdown(simple_report)
        assert "## Overview" in md
        assert "## Metrics" in md

    def test_table_syntax(self, simple_report: Report) -> None:
        md = render_markdown(simple_report)
        assert "| Name | Value |" in md
        assert "| Revenue | $1,000 |" in md

    def test_caveats_in_output(self, simple_report: Report) -> None:
        md = render_markdown(simple_report)
        assert "Data is preliminary." in md

    def test_footer_present(self, simple_report: Report) -> None:
        md = render_markdown(simple_report)
        assert "data.csv" in md


class TestHTMLRenderer:
    def test_html_structure(self, simple_report: Report) -> None:
        html = render_html(simple_report)
        assert "<html" in html
        assert "<h1>" in html
        assert "Test Report" in html

    def test_table_in_html(self, simple_report: Report) -> None:
        html = render_html(simple_report)
        assert "<table" in html
        assert "Revenue" in html

    def test_caveats_in_html(self, simple_report: Report) -> None:
        html = render_html(simple_report)
        assert "Data is preliminary." in html


class TestDocxRenderer:
    def test_docx_is_bytes(self, simple_report: Report) -> None:
        pytest.importorskip("docx")  # python-docx ships with the [documents] extra
        data = render_docx(simple_report)
        assert isinstance(data, bytes)
        assert len(data) > 100

    def test_docx_valid_zip(self, simple_report: Report) -> None:
        pytest.importorskip("docx")  # python-docx ships with the [documents] extra
        import zipfile

        data = render_docx(simple_report)
        buf = io.BytesIO(data)
        # .docx files are ZIP archives
        assert zipfile.is_zipfile(buf)


# ===========================================================================
# Export tests
# ===========================================================================


class TestExport:
    def test_export_md(self, simple_report: Report, tmp_path: Path) -> None:
        out = tmp_path / "report.md"
        result = export(simple_report, out, format="md")
        assert result == out
        assert out.exists()
        assert "Test Report" in out.read_text()

    def test_export_html(self, simple_report: Report, tmp_path: Path) -> None:
        out = tmp_path / "report.html"
        export(simple_report, out, format="html")
        assert out.exists()
        assert "<html" in out.read_text()

    def test_export_docx(self, simple_report: Report, tmp_path: Path) -> None:
        pytest.importorskip("docx")  # python-docx ships with the [documents] extra
        out = tmp_path / "report.docx"
        export(simple_report, out, format="docx")
        assert out.exists()
        assert out.stat().st_size > 100

    def test_export_creates_parent_dirs(self, simple_report: Report, tmp_path: Path) -> None:
        out = tmp_path / "nested" / "deep" / "report.md"
        export(simple_report, out, format="md")
        assert out.exists()

    def test_export_unknown_format_raises(self, simple_report: Report, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Unknown format"):
            export(simple_report, tmp_path / "r.xyz", format="xyz")  # type: ignore[arg-type]

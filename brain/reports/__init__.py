"""brain.reports — structured report building and multi-format rendering."""

from brain.reports.builder import ReportBuilder, report_from_join, report_from_profile
from brain.reports.models import Report, Section, TableBlock
from brain.reports.renderer import export, render_docx, render_html, render_markdown

__all__ = [
    "Report",
    "Section",
    "TableBlock",
    "ReportBuilder",
    "report_from_profile",
    "report_from_join",
    "render_markdown",
    "render_html",
    "render_docx",
    "export",
]

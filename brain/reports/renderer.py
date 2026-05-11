"""Report renderers — markdown, HTML, and .docx output."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from brain.reports.models import Report, TableBlock

FormatLiteral = Literal["md", "html", "docx"]


def render_markdown(report: Report) -> str:
    """Render a Report to GitHub-flavoured Markdown."""
    lines: list[str] = []

    lines.append(f"# {report.title}")
    lines.append("")
    if report.summary:
        lines.append(report.summary)
        lines.append("")

    if report.caveats:
        lines.append("## Caveats")
        for cav in report.caveats:
            lines.append(f"> **Note:** {cav}")
        lines.append("")

    for section in report.sections:
        lines.append(f"## {section.title}")
        lines.append("")
        if section.body:
            lines.append(section.body)
            lines.append("")
        if section.table:
            lines.extend(_md_table(section.table))
            lines.append("")
        if section.caveats:
            for cav in section.caveats:
                lines.append(f"*Caveat: {cav}*")
            lines.append("")

    # Footer
    parts: list[str] = []
    if report.generated_at:
        parts.append(f"Generated: {report.generated_at}")
    if report.source:
        parts.append(f"Source: `{report.source}`")
    if report.author:
        parts.append(f"Author: {report.author}")
    if parts:
        lines.append("---")
        lines.append("  ".join(parts))

    return "\n".join(lines)


def render_html(report: Report) -> str:
    """Render a Report to a self-contained HTML page."""
    try:
        from jinja2 import Environment
    except ImportError:
        return _render_html_plain(report)

    env = Environment(autoescape=True)
    template = env.from_string(_HTML_TEMPLATE)
    return template.render(report=report, md_table=_html_table)


def render_docx(report: Report) -> bytes:
    """Render a Report to a .docx byte string (requires python-docx)."""
    try:
        import docx  # type: ignore[import]
    except ImportError as exc:
        raise ImportError("python-docx is required to render .docx reports") from exc

    import io

    document = docx.Document()
    document.add_heading(report.title, level=0)

    if report.summary:
        document.add_paragraph(report.summary)

    if report.caveats:
        document.add_heading("Caveats", level=1)
        for cav in report.caveats:
            p = document.add_paragraph()
            p.add_run("Note: ").bold = True
            p.add_run(cav).italic = True

    for section in report.sections:
        document.add_heading(section.title, level=1)
        if section.body:
            document.add_paragraph(section.body)
        if section.table:
            _docx_table(document, section.table)
        if section.caveats:
            for cav in section.caveats:
                p = document.add_paragraph()
                p.add_run("Caveat: ").bold = True
                p.add_run(cav).italic = True

    # Footer paragraph
    footer_parts = []
    if report.generated_at:
        footer_parts.append(f"Generated: {report.generated_at}")
    if report.source:
        footer_parts.append(f"Source: {report.source}")
    if report.author:
        footer_parts.append(f"Author: {report.author}")
    if footer_parts:
        p = document.add_paragraph(" | ".join(footer_parts))
        p.runs[0].italic = True

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def export(report: Report, path: str | Path, format: FormatLiteral = "md") -> Path:
    """Render a report and write it to a file.

    Args:
        report: The Report to export.
        path: Destination file path.
        format: One of "md", "html", "docx".

    Returns:
        The written file path.
    """
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    if format == "md":
        out.write_text(render_markdown(report), encoding="utf-8")
    elif format == "html":
        out.write_text(render_html(report), encoding="utf-8")
    elif format == "docx":
        out.write_bytes(render_docx(report))
    else:
        raise ValueError(f"Unknown format '{format}'. Choose: md, html, docx")

    return out


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _md_table(table: TableBlock) -> list[str]:
    lines: list[str] = []
    if table.caption:
        lines.append(f"*{table.caption}*")
        lines.append("")
    # Header row
    header_line = "| " + " | ".join(table.headers) + " |"
    sep_line = "| " + " | ".join("---" for _ in table.headers) + " |"
    lines.append(header_line)
    lines.append(sep_line)
    for row in table.rows:
        # Pad/truncate to header count
        padded = list(row) + [""] * max(0, len(table.headers) - len(row))
        lines.append("| " + " | ".join(str(v) for v in padded[: len(table.headers)]) + " |")
    return lines


def _html_table(table: TableBlock) -> str:
    lines = ['<table class="report-table">']
    if table.caption:
        lines.append(f"  <caption>{table.caption}</caption>")
    lines.append("  <thead><tr>")
    for h in table.headers:
        lines.append(f"    <th>{h}</th>")
    lines.append("  </tr></thead>")
    lines.append("  <tbody>")
    for row in table.rows:
        lines.append("  <tr>")
        padded = list(row) + [""] * max(0, len(table.headers) - len(row))
        for val in padded[: len(table.headers)]:
            lines.append(f"    <td>{val}</td>")
        lines.append("  </tr>")
    lines.append("  </tbody>")
    lines.append("</table>")
    return "\n".join(lines)


def _docx_table(document: object, table: TableBlock) -> None:  # type: ignore[type-arg]
    tbl = document.add_table(rows=1 + len(table.rows), cols=len(table.headers))
    tbl.style = "Table Grid"

    # Header row
    hdr_cells = tbl.rows[0].cells
    for i, h in enumerate(table.headers):
        hdr_cells[i].text = h
        for para in hdr_cells[i].paragraphs:
            for run in para.runs:
                run.bold = True

    # Data rows
    for ri, row in enumerate(table.rows, start=1):
        row_cells = tbl.rows[ri].cells
        padded = list(row) + [""] * max(0, len(table.headers) - len(row))
        for ci, val in enumerate(padded[: len(table.headers)]):
            row_cells[ci].text = str(val)


def _render_html_plain(report: Report) -> str:
    """Minimal HTML fallback when Jinja2 is unavailable."""
    parts = [
        "<!DOCTYPE html><html><head>",
        f"<title>{_esc(report.title)}</title>",
        "<meta charset='utf-8'>",
        "</head><body>",
        f"<h1>{_esc(report.title)}</h1>",
    ]
    if report.summary:
        parts.append(f"<p>{_esc(report.summary)}</p>")
    for section in report.sections:
        parts.append(f"<h2>{_esc(section.title)}</h2>")
        if section.body:
            parts.append(f"<p>{_esc(section.body)}</p>")
        if section.table:
            parts.append(_html_table(section.table))
    parts.append("</body></html>")
    return "\n".join(parts)


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{{ report.title }}</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
           max-width: 960px; margin: 2rem auto; padding: 0 1rem; color: #222; }
    h1 { border-bottom: 2px solid #0066cc; padding-bottom: .4rem; }
    h2 { color: #0055aa; margin-top: 2rem; }
    .report-table { border-collapse: collapse; width: 100%; margin: 1rem 0; font-size: .9em; }
    .report-table th, .report-table td { border: 1px solid #ccc; padding: .4rem .7rem; text-align: left; }
    .report-table th { background: #e8f0fe; font-weight: 600; }
    .caveat { background: #fff8dc; border-left: 4px solid #f0a500;
              padding: .5rem 1rem; margin: .5rem 0; font-size: .9em; }
    .footer { margin-top: 3rem; padding-top: .5rem; border-top: 1px solid #ddd;
              font-size: .8em; color: #666; }
  </style>
</head>
<body>
  <h1>{{ report.title }}</h1>
  {% if report.summary %}<p>{{ report.summary }}</p>{% endif %}

  {% if report.caveats %}
  <h2>Caveats</h2>
  {% for cav in report.caveats %}
  <div class="caveat"><strong>Note:</strong> {{ cav }}</div>
  {% endfor %}
  {% endif %}

  {% for section in report.sections %}
  <h2>{{ section.title }}</h2>
  {% if section.body %}<p>{{ section.body }}</p>{% endif %}
  {% if section.table %}{{ md_table(section.table) | safe }}{% endif %}
  {% for cav in section.caveats %}
  <div class="caveat"><em>Caveat: {{ cav }}</em></div>
  {% endfor %}
  {% endfor %}

  {% if report.generated_at or report.source or report.author %}
  <div class="footer">
    {% if report.generated_at %}Generated: {{ report.generated_at }}{% endif %}
    {% if report.source %} &bull; Source: <code>{{ report.source }}</code>{% endif %}
    {% if report.author %} &bull; {{ report.author }}{% endif %}
  </div>
  {% endif %}
</body>
</html>
"""  # noqa: E501

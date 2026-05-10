"""Static HTML rendering for autotune review artifacts."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any


def render_review_site(
    *, output_root: Path, summaries: dict[str, dict[str, Any]]
) -> dict[str, Path]:
    output_root.mkdir(parents=True, exist_ok=True)
    pages = {
        "index": output_root / "index.html",
        "promotions": output_root / "promotions.html",
        "benchmarks": output_root / "benchmarks.html",
        "lanes": output_root / "lanes.html",
        "sessions": output_root / "sessions.html",
        "improvement": output_root / "improvement.html",
    }
    pages["index"].write_text(
        _page(
            title="Autotune Review",
            body="\n".join(
                [
                    _summary_cards(summaries["review_summary"]),
                    _link_list(
                        [
                            ("Promotions", "promotions.html"),
                            ("Benchmark Triage", "benchmarks.html"),
                            ("Lane Health", "lanes.html"),
                            ("Conversation Improvement", "improvement.html"),
                            ("Sessions", "sessions.html"),
                        ]
                    ),
                ]
            ),
        ),
        encoding="utf-8",
    )
    pages["promotions"].write_text(
        _page(
            title="Promotions",
            body="\n".join(
                [
                    _records_table(
                        summaries["promotions_summary"]["items"],
                        columns=[
                            "promotion_id",
                            "lane",
                            "review_state",
                            "confirmation_status",
                            "computed_review_priority",
                        ],
                    ),
                    "<h2>Blocked Promotion Attempts</h2>",
                    _records_table(
                        summaries["promotions_summary"].get("blocked_items", []),
                        columns=["run_id", "lane", "gate_reasons", "gate_warnings"],
                    ),
                ]
            ),
        ),
        encoding="utf-8",
    )
    pages["benchmarks"].write_text(
        _page(
            title="Benchmark Triage",
            body=_records_table(
                summaries["benchmark_triage_summary"]["items"],
                columns=[
                    "candidate_id",
                    "lane",
                    "status",
                    "origin",
                    "failure_type",
                    "severity",
                    "triage_priority",
                ],
            ),
        ),
        encoding="utf-8",
    )
    pages["lanes"].write_text(
        _page(
            title="Lane Health",
            body=_records_table(
                summaries["lane_health_summary"]["items"],
                columns=["lane", "state", "intervention_priority", "prompt_smoke_saturated"],
            ),
        ),
        encoding="utf-8",
    )
    pages["sessions"].write_text(
        _page(
            title="Sessions",
            body=_records_table(
                summaries["review_summary"]["sessions"],
                columns=["session_id", "title", "status", "scheduler", "pack"],
            ),
        ),
        encoding="utf-8",
    )
    pages["improvement"].write_text(
        _page(
            title="Conversation Improvement",
            body=_records_table(
                summaries["conversation_improvement_summary"]["top_unresolved_cases"],
                columns=[
                    "improvement_case_id",
                    "batch_id",
                    "route",
                    "priority_score",
                    "query",
                ],
            ),
        ),
        encoding="utf-8",
    )
    return pages


def _page(*, title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    :root {{
      --bg: #f4efe8;
      --panel: #fffaf3;
      --ink: #1f1b18;
      --accent: #8b4d26;
      --muted: #6b625c;
      --line: #d9ccb7;
    }}
    body {{
      margin: 0;
      font-family: "Iowan Old Style", "Palatino Linotype", "Book Antiqua", serif;
      background: radial-gradient(circle at top, #fffdf9 0%, var(--bg) 60%, #ece2d3 100%);
      color: var(--ink);
    }}
    main {{
      max-width: 1080px;
      margin: 0 auto;
      padding: 32px 20px 48px;
    }}
    h1 {{
      margin: 0 0 16px;
      font-size: 2rem;
      color: var(--accent);
    }}
    a {{
      color: var(--accent);
      text-decoration: none;
    }}
    .cards {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 24px;
    }}
    .card, .panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 14px 16px;
      box-shadow: 0 8px 30px rgba(31, 27, 24, 0.05);
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 12px;
      overflow: hidden;
    }}
    th, td {{
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
      vertical-align: top;
      text-align: left;
      font-size: 0.95rem;
    }}
    th {{
      color: var(--muted);
      font-weight: 700;
      letter-spacing: 0.02em;
    }}
    ul {{
      padding-left: 20px;
    }}
  </style>
</head>
<body>
  <main>
    <h1>{html.escape(title)}</h1>
    {body}
  </main>
</body>
</html>
"""


def _summary_cards(summary: dict[str, Any]) -> str:
    top_promotions = len(summary.get("top_promotions", []))
    top_benchmarks = len(summary.get("top_benchmarks", []))
    top_lanes = len(summary.get("top_lanes", []))
    prompt_lane = summary.get("prompt_lane", {})
    improvement = summary.get("conversation_improvement", {})
    blocked_promotions = summary.get("blocked_promotions", {})
    return (
        '<div class="cards">'
        + _card("Promotions", str(top_promotions))
        + _card("Blocked Promotions", str(blocked_promotions.get("blocked_count", 0)))
        + _card("Benchmarks", str(top_benchmarks))
        + _card("Lanes", str(top_lanes))
        + _card("Prompt Cases", str(prompt_lane.get("case_count", 0)))
        + _card("Improvement Batches", str(len(improvement.get("newest_batches", []))))
        + "</div>"
    )


def _card(title: str, value: str) -> str:
    return (
        '<section class="card">'
        f"<div>{html.escape(title)}</div>"
        f"<strong>{html.escape(value)}</strong>"
        "</section>"
    )


def _link_list(links: list[tuple[str, str]]) -> str:
    items = "".join(
        f'<li><a href="{html.escape(path)}">{html.escape(label)}</a></li>' for label, path in links
    )
    return f'<section class="panel"><ul>{items}</ul></section>'


def _records_table(records: list[dict[str, Any]], *, columns: list[str]) -> str:
    head = "".join(f"<th>{html.escape(column)}</th>" for column in columns)
    rows = []
    for record in records:
        cells = []
        for column in columns:
            value = record.get(column)
            if isinstance(value, (dict, list)):
                rendered = html.escape(str(value))
            else:
                rendered = html.escape("" if value is None else str(value))
            cells.append(f"<td>{rendered}</td>")
        rows.append(f"<tr>{''.join(cells)}</tr>")
    body = "".join(rows) or f'<tr><td colspan="{len(columns)}">No items.</td></tr>'
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"

"""Governance dashboard HTML generator for ``sb serve /dashboard``.

Renders a self-refreshing HTML page that shows live SecondBrain state:
- System summary (version, uptime, safety mode)
- Recent events from the append-only audit log
- Recent tool calls with latency and status
- Provider health status
- Kernel budget snapshot (if available)

The page uses only inline CSS (no JS) and a meta-refresh tag so it works
in any browser without a build step or CDN dependency.
"""

from __future__ import annotations

import html
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import brain

_VERSION = getattr(brain, "__version__", "0.3.0")
_STARTED_AT = datetime.now(timezone.utc)

_STATUS_COLOURS = {
    "completed": "#22c55e",
    "ok": "#22c55e",
    "pass": "#22c55e",
    "failed": "#ef4444",
    "error": "#ef4444",
    "running": "#3b82f6",
    "pending": "#f59e0b",
    "skipped": "#94a3b8",
}

_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, monospace;
  background: #0f172a; color: #e2e8f0; font-size: 14px; line-height: 1.6;
}
header {
  background: #1e293b; border-bottom: 1px solid #334155;
  padding: 14px 24px; display: flex; align-items: center; gap: 16px;
}
.logo { font-size: 18px; font-weight: 700; color: #38bdf8; letter-spacing: -.5px; }
.pill {
  font-size: 11px; padding: 2px 8px; border-radius: 999px;
  background: #334155; color: #94a3b8; font-weight: 500;
}
.pill.green { background: #14532d; color: #86efac; }
.spacer { flex: 1; }
.refresh-note { font-size: 11px; color: #475569; }
main { padding: 24px; display: grid; gap: 24px; }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px,1fr)); gap: 12px; }
.card {
  background: #1e293b; border: 1px solid #334155; border-radius: 8px;
  padding: 16px 18px;
}
.card .label { font-size: 11px; color: #64748b; text-transform: uppercase; letter-spacing: .5px; }
.card .value { font-size: 22px; font-weight: 700; color: #f8fafc; margin-top: 4px; }
.card .sub { font-size: 11px; color: #64748b; margin-top: 2px; }
.section { background: #1e293b; border: 1px solid #334155; border-radius: 8px; overflow: hidden; }
.section-header {
  padding: 12px 18px; border-bottom: 1px solid #334155;
  font-size: 12px; font-weight: 600; color: #94a3b8;
  text-transform: uppercase; letter-spacing: .6px;
}
table { width: 100%; border-collapse: collapse; }
th {
  text-align: left; font-size: 11px; color: #64748b; font-weight: 500;
  padding: 8px 16px; border-bottom: 1px solid #1e293b;
  background: #0f172a; text-transform: uppercase; letter-spacing: .4px;
}
td { padding: 8px 16px; border-bottom: 1px solid #1e293b; font-size: 12px; }
tr:last-child td { border-bottom: none; }
tr:hover td { background: #1e293b55; }
.badge {
  display: inline-block; padding: 1px 7px; border-radius: 4px; font-size: 11px; font-weight: 600;
}
.ts { color: #475569; font-size: 11px; }
.mono { font-family: monospace; font-size: 11px; color: #94a3b8; }
.empty { padding: 24px; text-align: center; color: #475569; font-size: 12px; }
.provider-row { display: flex; align-items: center; gap: 8px; padding: 10px 16px;
  border-bottom: 1px solid #1e293b; }
.provider-row:last-child { border-bottom: none; }
.dot { width: 8px; height: 8px; border-radius: 50%; background: #22c55e; }
.dot.warn { background: #f59e0b; }
.dot.fail { background: #ef4444; }
"""


def _esc(s: Any) -> str:
    return html.escape(str(s or ""))


def _status_badge(status: str) -> str:
    colour = _STATUS_COLOURS.get(str(status).lower(), "#64748b")
    return f'<span class="badge" style="background:{colour}22;color:{colour}">{_esc(status)}</span>'


def _uptime() -> str:
    delta = datetime.now(timezone.utc) - _STARTED_AT
    h, rem = divmod(int(delta.total_seconds()), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _short_ts(ts_str: str | None) -> str:
    if not ts_str:
        return "—"
    try:
        dt = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
        return dt.strftime("%H:%M:%S")
    except Exception:
        return str(ts_str)[:19]


def _provider_rows(settings: Any) -> str:
    """Render provider health rows."""
    rows = []
    try:
        providers = getattr(settings.resilience, "providers", []) or []
        keys = {
            "openai": bool(__import__("os").environ.get("OPENAI_API_KEY")),
            "anthropic": bool(__import__("os").environ.get("ANTHROPIC_API_KEY")),
            "gemini": bool(__import__("os").environ.get("GOOGLE_API_KEY")),
            "qwen": bool(__import__("os").environ.get("DASHSCOPE_API_KEY")),
            "ollama": True,  # local, always potentially available
            "local": True,
        }
        for name in providers:
            ready = keys.get(str(name).lower(), False)
            dot_class = "dot" if ready else "dot fail"
            status = "ready" if ready else "no API key"
            rows.append(
                f'<div class="provider-row">'
                f'<div class="{dot_class}"></div>'
                f'<span style="flex:1;font-weight:500">{_esc(name)}</span>'
                f'<span class="mono">{_esc(status)}</span>'
                f"</div>"
            )
    except Exception:
        rows.append('<div class="empty">Provider info unavailable</div>')
    return "\n".join(rows) if rows else '<div class="empty">No providers configured</div>'


def _event_rows(events: list[dict]) -> str:
    if not events:
        return '<tr><td colspan="5" class="empty">No events yet — run sb ingest or sb ask to start.</td></tr>'  # noqa: E501
    rows = []
    for ev in events:
        ts = _short_ts(ev.get("ts") or ev.get("timestamp"))
        etype = _esc(ev.get("event_type", "—"))
        actor = _esc(ev.get("actor", "—"))
        status = str(ev.get("status", ""))
        session = _esc(str(ev.get("session_id", ""))[:16] or "—")
        rows.append(
            f"<tr>"
            f'<td class="ts">{ts}</td>'
            f'<td class="mono">{etype}</td>'
            f"<td>{actor}</td>"
            f"<td>{_status_badge(status) if status else '—'}</td>"
            f'<td class="mono">{session}</td>'
            f"</tr>"
        )
    return "\n".join(rows)


def _tool_rows(tool_calls: list[dict]) -> str:
    if not tool_calls:
        return '<tr><td colspan="5" class="empty">No tool calls recorded yet.</td></tr>'
    rows = []
    for tc in tool_calls:
        ts = _short_ts(tc.get("ts") or tc.get("timestamp"))
        name = _esc(tc.get("tool_name", "—"))
        status = str(tc.get("status", ""))
        latency = tc.get("latency_ms")
        lat_str = f"{latency}ms" if latency is not None else "—"
        session = _esc(str(tc.get("session_id", ""))[:16] or "—")
        rows.append(
            f"<tr>"
            f'<td class="ts">{ts}</td>'
            f'<td class="mono" style="color:#38bdf8">{name}</td>'
            f"<td>{_status_badge(status) if status else '—'}</td>"
            f'<td class="mono">{_esc(lat_str)}</td>'
            f'<td class="mono">{session}</td>'
            f"</tr>"
        )
    return "\n".join(rows)


def _stats_from_db(db_path: Path) -> dict[str, int]:
    """Read high-level counts directly from runtime DB (safe, read-only)."""
    stats: dict[str, int] = {
        "events": 0,
        "tool_calls": 0,
        "ingests": 0,
        "answers": 0,
    }
    if not db_path.exists():
        return stats
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            for table, key in [
                ("events", "events"),
                ("tool_calls", "tool_calls"),
                ("ingests", "ingests"),
                ("answers", "answers"),
            ]:
                try:
                    row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                    stats[key] = int(row[0]) if row else 0
                except Exception:
                    pass
    except Exception:
        pass
    return stats


def render_dashboard(
    *,
    settings: Any,
    events: list[dict],
    tool_calls: list[dict],
    db_path: Path | None = None,
    refresh_s: int = 15,
) -> str:
    """Return a complete HTML page string for the governance dashboard."""
    stats = _stats_from_db(db_path) if db_path else {}
    uptime = _uptime()

    provider_list = getattr(settings.resilience, "providers", []) or []
    permission_mode = getattr(getattr(settings, "policies", None), "permission_mode", "ask")

    cards_html = f"""
    <div class="cards">
      <div class="card">
        <div class="label">Version</div>
        <div class="value" style="font-size:16px">{_esc(_VERSION)}</div>
        <div class="sub">SecondBrain</div>
      </div>
      <div class="card">
        <div class="label">Uptime</div>
        <div class="value" style="font-size:16px">{_esc(uptime)}</div>
        <div class="sub">since daemon start</div>
      </div>
      <div class="card">
        <div class="label">Permission Mode</div>
        <div class="value" style="font-size:16px;color:#f59e0b">{_esc(permission_mode)}</div>
        <div class="sub">governance policy</div>
      </div>
      <div class="card">
        <div class="label">Events Logged</div>
        <div class="value">{stats.get("events", len(events))}</div>
        <div class="sub">append-only audit log</div>
      </div>
      <div class="card">
        <div class="label">Tool Calls</div>
        <div class="value">{stats.get("tool_calls", len(tool_calls))}</div>
        <div class="sub">tracked executions</div>
      </div>
      <div class="card">
        <div class="label">Providers</div>
        <div class="value">{len(provider_list)}</div>
        <div class="sub">in failover chain</div>
      </div>
      <div class="card">
        <div class="label">Ingests</div>
        <div class="value">{stats.get("ingests", 0)}</div>
        <div class="sub">documents indexed</div>
      </div>
      <div class="card">
        <div class="label">Q&amp;A Answers</div>
        <div class="value">{stats.get("answers", 0)}</div>
        <div class="sub">grounded responses</div>
      </div>
    </div>
    """

    events_html = f"""
    <div class="section">
      <div class="section-header">Recent Events (audit log)</div>
      <table>
        <thead><tr>
          <th>Time</th><th>Type</th><th>Actor</th><th>Status</th><th>Session</th>
        </tr></thead>
        <tbody>{_event_rows(events)}</tbody>
      </table>
    </div>
    """

    tools_html = f"""
    <div class="section">
      <div class="section-header">Recent Tool Calls</div>
      <table>
        <thead><tr>
          <th>Time</th><th>Tool</th><th>Status</th><th>Latency</th><th>Session</th>
        </tr></thead>
        <tbody>{_tool_rows(tool_calls)}</tbody>
      </table>
    </div>
    """

    providers_html = f"""
    <div class="section">
      <div class="section-header">Provider Chain</div>
      {_provider_rows(settings)}
    </div>
    """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta http-equiv="refresh" content="{refresh_s}">
  <title>SecondBrain — Governance Dashboard</title>
  <style>{_CSS}</style>
</head>
<body>
<header>
  <span class="logo">SecondBrain</span>
  <span class="pill green">daemon running</span>
  <span class="pill">local-first</span>
  <span class="pill">{_esc(permission_mode)} mode</span>
  <span class="spacer"></span>
  <span class="refresh-note">auto-refresh every {refresh_s}s</span>
</header>
<main>
  {cards_html}
  {events_html}
  {tools_html}
  {providers_html}
</main>
</body>
</html>"""

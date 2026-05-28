"""Live communications adapter for the Outcome Factory — Outlook mail + calendar.

This is a *thin* layer over :mod:`brain.connectors.microsoft365`. All Graph
auth/HTTP/pagination lives in that connector (now extended for app-only
client-credentials + ``/users/{upn}`` targeting). Here we only:

* load the app-only credentials the user stored in ``.env`` (so it also works
  under the launchd daily job, with no Azure CLI session),
* build the connector and map its ``IngestItem``s into the simple dicts the
  outcome miner consumes,
* classify machine traffic (``is_noise``) so the firehose of Airflow/Grafana/cron
  alerts doesn't drown the handful of real human asks.

The live signal is what the stale vault never was: what's hitting your inbox and
calendar *now*.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Senders that are machine traffic, not a person awaiting your reply. Tuned to
# this mailbox's reality: an ops firehose of Airflow/Grafana/cron/QA alerts.
_AUTOMATED_HINTS = (
    "no-reply",
    "noreply",
    "donotreply",
    "do-not-reply",
    "notifications@",
    "notification@",
    "mailer-daemon",
    "newsletter",
    "digest@",
    "updates@",
    "automated",
    "jira@",
    "confluence@",
    "airflow",
    "grafana",
    "cron@",
    "tna-cron",
    "-cron@",
    "alert@",
    "alerts@",
    "-alerts@",
    "monitoring",
    "prometheus",
    "pagerduty",
    "datadog",
    "jenkins",
    "smartadmin",
    "featurestore",
    "off-ramp",
    "sre-reports",
    "_automation",
    "servicesupport",
    "service-support",
    "service.support",
    "reporter@",
    "-report@",
    "report@",
    "target@",
    "-qa@",
    "qa@",
    "postmaster",
    "bounce",
)

# Subject markers of bulk / alert / report blasts (not a personal message).
_BULK_SUBJECT_MARKERS = (
    "[firing",
    "[resolved",
    "[bulk]",
    "[smartadmin]",
    "airflow alert",
    "daily summary",
    "health report",
    "hourly bookings",
    "bookings report",
    "cost report",
    "alert g",
    "- funnel health",
    "what's new in",
    "reference no",
    "ticket no",
    "case id",
    # newsletters / broadcasts / announcements (not a personal ask)
    "announcing",
    "news update",
    "newsletter",
    "the scoop",
    "scoop #",
    "t&a scoop",
    "live webinar",
    "register to get",
    "helpdesk is live",
    "winners |",
    "quarterly update",
)


@dataclass(slots=True)
class CommsCreds:
    client_id: str
    client_secret: str
    tenant: str
    owner: str  # mailbox UPN to read (app-only ⇒ explicit target required)


def load_creds(*, env_path: str | Path = ".env", owner: str | None = None) -> CommsCreds | None:
    """Load M365 app-only creds from ``.env`` (falling back to os.environ).

    Returns None when any required value is missing, so callers degrade to the
    vault/operator signals instead of erroring.
    """
    values: dict[str, str] = {}
    p = Path(env_path)
    if p.exists():
        for ln in p.read_text().splitlines():
            if "=" in ln and not ln.strip().startswith("#"):
                k, v = ln.split("=", 1)
                values[k.strip()] = v.strip()
    get = lambda k: values.get(k) or os.environ.get(k, "")  # noqa: E731
    cid, secret, tenant = (
        get("M365_GRAPH_CLIENT_ID"),
        get("M365_GRAPH_CLIENT_SECRET"),
        get("M365_GRAPH_TENANT"),
    )
    mailbox = owner or get("M365_MAILBOX")
    if not (cid and secret and tenant and mailbox):
        return None
    return CommsCreds(client_id=cid, client_secret=secret, tenant=tenant, owner=mailbox)


def build_connector(creds: CommsCreds):
    """Construct the M365 connector in app-only (client-credentials) mode."""
    from brain.connectors.microsoft365 import Microsoft365Connector

    return Microsoft365Connector(
        auth_provider="client_secret",
        oauth_client_id=creds.client_id,
        client_secret=creds.client_secret,
        oauth_tenant=creds.tenant,
        mailbox=creds.owner,
    )


def _sender_addr(sender: str) -> tuple[str, str]:
    """Split a ``Name <addr>`` sender string into (address, display_name)."""
    s = (sender or "").strip()
    m = re.search(r"<([^>]+)>", s)
    if m:
        addr = m.group(1).strip()
        name = s.split("<", 1)[0].strip().strip('"') or addr
        return addr, name
    return s, s


def _mail_dict(item: Any, owner: str) -> dict[str, Any]:
    md = item.metadata or {}
    addr, name = _sender_addr(str(md.get("sender", "")))
    to = [str(x).lower() for x in (md.get("to_recipients") or [])]
    local = owner.split("@", 1)[0].lower()
    return {
        "subject": (item.title or "(no subject)").strip(),
        "from_addr": addr,
        "from_name": name,
        "received": str(md.get("received_at") or "")[:19],
        "is_read": bool(md.get("is_read", True)),
        "importance": str(md.get("importance") or "normal"),
        "flag_status": str(md.get("flag_status") or ""),
        "body_preview": str(md.get("body_preview") or ""),
        "web_link": str(md.get("web_link") or "") or item.source_url,
        "conversation_id": str(md.get("conversation_id") or ""),
        # Soft signal only — alias mismatch (UPN vs SMTP) makes this unreliable.
        "to_me": any(owner.lower() in t or (local and local in t) for t in to),
    }


def _calendar_dict(item: Any) -> dict[str, Any]:
    md = item.metadata or {}
    return {
        "subject": (item.title or "(no title)").strip(),
        "start": str(md.get("start") or "")[:16],
        "organizer": str(md.get("organizer") or ""),
        "attendees_count": int(md.get("attendee_count") or 0),
        "is_online": bool(md.get("is_online_meeting")),
    }


def is_automated(from_addr: str) -> bool:
    a = (from_addr or "").lower()
    return any(h in a for h in _AUTOMATED_HINTS)


def is_noise(mail: dict[str, Any]) -> bool:
    """True for machine traffic: automated sender OR bulk/alert subject blast."""
    if is_automated(mail.get("from_addr", "")):
        return True
    s = (mail.get("subject") or "").lower()
    return any(marker in s for marker in _BULK_SUBJECT_MARKERS)


def fetch_thread(
    creds: CommsCreds, conversation_id: str, *, limit: int = 15
) -> list[dict[str, Any]]:
    """Return the full thread for *conversation_id*, oldest first.

    Each message dict includes the plain-text body — used by the curator to
    draft a reply grounded in what was actually said.
    """
    conn = build_connector(creds)
    out: list[dict[str, Any]] = []
    for item in conn.messages_by_conversation(conversation_id, limit=limit):
        md = item.metadata or {}
        addr, name = _sender_addr(str(md.get("sender", "")))
        out.append(
            {
                "subject": (item.title or "(no subject)").strip(),
                "from_addr": addr,
                "from_name": name,
                "received": str(md.get("received_at") or "")[:19],
                "body": (md.get("body_text") or md.get("body_preview") or "").strip(),
                "is_read": bool(md.get("is_read", True)),
                "web_link": str(md.get("web_link") or "") or item.source_url,
            }
        )
    # Graph rejected server-side sort with the conversationId filter; sort here.
    out.sort(key=lambda m: m.get("received") or "")
    return out


def gather(creds: CommsCreds, *, days: int = 7, days_ahead: int = 2) -> dict[str, Any]:
    """Fetch the live comms snapshot via the connector. Raises on auth/API failure.

    Mail is fetched newest-first then trimmed to the ``days`` window (the
    connector returns most-recent N, not a date range).
    """
    conn = build_connector(creds)
    since = datetime.now(timezone.utc) - timedelta(days=max(1, days))
    mail: list[dict[str, Any]] = []
    # Skip full message bodies — bodyPreview is enough for triage and keeps the
    # response under the HTTP size cap.
    for item in conn.mail_items(limit=80, max_pages=2, include_body=False):
        d = _mail_dict(item, creds.owner)
        recv = _parse_dt(d["received"])
        if recv is not None and recv < since:
            continue
        mail.append(d)
    calendar = [
        _calendar_dict(item)
        for item in conn.calendar_items(days_back=0, days_ahead=days_ahead, limit=30)
    ]
    return {"owner": creds.owner, "mail": mail, "calendar": calendar}


def _parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt

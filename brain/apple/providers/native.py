"""Native local macOS provider using osascript/JXA for Mail and Calendar."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from brain.apple.models import (
    HealthIssue,
    LocalAttendee,
    LocalCalendarEvent,
    LocalMailbox,
    LocalMailMessage,
    LocalPerson,
    LocalReminder,
    ProviderHealth,
)
from brain.apple.providers.base import AppleDataProvider, ApplePermissionError, AppleProviderError

ScriptRunner = Callable[[str], dict[str, Any]]


def _run_jxa_with_timeout(script: str, *, timeout: int) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise AppleProviderError("osascript execution timed out") from exc
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        lowered = stderr.lower()
        if "not authorized" in lowered or "automation" in lowered or "permission" in lowered:
            raise ApplePermissionError(stderr or "macOS automation permission denied")
        raise AppleProviderError(stderr or "osascript execution failed")
    stdout = (proc.stdout or "").strip()
    if not stdout:
        return {}
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise AppleProviderError(f"Native Apple provider returned invalid JSON: {exc}") from exc
    return data if isinstance(data, dict) else {"value": data}


def _run_jxa(script: str) -> dict[str, Any]:
    return _run_jxa_with_timeout(script, timeout=10)


class NativeAppleDataProvider(AppleDataProvider):
    provider_name = "native"

    def __init__(
        self,
        *,
        preferred_mail_accounts: list[str] | None = None,
        preferred_calendar_names: list[str] | None = None,
        body_preview_limit: int = 280,
        script_timeout_s: int = 10,
        runner: ScriptRunner | None = None,
    ) -> None:
        self.preferred_mail_accounts = tuple(
            item for item in (preferred_mail_accounts or []) if item
        )
        self.preferred_calendar_names = tuple(
            item for item in (preferred_calendar_names or []) if item
        )
        self.body_preview_limit = max(80, int(body_preview_limit))
        self.script_timeout_s = max(1, int(script_timeout_s))
        if runner is not None:
            self._runner = runner
        else:
            self._runner = lambda script: _run_jxa_with_timeout(
                script, timeout=self.script_timeout_s
            )

    def health(self) -> ProviderHealth:
        is_macos = platform.system() == "Darwin"
        mail_app_found = any(path.exists() for path in _mail_app_candidates())
        calendar_app_found = any(path.exists() for path in _calendar_app_candidates())
        reminders_app_found = any(path.exists() for path in _reminders_app_candidates())
        osascript_available = shutil.which("osascript") is not None

        issues: list[HealthIssue] = []
        if not is_macos:
            issues.append(
                HealthIssue(
                    code="not_macos",
                    severity="error",
                    message="Native Apple provider requires macOS.",
                    remediation="Run this feature on a Mac or switch to a local Apple MCP backend.",
                )
            )
        if not osascript_available:
            issues.append(
                HealthIssue(
                    code="osascript_missing",
                    severity="error",
                    message="osascript is not available.",
                    remediation="Use macOS with AppleScript support enabled.",
                )
            )
        if not mail_app_found:
            issues.append(
                HealthIssue(
                    code="mail_app_missing",
                    severity="error",
                    message="Apple Mail.app was not found.",
                    remediation="Install or restore Apple Mail and enable the Exchange account in Internet Accounts.",  # noqa: E501
                )
            )
        if not calendar_app_found:
            issues.append(
                HealthIssue(
                    code="calendar_app_missing",
                    severity="error",
                    message="Apple Calendar.app was not found.",
                    remediation="Install or restore Apple Calendar and enable the Exchange account in Internet Accounts.",  # noqa: E501
                )
            )

        payload: dict[str, Any] = {}
        automation_available = False
        mail_accounts_found = 0
        calendar_count = 0
        exchange_like_accounts = 0
        mail_index_ready: bool | None = None
        if is_macos and osascript_available and mail_app_found and calendar_app_found:
            try:
                payload = self._runner(_health_script())
                automation_available = True
                mail_accounts = payload.get("mailAccounts", [])
                calendars = payload.get("calendars", [])
                mail_accounts_found = len(mail_accounts) if isinstance(mail_accounts, list) else 0
                calendar_count = len(calendars) if isinstance(calendars, list) else 0
                exchange_like_accounts = len(
                    [
                        item
                        for item in (mail_accounts if isinstance(mail_accounts, list) else [])
                        if "exchange" in str(item.get("name", "")).lower()
                        or "office" in str(item.get("name", "")).lower()
                        or "microsoft" in str(item.get("name", "")).lower()
                    ]
                )
                indexed_count = payload.get("mailSampleCount")
                if isinstance(indexed_count, int):
                    mail_index_ready = indexed_count > 0 or mail_accounts_found == 0
                if mail_accounts_found == 0:
                    issues.append(
                        HealthIssue(
                            code="mail_accounts_missing",
                            severity="error",
                            message="No accounts were found in Apple Mail.",
                            remediation="Enable Microsoft Exchange under System Settings -> Internet Accounts and turn Mail on.",  # noqa: E501
                        )
                    )
                if calendar_count == 0:
                    issues.append(
                        HealthIssue(
                            code="calendar_missing",
                            severity="warning",
                            message="No calendars were found in Apple Calendar.",
                            remediation="Enable Calendar for the synced Exchange account and let Calendar finish syncing.",  # noqa: E501
                        )
                    )
                if mail_index_ready is False:
                    issues.append(
                        HealthIssue(
                            code="mail_not_indexed",
                            severity="warning",
                            message="Apple Mail appears present but has little or no locally indexed content yet.",  # noqa: E501
                            remediation="Open Apple Mail and allow the account to finish downloading/indexing.",  # noqa: E501
                        )
                    )
            except ApplePermissionError as exc:
                issues.append(
                    HealthIssue(
                        code="automation_permission_denied",
                        severity="error",
                        message=str(exc),
                        remediation="Grant Automation permission for Terminal/iTerm/Codex to control Mail and Calendar in System Settings -> Privacy & Security -> Automation.",  # noqa: E501
                    )
                )
            except AppleProviderError as exc:
                issues.append(
                    HealthIssue(
                        code="native_probe_failed",
                        severity="warning",
                        message=str(exc),
                        remediation="Open Mail and Calendar once, then retry the health check.",
                    )
                )

        state = "ok"
        if any(issue.severity == "error" for issue in issues):
            state = "unavailable"
        elif issues:
            state = "degraded"
        return ProviderHealth(
            provider="native",
            selected=False,
            state=state,
            is_macos=is_macos,
            mail_app_found=mail_app_found,
            calendar_app_found=calendar_app_found,
            reminders_app_found=reminders_app_found,
            automation_available=automation_available,
            mail_accounts_found=mail_accounts_found,
            calendar_count=calendar_count,
            exchange_like_accounts_found=exchange_like_accounts,
            mail_index_ready=mail_index_ready,
            issues=issues,
            metadata={
                "preferred_mail_accounts": ",".join(self.preferred_mail_accounts),
                "preferred_calendar_names": ",".join(self.preferred_calendar_names),
                "osascript_available": osascript_available,
            },
        )

    def list_mailboxes(self, *, account: str | None = None) -> list[LocalMailbox]:
        payload = self._runner(
            _list_mailboxes_script(account=account, preferred_accounts=self.preferred_mail_accounts)
        )
        return [
            LocalMailbox(
                mailbox_id=str(item.get("mailboxId") or item.get("id") or ""),
                account_id=str(item.get("accountId") or "") or None,
                account_name=str(item.get("accountName") or "") or None,
                name=str(item.get("name") or ""),
                full_name=str(item.get("fullName") or "") or None,
                unread_count=_int_or_none(item.get("unreadCount")),
                message_count=_int_or_none(item.get("messageCount")),
            )
            for item in payload.get("mailboxes", [])
            if isinstance(item, dict)
        ]

    def search_mail(
        self,
        query: str,
        *,
        account: str | None = None,
        mailbox: str | None = None,
        unread_only: bool | None = None,
        flagged_only: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 20,
    ) -> list[LocalMailMessage]:
        # Mail search is significantly slower than other JXA calls because
        # Mail.app must iterate messages.  Use a dedicated higher timeout
        # (3× the general script timeout, minimum 25 s) to avoid spurious
        # timeouts on large mailboxes.
        mail_timeout = max(25, self.script_timeout_s * 3)

        def mail_runner(script: str) -> dict[str, Any]:
            return _run_jxa_with_timeout(script, timeout=mail_timeout)

        payload = mail_runner(
            _search_mail_script(
                query=query,
                account=account,
                mailbox=mailbox,
                unread_only=unread_only,
                flagged_only=flagged_only,
                sender=sender,
                subject=subject,
                date_from=date_from,
                date_to=date_to,
                limit=limit,
                preferred_accounts=self.preferred_mail_accounts,
                body_preview_limit=self.body_preview_limit,
            )
        )
        return [
            _mail_message_from_payload(item)
            for item in payload.get("messages", [])
            if isinstance(item, dict)
        ]

    def get_message(self, identifier: str) -> LocalMailMessage | None:
        payload = self._runner(
            _get_message_script(identifier=identifier, body_preview_limit=self.body_preview_limit)
        )
        message = payload.get("message")
        if not isinstance(message, dict):
            return None
        return _mail_message_from_payload(message)

    def list_upcoming_events(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        calendar_names: list[str] | None = None,
        limit: int = 20,
    ) -> list[LocalCalendarEvent]:
        cal_names = calendar_names or list(self.preferred_calendar_names)
        payload = _run_eventkit_bridge(
            "list_events",
            (start or datetime.now(UTC)).isoformat(),
            (end or (datetime.now(UTC) + timedelta(days=14))).isoformat(),
            ",".join(cal_names) if cal_names else "",
            str(limit),
        )
        return [
            _calendar_event_from_payload(item)
            for item in payload.get("events", [])
            if isinstance(item, dict)
        ]

    def get_next_meeting(self, *, now: datetime | None = None) -> LocalCalendarEvent | None:
        events = self.list_upcoming_events(
            start=now or datetime.now(UTC),
            end=(now or datetime.now(UTC)) + timedelta(days=7),
            calendar_names=list(self.preferred_calendar_names),
            limit=1,
        )
        return events[0] if events else None

    def get_event(self, identifier: str) -> LocalCalendarEvent | None:
        payload = _run_eventkit_bridge("get_event", identifier)
        event = payload.get("event")
        if not isinstance(event, dict):
            return None
        return _calendar_event_from_payload(event)

    def get_event_attendees(self, identifier: str) -> list[str]:
        payload = _run_eventkit_bridge("get_event_attendees", identifier)
        attendees = payload.get("attendees", [])
        if isinstance(attendees, list):
            return [
                str(item.get("email") if isinstance(item, dict) else item)
                for item in attendees
                if item
            ]
        return []

    def list_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        include_completed: bool = False,
        due_before: datetime | None = None,
        limit: int = 20,
    ) -> list[LocalReminder]:
        payload = _run_eventkit_bridge(
            "list_reminders",
            ",".join(list_names or []),
            "true" if include_completed else "false",
            due_before.isoformat() if due_before else "",
            str(limit),
        )
        return [
            _reminder_from_payload(item)
            for item in payload.get("reminders", [])
            if isinstance(item, dict)
        ]

    def get_reminder(self, identifier: str) -> LocalReminder | None:
        payload = _run_eventkit_bridge("get_reminder", identifier)
        reminder = payload.get("reminder")
        if not isinstance(reminder, dict):
            return None
        return _reminder_from_payload(reminder)


def _mail_app_candidates() -> tuple[Path, ...]:
    return (
        Path("/System/Applications/Mail.app"),
        Path("/Applications/Mail.app"),
    )


_EVENTKIT_BRIDGE = Path(__file__).resolve().parent.parent / "eventkit_bridge.swift"


def _run_eventkit_bridge(*args: str) -> dict[str, Any]:
    """Run the Swift EventKit bridge and return parsed JSON."""
    cmd = ["swift", str(_EVENTKIT_BRIDGE), *args]
    module_cache_dir = Path(tempfile.gettempdir()) / "secondbrain-swift-module-cache"
    module_cache_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("CLANG_MODULE_CACHE_PATH", str(module_cache_dir))
    env.setdefault("SWIFT_MODULECACHE_PATH", str(module_cache_dir))
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise AppleProviderError("EventKit bridge timed out")
    stdout = (proc.stdout or "").strip()
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        if stdout:
            try:
                data = json.loads(stdout)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict) and data.get("error"):
                raise AppleProviderError(f"EventKit bridge: {data['error']}")
        raise AppleProviderError(
            f"EventKit bridge failed: {stderr or f'exit code {proc.returncode}'}"
        )
    if not stdout:
        return {}
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise AppleProviderError(f"EventKit bridge returned invalid JSON: {exc}")
    if isinstance(data, dict) and "error" in data:
        raise AppleProviderError(f"EventKit bridge: {data['error']}")
    return data if isinstance(data, dict) else {"value": data}


def _calendar_app_candidates() -> tuple[Path, ...]:
    return (
        Path("/System/Applications/Calendar.app"),
        Path("/Applications/Calendar.app"),
    )


def _reminders_app_candidates() -> tuple[Path, ...]:
    return (
        Path("/System/Applications/Reminders.app"),
        Path("/Applications/Reminders.app"),
    )


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def _iso_or_null(value: datetime | None) -> str:
    if value is None:
        return "null"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return _quoted(value.astimezone(UTC).isoformat())


def _health_script() -> str:
    return """
function safeId(obj) {
  try { return obj.id(); } catch(e) { return null; }
}
function run() {
  var Mail = Application("Mail");
  var Calendar = Application("Calendar");
  var accounts = [];
  try {
    accounts = Mail.accounts().map(function(account) {
      return {name: account.name(), id: safeId(account) || account.name()};
    });
  } catch (e) {}
  var calendars = [];
  try {
    calendars = Calendar.calendars().map(function(calendar) {
      return {name: calendar.name(), id: safeId(calendar) || calendar.name()};
    });
  } catch (e) {}
  var sampleCount = 0;
  try {
    var inboxes = Mail.inbox().mailboxes();
    if (inboxes.length > 0) {
      sampleCount = inboxes[0].messages().length;
    }
  } catch (e) {}
  return JSON.stringify({
    mailAccounts: accounts,
    calendars: calendars,
    mailSampleCount: sampleCount
  });
}
"""


def _list_mailboxes_script(*, account: str | None, preferred_accounts: tuple[str, ...]) -> str:
    account_literal = _quoted(account) if account else "null"
    preferred_literal = json.dumps(list(preferred_accounts), ensure_ascii=True)
    return f"""
function safeId(obj) {{
  try {{ return obj.id(); }} catch(e) {{ return null; }}
}}
function ensureArray(value) {{
  if (!value) return [];
  return Array.isArray(value) ? value : [];
}}
function run() {{
  var Mail = Application("Mail");
  var preferred = {preferred_literal};
  var targetAccount = {account_literal};
  var accounts = ensureArray(Mail.accounts());
  var rows = [];
  accounts.forEach(function(accountObj) {{
    var accountName = accountObj.name();
    if (targetAccount && accountName !== targetAccount) return;
    if (!targetAccount && preferred.length > 0 && preferred.indexOf(accountName) === -1) return;
    var accountId = safeId(accountObj) || accountName;
    ensureArray(accountObj.mailboxes()).forEach(function(box) {{
      var boxName = box.name();
      rows.push({{
        mailboxId: safeId(box) || accountName + "/" + boxName,
        accountId: accountId,
        accountName: accountName,
        name: boxName,
        fullName: accountName + "/" + boxName
      }});
    }});
  }});
  if (!targetAccount && rows.length === 0) {{
    accounts.forEach(function(accountObj) {{
      var accountName = accountObj.name();
      var accountId = safeId(accountObj) || accountName;
      ensureArray(accountObj.mailboxes()).forEach(function(box) {{
        var boxName = box.name();
        rows.push({{
          mailboxId: safeId(box) || accountName + "/" + boxName,
          accountId: accountId,
          accountName: accountName,
          name: boxName,
          fullName: accountName + "/" + boxName
        }});
      }});
    }});
  }}
  return JSON.stringify({{mailboxes: rows}});
}}
"""


def _search_mail_script(
    *,
    query: str,
    account: str | None,
    mailbox: str | None,
    unread_only: bool | None,
    flagged_only: bool | None,
    sender: str | None,
    subject: str | None,
    date_from: datetime | None,
    date_to: datetime | None,
    limit: int,
    preferred_accounts: tuple[str, ...],
    body_preview_limit: int,
) -> str:
    query_literal = _quoted((query or "").lower())
    account_literal = _quoted(account) if account else "null"
    mailbox_literal = _quoted(mailbox) if mailbox else "null"
    sender_literal = _quoted((sender or "").lower())
    subject_literal = _quoted((subject or "").lower())
    unread_literal = "null" if unread_only is None else ("true" if unread_only else "false")
    flagged_literal = "null" if flagged_only is None else ("true" if flagged_only else "false")
    from_literal = _iso_or_null(date_from)
    to_literal = _iso_or_null(date_to)
    preferred_literal = json.dumps(list(preferred_accounts), ensure_ascii=True)
    return f"""
function lower(value) {{
  return String(value || "").toLowerCase();
}}
function contains(haystack, needle) {{
  return !needle || lower(haystack).indexOf(needle) !== -1;
}}
function ensureArray(value) {{
  if (!value) return [];
  return Array.isArray(value) ? value : [];
}}
function coerceDate(value) {{
  try {{
    return value ? new Date(value) : null;
  }} catch (e) {{
    return null;
  }}
}}
function run() {{
  var Mail = Application("Mail");
  var query = {query_literal};
  var targetAccount = {account_literal};
  var targetMailbox = {mailbox_literal};
  var senderNeedle = {sender_literal};
  var subjectNeedle = {subject_literal};
  var unreadOnly = {unread_literal};
  var flaggedOnly = {flagged_literal};
  var fromDate = coerceDate({from_literal});
  var toDate = coerceDate({to_literal});
  var preferred = {preferred_literal};
  var rows = [];
  var accounts = ensureArray(Mail.accounts());
  accounts.forEach(function(accountObj) {{
    var accountName = accountObj.name();
    if (targetAccount && accountName !== targetAccount) return;
    if (!targetAccount && preferred.length > 0 && preferred.indexOf(accountName) === -1) return;
    ensureArray(accountObj.mailboxes()).forEach(function(box) {{
      if (targetMailbox && box.name() !== targetMailbox) return;
      var messages = [];
      try {{
        messages = ensureArray(box.messages());
      }} catch (e) {{
        messages = [];
      }}
      for (var i = 0; i < messages.length; i++) {{
        var msg = messages[i];
        var received = null;
        try {{
          received = new Date(msg.dateReceived());
        }} catch (e) {{}}
        if (fromDate && received && received < fromDate) continue;
        if (toDate && received && received > toDate) continue;
        var preview = "";
        try {{
          preview = String(msg.content() || "").slice(0, {body_preview_limit});
        }} catch (e) {{}}
        var sender = "";
        try {{
          sender = msg.sender();
        }} catch (e) {{}}
        var subject = "";
        try {{
          subject = msg.subject();
        }} catch (e) {{}}
        var unread = false;
        try {{
          unread = !msg.readStatus();
        }} catch (e) {{}}
        var flagged = false;
        try {{
          flagged = !!msg.flaggedStatus();
        }} catch (e) {{}}
        if (unreadOnly !== null && unreadOnly !== unread) continue;
        if (flaggedOnly !== null && flaggedOnly !== flagged) continue;
        if (!contains(sender, senderNeedle)) continue;
        if (!contains(subject, subjectNeedle)) continue;
        var combined = lower(subject + " " + sender + " " + preview);
        if (query && combined.indexOf(query) === -1) continue;
        var msgId = "";
        try {{ msgId = String(msg.id()); }} catch(e) {{ msgId = accountName + "/" + box.name() + "/" + i; }}
        rows.push({{
          messageId: msgId,
          stableRef: accountName + "/" + box.name() + "/" + msgId,
          accountName: accountName,
          mailbox: box.name(),
          subject: subject,
          senderEmail: sender,
          senderName: sender,
          receivedAt: received ? received.toISOString() : null,
          unread: unread,
          flagged: flagged,
          bodyPreview: preview
        }});
        if (rows.length >= {int(limit)}) {{
          return JSON.stringify({{messages: rows}});
        }}
      }}
    }});
  }});
  return JSON.stringify({{messages: rows}});
}}
"""  # noqa: E501


def _get_message_script(*, identifier: str, body_preview_limit: int) -> str:
    ident_literal = _quoted(identifier)
    return f"""
function ensureArray(value) {{
  if (!value) return [];
  return Array.isArray(value) ? value : [];
}}
function run() {{
  var Mail = Application("Mail");
  var ident = {ident_literal};
  var accounts = ensureArray(Mail.accounts());
  for (var a = 0; a < accounts.length; a++) {{
    var accountObj = accounts[a];
    var mailboxes = ensureArray(accountObj.mailboxes());
    for (var b = 0; b < mailboxes.length; b++) {{
      var box = mailboxes[b];
      var messages = [];
      try {{
        messages = ensureArray(box.messages());
      }} catch (e) {{
        messages = [];
      }}
      for (var i = 0; i < messages.length; i++) {{
        var msg = messages[i];
        var msgId = "";
        try {{ msgId = String(msg.id()); }} catch(e) {{ msgId = accountObj.name() + "/" + box.name() + "/" + i; }}
        var stable = accountObj.name() + "/" + box.name() + "/" + msgId;
        if (ident !== msgId && ident !== stable) continue;
        var content = "";
        try {{
          content = String(msg.content() || "");
        }} catch (e) {{}}
        var received = null;
        try {{
          received = new Date(msg.dateReceived());
        }} catch (e) {{}}
        return JSON.stringify({{
          message: {{
            messageId: msgId,
            stableRef: stable,
            accountName: accountObj.name(),
            mailbox: box.name(),
            subject: String(msg.subject() || ""),
            senderEmail: String(msg.sender() || ""),
            senderName: String(msg.sender() || ""),
            receivedAt: received ? received.toISOString() : null,
            unread: !msg.readStatus(),
            flagged: !!msg.flaggedStatus(),
            bodyPreview: content.slice(0, {body_preview_limit}),
            bodyText: content
          }}
        }});
      }}
    }}
  }}
  return JSON.stringify({{message: null}});
}}
"""  # noqa: E501


def _list_events_script(
    *,
    start: datetime | None,
    end: datetime | None,
    calendar_names: list[str],
    limit: int,
) -> str:
    start_iso = _iso_or_null(start or datetime.now(UTC))
    end_iso = _iso_or_null(end or (datetime.now(UTC) + timedelta(days=14)))
    calendars_literal = json.dumps(calendar_names, ensure_ascii=True)
    return f"""
function run() {{
  var Calendar = Application("Calendar");
  var calFilter = {calendars_literal};
  var startAt = new Date({start_iso});
  var endAt = new Date({end_iso});
  var maxResults = {int(limit)};
  var rows = [];
  var allCalendars = [];
  try {{ allCalendars = Calendar.calendars(); }} catch(e) {{ return JSON.stringify({{events: []}}); }}
  for (var c = 0; c < allCalendars.length; c++) {{
    var calendarObj = allCalendars[c];
    var calName = calendarObj.name();
    if (calFilter.length > 0 && calFilter.indexOf(calName) === -1) continue;
    var calId = "";
    try {{ calId = String(calendarObj.id()); }} catch(e) {{ calId = calName; }}
    var events = [];
    try {{ events = calendarObj.events(); }} catch(e) {{ continue; }}
    for (var i = 0; i < events.length; i++) {{
      var ev = events[i];
      var sd = null;
      try {{ sd = new Date(ev.startDate()); }} catch(e) {{ continue; }}
      if (sd < startAt) continue;
      if (sd > endAt) continue;
      var evId = "";
      try {{ evId = String(ev.id()); }} catch(e) {{ evId = calName + "/" + i; }}
      var ed = null;
      try {{ ed = ev.endDate(); if (ed) ed = new Date(ed); }} catch(e) {{}}
      rows.push({{
        eventId: evId,
        stableRef: calName + "/" + evId,
        calendarId: calId,
        calendarName: calName,
        title: String(ev.summary() || ""),
        startAt: sd.toISOString(),
        endAt: ed ? ed.toISOString() : null,
        location: String(ev.location() || ""),
        notes: String(ev.description() || ""),
        attendees: []
      }});
    }}
  }}
  rows.sort(function(a, b) {{ return String(a.startAt).localeCompare(String(b.startAt)); }});
  return JSON.stringify({{events: rows.slice(0, maxResults)}});
}}
"""  # noqa: E501


def _get_event_script(*, identifier: str) -> str:
    ident_literal = _quoted(identifier)
    return f"""
function attendeePayload(attendees) {{
  return attendees.map(function(item) {{
    return {{
      email: String(item.email() || ""),
      displayName: String(item.displayName() || item.email() || ""),
      status: String(item.participationStatus() || ""),
      organizer: false
    }};
  }});
}}
function run() {{
  var Calendar = Application("Calendar");
  var ident = {ident_literal};
  var calendars = Calendar.calendars();
  for (var c = 0; c < calendars.length; c++) {{
    var calendarObj = calendars[c];
    var events = [];
    try {{
      events = calendarObj.events();
    }} catch (e) {{
      events = [];
    }}
    for (var i = 0; i < events.length; i++) {{
      var ev = events[i];
      var eventId = "";
      try {{ eventId = String(ev.id()); }} catch(e) {{ eventId = calendarObj.name() + "/" + i; }}
      var stable = calendarObj.name() + "/" + eventId;
      if (ident !== eventId && ident !== stable) continue;
      var attendees = [];
      try {{
        attendees = attendeePayload(ev.attendees());
      }} catch (e) {{}}
      var calId = "";
      try {{ calId = String(calendarObj.id()); }} catch(e) {{ calId = calendarObj.name(); }}
      return JSON.stringify({{
        event: {{
          eventId: eventId,
          stableRef: stable,
          calendarId: calId,
          calendarName: calendarObj.name(),
          title: String(ev.summary() || ""),
          startAt: new Date(ev.startDate()).toISOString(),
          endAt: ev.endDate() ? new Date(ev.endDate()).toISOString() : null,
          location: String(ev.location() || ""),
          notes: String(ev.description() || ""),
          attendees: attendees
        }}
      }});
    }}
  }}
  return JSON.stringify({{event: null}});
}}
"""


def _list_reminders_script(
    *,
    list_names: list[str],
    include_completed: bool,
    due_before: datetime | None,
    limit: int,
) -> str:
    list_literal = json.dumps(list_names, ensure_ascii=True)
    completed_literal = "true" if include_completed else "false"
    due_literal = _iso_or_null(due_before)
    return f"""
function ensureArray(value) {{
  if (!value) return [];
  return Array.isArray(value) ? value : [];
}}
function run() {{
  var Reminders = Application("Reminders");
  var listFilter = {list_literal};
  var includeCompleted = {completed_literal};
  var dueBefore = {due_literal};
  var rows = [];
  var lists = [];
  try {{ lists = ensureArray(Reminders.lists()); }} catch (e) {{ return JSON.stringify({{reminders: []}}); }}
  for (var i = 0; i < lists.length; i++) {{
    var listObj = lists[i];
    var listName = String(listObj.name() || "");
    if (listFilter.length > 0 && listFilter.indexOf(listName) === -1) continue;
    var reminders = [];
    try {{ reminders = ensureArray(listObj.reminders()); }} catch (e) {{ reminders = []; }}
    for (var r = 0; r < reminders.length; r++) {{
      var item = reminders[r];
      var completed = false;
      try {{ completed = !!item.completed(); }} catch (e) {{}}
      if (!includeCompleted && completed) continue;
      var dueDate = null;
      try {{
        var maybeDue = item.dueDate();
        if (maybeDue) dueDate = new Date(maybeDue);
      }} catch (e) {{}}
      if (dueBefore && dueDate && dueDate > new Date(dueBefore)) continue;
      var completedDate = null;
      try {{
        var maybeCompleted = item.completionDate();
        if (maybeCompleted) completedDate = new Date(maybeCompleted);
      }} catch (e) {{}}
      var reminderId = "";
      try {{ reminderId = String(item.id()); }} catch(e) {{ reminderId = listName + "/" + r; }}
      rows.push({{
        reminderId: reminderId,
        stableRef: listName + "/" + reminderId,
        listName: listName,
        title: String(item.name() || ""),
        notes: String(item.body() || ""),
        dueAt: dueDate ? dueDate.toISOString() : null,
        completed: completed,
        completedAt: completedDate ? completedDate.toISOString() : null
      }});
      if (rows.length >= {int(limit)}) {{
        return JSON.stringify({{reminders: rows}});
      }}
    }}
  }}
  return JSON.stringify({{reminders: rows}});
}}
"""  # noqa: E501


def _get_reminder_script(*, identifier: str) -> str:
    ident_literal = _quoted(identifier)
    return f"""
function ensureArray(value) {{
  if (!value) return [];
  return Array.isArray(value) ? value : [];
}}
function run() {{
  var Reminders = Application("Reminders");
  var ident = {ident_literal};
  var lists = ensureArray(Reminders.lists());
  for (var i = 0; i < lists.length; i++) {{
    var listObj = lists[i];
    var listName = String(listObj.name() || "");
    var reminders = [];
    try {{ reminders = ensureArray(listObj.reminders()); }} catch (e) {{ reminders = []; }}
    for (var r = 0; r < reminders.length; r++) {{
      var item = reminders[r];
      var reminderId = "";
      try {{ reminderId = String(item.id()); }} catch(e) {{ reminderId = listName + "/" + r; }}
      var stable = listName + "/" + reminderId;
      if (ident !== reminderId && ident !== stable) continue;
      var dueDate = null;
      try {{
        var maybeDue = item.dueDate();
        if (maybeDue) dueDate = new Date(maybeDue);
      }} catch (e) {{}}
      var completedDate = null;
      try {{
        var maybeCompleted = item.completionDate();
        if (maybeCompleted) completedDate = new Date(maybeCompleted);
      }} catch (e) {{}}
      return JSON.stringify({{
        reminder: {{
          reminderId: reminderId,
          stableRef: stable,
          listName: listName,
          title: String(item.name() || ""),
          notes: String(item.body() || ""),
          dueAt: dueDate ? dueDate.toISOString() : null,
          completed: !!item.completed(),
          completedAt: completedDate ? completedDate.toISOString() : null
        }}
      }});
    }}
  }}
  return JSON.stringify({{reminder: null}});
}}
"""


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mail_message_from_payload(payload: dict[str, Any]) -> LocalMailMessage:
    sender_email = str(payload.get("senderEmail") or payload.get("sender") or "").strip()
    sender_name = str(payload.get("senderName") or sender_email).strip()
    return LocalMailMessage(
        message_id=str(
            payload.get("messageId") or payload.get("message_id") or payload.get("id") or ""
        ),
        stable_ref=str(
            payload.get("stableRef") or payload.get("stable_ref") or payload.get("id") or ""
        ),
        account_name=str(payload.get("accountName") or "") or None,
        mailbox=str(payload.get("mailbox") or "") or None,
        subject=str(payload.get("subject") or ""),
        sender=LocalPerson(display_name=sender_name or None, email=sender_email or None),
        received_at=_parse_dt(payload.get("receivedAt") or payload.get("received_at")),
        sent_at=_parse_dt(payload.get("sentAt") or payload.get("sent_at")),
        unread=bool(payload.get("unread", False)),
        flagged=bool(payload.get("flagged", False)),
        body_preview=str(payload.get("bodyPreview") or payload.get("body_preview") or ""),
        body_text=str(payload.get("bodyText") or payload.get("body_text") or "") or None,
        source_mode="native",
    )


def _calendar_event_from_payload(payload: dict[str, Any]) -> LocalCalendarEvent:
    attendees = []
    for raw in payload.get("attendees", []):
        if not isinstance(raw, dict):
            continue
        attendees.append(
            LocalAttendee(
                person=LocalPerson(
                    display_name=str(raw.get("displayName") or raw.get("name") or "") or None,
                    email=str(raw.get("email") or "") or None,
                ),
                status=str(raw.get("status") or "") or None,
                organizer=bool(raw.get("organizer", False)),
                optional=bool(raw.get("optional", False)),
            )
        )
    return LocalCalendarEvent(
        event_id=str(payload.get("eventId") or payload.get("event_id") or payload.get("id") or ""),
        stable_ref=str(
            payload.get("stableRef") or payload.get("stable_ref") or payload.get("id") or ""
        ),
        calendar_id=str(payload.get("calendarId") or payload.get("calendar_id") or "") or None,
        calendar_name=str(payload.get("calendarName") or payload.get("calendar_name") or "")
        or None,
        title=str(payload.get("title") or payload.get("summary") or ""),
        start_at=_parse_dt(payload.get("startAt") or payload.get("start_at")) or datetime.now(UTC),
        end_at=_parse_dt(payload.get("endAt") or payload.get("end_at")),
        location=str(payload.get("location") or "") or None,
        notes=str(payload.get("notes") or payload.get("description") or "") or None,
        attendees=attendees,
        source_mode="native",
    )


def _reminder_from_payload(payload: dict[str, Any]) -> LocalReminder:
    return LocalReminder(
        reminder_id=str(
            payload.get("reminderId") or payload.get("reminder_id") or payload.get("id") or ""
        ),
        stable_ref=str(
            payload.get("stableRef") or payload.get("stable_ref") or payload.get("id") or ""
        ),
        list_name=str(payload.get("listName") or payload.get("list_name") or "") or None,
        title=str(payload.get("title") or payload.get("name") or ""),
        notes=str(payload.get("notes") or payload.get("body") or "") or None,
        due_at=_parse_dt(payload.get("dueAt") or payload.get("due_at")),
        completed=bool(payload.get("completed", False)),
        completed_at=_parse_dt(payload.get("completedAt") or payload.get("completed_at")),
        source_mode="native",
    )

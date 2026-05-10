# Apple Integration

`brain.apple` is the local Apple data plane for SecondBrain.

It provides a stable internal interface for reading Apple Mail and Apple Calendar
data that has already been synced to macOS, including Exchange / Microsoft 365
accounts configured through:

- System Settings -> Internet Accounts -> Microsoft Exchange
- Mail enabled
- Calendar enabled

This package is intentionally local-first. It exists so agents and workflows can
use locally synced mail and calendar data without depending on:

- Microsoft Graph
- Entra app registration
- OAuth device flow
- Exchange Online REST APIs
- remote MCP/SSE relays
- cloud mailbox exports

The human can continue using Outlook as the primary UI. `brain.apple` uses
Apple Mail and Apple Calendar as the local data plane for agent access.

## Scope

This package currently supports:

- mail search and message lookup
- mailbox listing
- upcoming calendar event listing
- next-meeting lookup
- attendee extraction
- cross-workflow helpers that correlate meetings and unread attendee mail
- optional local mail indexing
- Apple-backed ingestion into the Input OS capture pipeline

Non-goals for this package:

- sending email
- editing calendar events
- admin or tenant management
- Microsoft cloud API integration
- non-macOS support

## Package layout

- [`models.py`](models.py)
  Normalized Pydantic models for mail, calendar, attendees, health, and helper
  results.

- [`service.py`](service.py)
  High-level orchestration layer. Selects a provider, exposes the stable API,
  logs observable operations, and optionally uses the local mail index.

- [`index_store.py`](index_store.py)
  Optional local SQLite/FTS5 cache for Apple Mail search acceleration. This is a
  local-only performance layer, not the source of truth.

- [`providers/base.py`](providers/base.py)
  Provider abstraction that isolates data fetching, normalization, and health
  reporting.

- [`providers/native.py`](providers/native.py)
  Native macOS provider that talks to Mail and Calendar through local scriptable
  surfaces.

- [`providers/mcp.py`](providers/mcp.py)
  Optional local MCP-backed provider when a suitable Apple MCP server is
  configured.

- [`providers/fallback.py`](providers/fallback.py)
  Structured fallback provider that returns diagnostics instead of crashing when
  the environment is not ready.

- [`mcp_server.py`](mcp_server.py)
  Local MCP server support for exposing Apple capabilities through the broader
  tool stack.

- [`eventkit_bridge.swift`](eventkit_bridge.swift)
  Native bridge work for Apple platform access where a Swift boundary is more
  appropriate than shell scripting.

## Provider strategy

The package is deliberately provider-based rather than hardwired to one
implementation.

Execution modes:

1. `native`
   Preferred when local Mail/Calendar access works directly on macOS.

2. `mcp`
   Used when a local Apple MCP server is configured and preferred.

3. `fallback`
   Returns structured health and remediation details when permissions, apps, or
   sync state are missing.

Provider selection is orchestrated in
[`service.py`](service.py) and controlled through
the `apple` config block in [`brain/config.py`](../config.py).

Operational guidance:

- use `native` or `auto` for direct CLI and agent queries
- use `mcp` only when you explicitly want a local Apple MCP backend
- the current local `apple_local` MCP server wraps the same native provider, so
  it is not the faster path for mail search

## Stable API surface

The service layer exposes a boring, typed interface intended for CLI commands,
tools, and automation code.

Mail:

- `list_mailboxes()`
- `search_mail()`
- `find_flagged_mail()`
- `get_message()`
- `find_unread_from_attendees()`

Calendar:

- `list_upcoming_events()`
- `get_next_meeting()`
- `get_event()`
- `get_event_attendees()`

Cross-workflow helpers:

- `get_next_meeting_and_related_unread_emails()`
- `summarize_upcoming_day_with_actionable_mail()`
- `find_recent_mail_from_calendar_attendees()`

Index support:

- `index_status()`
- `rebuild_index()`

These APIs return normalized Pydantic models from
[`models.py`](models.py), not provider-specific
dicts.

## Normalized models

The main internal entities are:

- `LocalMailAccount`
- `LocalMailbox`
- `LocalMailMessage`
- `LocalCalendar`
- `LocalCalendarEvent`
- `LocalPerson`
- `LocalAttendee`
- `LocalAttachmentRef`
- `ProviderHealth`
- `LocalSyncStatus`
- `MeetingMailBundle`
- `DayMailSummary`

These models are designed to be stable for internal tools, CLI JSON output, and
future extensions such as Contacts or Reminders.

`DayMailSummary` now carries both raw `events` and a filtered
`actionable_events` / `low_salience_events` split so planning surfaces can
de-prioritize all-day birthdays, anniversaries, and holidays unless the user
explicitly asks about them.

## Health and diagnostics

`ProviderHealth` is the main diagnostic contract. The Apple health path is
designed to fail explicitly and helpfully.

Health checks cover:

- whether the host is macOS
- whether Mail.app is present
- whether Calendar.app is present
- whether automation access appears available
- whether mail accounts are present
- whether calendars are present
- whether Exchange-like accounts appear available
- whether the local mail index is ready

Expected failure modes are reported as structured issues with remediation, for
example:

- no Exchange account found in Apple Mail
- Mail not fully synced or indexed yet
- automation access denied for Mail
- calendar access unavailable

## CLI integration

The package is surfaced through [`brain/cli/apple_cmd.py`](../cli/apple_cmd.py).

Current command groups include:

- `sb apple health`
- `sb apple mail ...`
- `sb apple calendar ...`
- `sb apple workflow ...`
- `sb apple index ...`

Representative examples:

```bash
sb apple health
sb apple mail search "review prep" --unread-only --limit 10
sb apple mail ingest "Work Exchange/Inbox/12345" --project secondbrain
sb apple mail ingest-flagged --days 7 --project secondbrain
sb apple calendar next
sb apple calendar ingest-next --project secondbrain
sb apple workflow next-meeting-unread-mail
sb apple workflow ingest-next-meeting-context --project secondbrain --defer
sb apple index status
```

The Apple commands are read/search oriented first, with explicit capture paths
for moving selected Apple data into the Input OS.

For mail search performance:

- the local index is optional, not required for correctness
- repeated free-text search is the main case where indexing helps materially
- broad live search through `mcp` can time out because it still scans the same
  Apple Mail data through an extra subprocess boundary

## Picking account and mailbox names

Mail filters use the local Apple Mail names exactly as Mail exposes them on the
Mac.

To discover valid values, run:

```bash
sb apple mail mailboxes --json
```

Use these fields:

- `account_name`
- `name`
- `full_name`

Then search with explicit scope:

```bash
sb apple mail search "review prep" \
  --account "Work Exchange" \
  --mailbox Inbox \
  --unread-only \
  --limit 10
```

For calendar scoping, inspect:

```bash
sb apple calendar upcoming --limit 20 --json
```

and use the returned `calendar_name` values in config or future filters.

## Agent/tool integration

Apple capabilities are also registered as narrow local platform tools under the
tool catalog. These tools are typed and observable, for example:

- `apple_health`
- `apple_mailboxes`
- `apple_mail_get`
- `apple_mail_search`
- `apple_calendar_events`
- `apple_calendar_get`
- `apple_calendar_next`
- `apple_event_attendees`
- `apple_day_summary`
- `apple_next_meeting_unread_mail`
- `apple_recent_attendee_mail`

`apple_day_summary` returns the full raw event list plus filtered actionable vs
low-salience day signals for cleaner "what should I do today?" planning.

The goal is to support focused agent actions such as:

1. check the next meeting
2. extract attendees
3. find unread recent mail from those attendees
4. return a concise structured result

## Input OS integration

`brain.apple` is the local read/search plane. The Input OS is the durable
capture/normalization plane. Apple data is connected to the Input OS through
[`brain/ingest/adapters/apple_data.py`](../ingest/adapters/apple_data.py).

That adapter layer converts:

- `LocalMailMessage`
- `LocalCalendarEvent`
- `MeetingMailBundle`

into `RawCapture` objects with Apple-specific source types:

- `apple_mail`
- `apple_calendar_event`
- `apple_meeting_context`

Those captures then flow through the same pipeline used by:

- `sb note`
- `sb meet`
- `sb ingest --normalize`
- `sb watch`

This preserves:

- source trace via Apple stable references
- dedupe and capture status
- retry and deferred processing
- normalized vault note generation
- local indexing and embeddings

The Apple-to-Input-OS ingest commands currently live in
[`brain/cli/apple_cmd.py`](../cli/apple_cmd.py).

## Scheduled Apple-backed integrations

Apple data can also feed scheduled integrations through
[`brain/integrations/service.py`](../integrations/service.py).

Current integration types:

- `apple_flagged_mail`
- `apple_next_meeting_context`

These are useful for:

- explicitly pulling flagged Apple Mail into the Input OS
- creating pre-meeting context captures on a schedule

`apple_flagged_mail` supports incremental behavior through stored cursor state,
so scheduled runs can ingest only new flagged messages by default.

## Local mail index

When `apple.local_index_enabled` is enabled in config, the package maintains an
optional local mail cache backed by SQLite + FTS5.

Design intent:

- local only
- incremental
- rebuildable
- performance-oriented
- not required for correctness

The cache can accelerate repeated search and message lookups, but the source of
truth remains the Apple provider.

Practical recommendation:

- no index: acceptable for exact lookups and small mailboxes
- local index enabled: preferred for repeated free-text queries and larger
  mailboxes
- build a bounded recent index first, rather than trying to scan everything

## Observability and privacy

Apple operations are logged through existing SecondBrain event/logging patterns
from the service layer.

Observed fields include:

- selected provider
- operation name
- latency
- query type
- result counts
- cache hit status
- permission or environment failures

By design, raw message bodies are not logged by default. Logging should remain
metadata-first and privacy-preserving.

## Configuration

Apple settings live in the repo config model and are exposed through the `apple`
block in the user config file.

Key settings include:

- `enabled`
- `preferred_provider`
- `preferred_mail_account_names`
- `preferred_calendar_names`
- `mcp_server_name`
- `local_index_enabled`
- `body_preview_limit`
- `unread_lookback_days`
- `default_limit`

## Tests

Coverage for this package and its integration points is primarily in:

- [`tests/apple/test_apple_models.py`](../../tests/apple/test_apple_models.py)
- [`tests/apple/test_apple_service.py`](../../tests/apple/test_apple_service.py)
- [`tests/apple/test_apple_index_store.py`](../../tests/apple/test_apple_index_store.py)
- [`tests/apple/test_apple_cli.py`](../../tests/apple/test_apple_cli.py)
- [`tests/apple/test_apple_tools.py`](../../tests/apple/test_apple_tools.py)
- [`tests/apple/test_apple_ingest_adapters.py`](../../tests/apple/test_apple_ingest_adapters.py)
- [`tests/infra/test_integrations_cli.py`](../../tests/infra/test_integrations_cli.py)

Tests are mock/fake based around AppleScript/JXA and provider boundaries. They
should not require a real mailbox or calendar in CI.

## Limitations

Current known limits:

- macOS only
- native provider is correctness-first, not yet optimized for very large mail
  stores
- local index is optional and still intentionally conservative
- read/search and capture workflows are supported; send/edit workflows are not
- quality still depends on local Mail/Calendar sync being healthy

## Operator setup guide

This README explains the package architecture.

For machine setup, end-user usage, permissions, and troubleshooting, use the
operator-facing guide:

- [`docs/integrations/apple-local-m365.md`](../../docs/integrations/apple-local-m365.md)

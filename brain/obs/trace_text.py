"""Shared text constants for trace CLI/chat surfaces."""

TRACE_ROOT_SUBCOMMANDS = (
    "list|show|replay|institutional-summary|run-graph|challenges|memory-proposals|"
    "policy-decisions|approvals|gate|events|tool-calls|correlation|ids|coverage"
)

TRACE_USAGE_ROOT = f"[red]Usage:[/red] /traces <{TRACE_ROOT_SUBCOMMANDS}> ..."

TRACE_USAGE_LIST = (
    "[red]Usage:[/red] /traces list [--limit <n>] [--task-graph-id <id>] "
    "[--session-id <id>] [--status <value>] [--governed] [--institutional-mode <mode>]"
)

TRACE_USAGE_IDS = (
    "[red]Usage:[/red] /traces ids [--limit <n>] [--session-id <id>] "
    "[--decision-status <status>] [--governed] [--institutional-mode <mode>] "
    "[--event-type <type>] [--tool-name <name>]"
)

TRACE_USAGE_SHOW = (
    "[red]Usage:[/red] /traces show [<trace_id>] [--session-id <id>] "
    "[--governed] [--institutional-mode <mode>] [--institutional-summary]"
)

TRACE_USAGE_INSTITUTIONAL_SUMMARY = (
    "[red]Usage:[/red] /traces institutional-summary [<trace_id>] "
    "[--session-id <id>] [--governed] [--institutional-mode <mode>]"
)

TRACE_USAGE_CORRELATION = (
    "[red]Usage:[/red] /traces correlation [<trace_id>] [--session-id <id>] "
    "[--governed] [--institutional-mode <mode>] [--limit-events <n>] "
    "[--limit-tool-calls <n>] [--institutional-summary] [--include-payloads]"
)

TRACE_USAGE_RUN_GRAPH = (
    "[red]Usage:[/red] /traces run-graph [<trace_id>] [--session-id <id>] "
    "[--governed] [--institutional-mode <mode>]"
)

TRACE_USAGE_CHALLENGES = (
    "[red]Usage:[/red] /traces challenges [<trace_id>] [--session-id <id>] "
    "[--governed] [--institutional-mode <mode>]"
)

TRACE_USAGE_MEMORY_PROPOSALS = (
    "[red]Usage:[/red] /traces memory-proposals [<trace_id>] [--session-id <id>] "
    "[--governed] [--institutional-mode <mode>] [--status <status>] [--limit <n>]"
)

TRACE_USAGE_POLICY_DECISIONS = (
    "[red]Usage:[/red] /traces policy-decisions [<trace_id>] [--session-id <id>] "
    "[--governed] [--institutional-mode <mode>] [--status <status>]"
)

TRACE_USAGE_APPROVALS = (
    "[red]Usage:[/red] /traces approvals [<trace_id>] [--session-id <id>] "
    "[--governed] [--institutional-mode <mode>] [--decision <decision>]"
)

TRACE_DESC_INSTITUTIONAL_SUMMARY = "Show one consolidated institutional audit envelope for a trace."
TRACE_DESC_RUN_GRAPH = "Show the persisted institutional run graph for a trace."
TRACE_DESC_CHALLENGES = "Show the persisted institutional challenge report for a trace."
TRACE_DESC_MEMORY_PROPOSALS = "Show persisted governed memory-review proposals linked to a trace."
TRACE_DESC_POLICY_DECISIONS = "Show persisted institutional policy decisions for a trace."
TRACE_DESC_APPROVALS = "Show approval records attached to a trace and its linked governed writes."

TRACE_MEMORY_PROPOSALS_STATUS_HELP = "Filter by review status."
TRACE_POLICY_DECISIONS_STATUS_HELP = (
    "Filter by institutional decision status: allow, deny, require_approval."
)
TRACE_APPROVALS_DECISION_HELP = "Filter approval outcome: approved, denied, requested."

TRACE_DISCOVERY_SESSION_HELP = "Filter by session id"
TRACE_DISCOVERY_GOVERNED_HELP = "Only include traces with institutional governance artifacts."
TRACE_DISCOVERY_MODE_HELP = "Filter governed traces by institutional mode."

TRACE_LOOKUP_TRACE_ID_HELP = "Trace id. Omit with --session-id to inspect the latest session trace."
TRACE_CORRELATION_TRACE_ID_HELP = "Trace id to correlate across stores"
TRACE_LOOKUP_SESSION_HELP = "Resolve the latest trace for this session when trace_id is omitted."
TRACE_LOOKUP_GOVERNED_HELP = (
    "When resolving by session, only consider traces with institutional governance artifacts."
)
TRACE_LOOKUP_MODE_HELP = (
    "When resolving by session, only consider traces in this institutional mode."
)
TRACE_INSTITUTIONAL_SUMMARY_OPTION_HELP = "Inline the consolidated institutional audit envelope."

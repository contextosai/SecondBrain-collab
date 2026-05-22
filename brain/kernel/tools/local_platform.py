"""Shared local-first platform tools used by kernel and agent runtimes."""

from __future__ import annotations

import hashlib
import json
import mailbox
import re
import shlex
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any, Literal

import yaml
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from brain.config import Settings
from brain.context_packs.service import ContextPackService
from brain.decisions import RuntimeDecisionRecord, RuntimeDecisionStore
from brain.evals.runner import EvalHarnessRunner
from brain.graph import PeopleGraphService
from brain.memory import MemoryRetriever, MemoryStore
from brain.mutation_checkpoints import create_mutation_checkpoint
from brain.query_runtime import execute_duckdb_query
from brain.sandbox.models import SandboxResult
from brain.sandbox.policy import shell_exec_policy_from_settings
from brain.sandbox.router import SandboxUnavailableError, get_sandbox
from brain.tasks import AgentTask, AgentTaskStore, TaskUpdate

ConflictMode = Literal["fail", "append", "overwrite", "merge_simple"]
VaultWriteOperation = Literal[
    "create_markdown",
    "append_markdown",
    "replace_section",
    "write_markdown",
]
TaskStatus = Literal["open", "in_progress", "blocked", "done", "cancelled"]

_SHELL_META_CHARS = ("|", "&&", "||", ";", ">", "<", "$(", "`")
_RRULE_KV_RE = re.compile(r"(?P<key>[A-Z]+)=(?P<value>[^;]+)")
_SECTION_RE = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<title>.+?)\s*$", re.MULTILINE)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _ensure_within_root(candidate: Path, root: Path) -> Path:
    resolved = candidate.expanduser().resolve()
    root_resolved = root.expanduser().resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ValueError(f"Path escapes allowed root: {candidate}")
    return resolved


def _truncate_text(value: str, limit: int) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    return value[:limit], True


def _parse_optional_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _docker_network_mode(network_mode: str) -> str:
    if network_mode == "on":
        return "bridge"
    return "none"


def _slugify_heading(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return cleaned or "section"


def _match_heading(candidate: str, target: str) -> bool:
    return _slugify_heading(candidate) == _slugify_heading(target)


def _render_frontmatter(frontmatter_data: dict[str, Any] | None) -> str:
    if not frontmatter_data:
        return ""
    dumped = yaml.safe_dump(frontmatter_data, sort_keys=False, allow_unicode=False).strip()
    return f"---\n{dumped}\n---\n\n"


def _merge_markdown(existing: str, body: str) -> str:
    if existing.rstrip().endswith(body.strip()):
        return existing
    existing_clean = existing.rstrip()
    body_clean = body.strip()
    if not existing_clean:
        return f"{body_clean}\n"
    return f"{existing_clean}\n\n{body_clean}\n"


def _replace_section_text(content: str, heading: str, body: str) -> tuple[str, bool]:
    matches = list(_SECTION_RE.finditer(content))
    for index, match in enumerate(matches):
        current_title = match.group("title").strip()
        if not _match_heading(current_title, heading):
            continue
        current_level = len(match.group("hashes"))
        start = match.start()
        end = len(content)
        for next_match in matches[index + 1 :]:
            if len(next_match.group("hashes")) <= current_level:
                end = next_match.start()
                break
        new_section = f"{match.group('hashes')} {current_title}\n\n{body.strip()}\n"
        remainder = content[end:].lstrip("\n")
        return f"{content[:start]}{new_section}{remainder}", True
    return content, False


def _append_section_text(content: str, heading: str | None, body: str) -> str:
    body_clean = body.strip()
    if not content.strip():
        if heading:
            return f"## {heading.strip()}\n\n{body_clean}\n"
        return f"{body_clean}\n"
    if heading:
        base = content.rstrip()
        return f"{base}\n\n## {heading.strip()}\n\n{body_clean}\n"
    return f"{content.rstrip()}\n\n{body_clean}\n"


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    snapshot: dict[str, tuple[int, int]] = {}
    if not root.exists():
        return snapshot
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            continue
        snapshot[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return snapshot


class VaultWriteRequest(BaseModel):
    operation: VaultWriteOperation
    path: str
    body: str = ""
    title: str | None = None
    frontmatter: dict[str, Any] | None = None
    section_heading: str | None = None
    overwrite: bool = False
    dry_run: bool = False
    conflict_mode: ConflictMode = "fail"
    allow_outside_vault: bool = False


class VaultWriteResult(BaseModel):
    path: str
    action: str
    bytes_written: int = 0
    created: bool = False
    updated: bool = False
    dry_run: bool = False
    content_preview: str | None = None
    checkpoint_id: str | None = None


class CalendarQueryRequest(BaseModel):
    start_at: str | None = None
    end_at: str | None = None
    keyword: str | None = None
    participant: str | None = None
    location: str | None = None
    paths: list[str] | None = None
    limit: int = Field(default=20, ge=1, le=200)
    next_event_briefing: bool = False


class CalendarEvent(BaseModel):
    title: str
    start_at: str
    end_at: str | None = None
    timezone: str | None = None
    attendees: list[str] = Field(default_factory=list)
    location: str | None = None
    description: str | None = None
    source: str


class CalendarReadResult(BaseModel):
    events: list[CalendarEvent] = Field(default_factory=list)
    briefing: str | None = None
    recurrence_limited: bool = False


class AppleMailSearchRequest(BaseModel):
    query: str
    account: str | None = None
    mailbox: str | None = None
    unread_only: bool | None = None
    flagged_only: bool | None = None
    sender: str | None = None
    subject: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    limit: int = Field(default=20, ge=1, le=200)


class AppleMailboxListRequest(BaseModel):
    account: str | None = None


class AppleMessageGetRequest(BaseModel):
    identifier: str


class AppleEventListRequest(BaseModel):
    start: str | None = None
    end: str | None = None
    calendar_names: list[str] | None = None
    limit: int = Field(default=20, ge=1, le=200)


class AppleEventGetRequest(BaseModel):
    identifier: str


class AppleReminderListRequest(BaseModel):
    list_names: list[str] | None = None
    include_completed: bool = False
    due_before: str | None = None
    limit: int = Field(default=20, ge=1, le=200)


class AppleReminderGetRequest(BaseModel):
    identifier: str


class AppleWorkflowRequest(BaseModel):
    lookback_days: int | None = Field(default=None, ge=1, le=365)


class GitQueryRequest(BaseModel):
    path: str
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    limit: int = Field(default=10, ge=1, le=50)


class ShellExecRequest(BaseModel):
    argv: list[str] | None = None
    command: str | None = None
    cwd: str | None = None
    timeout_s: int | None = Field(default=None, ge=1, le=600)
    dry_run: bool = False
    no_network: bool = False
    max_file_writes: int | None = Field(default=None, ge=0, le=5000)


class ShellExecResult(BaseModel):
    command: list[str]
    cwd: str
    sandbox_backend: str = "local"
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    duration_ms: int = 0
    dry_run: bool = False
    blocked: bool = False
    file_writes: int | None = None


class WebFetchRequest(BaseModel):
    url: str
    timeout_s: int | None = Field(default=None, ge=1, le=120)
    as_markdown: bool = False
    max_chars: int | None = Field(default=None, ge=200, le=500000)


class WebFetchResult(BaseModel):
    url: str
    canonical_url: str
    title: str = ""
    fetched_at: str
    content_type: str = ""
    text: str = ""
    chunks: list[str] = Field(default_factory=list)
    cache_hit: bool = False


class TaskCreateRequest(BaseModel):
    title: str
    description: str = ""
    status: TaskStatus = "open"
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    labels: list[str] = Field(default_factory=list)
    due_at: str | None = None
    parent_id: str | None = None
    blockers: list[str] = Field(default_factory=list)
    source: str = "agent"
    owner: str = ""
    owner_person_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TaskUpdateRequest(BaseModel):
    task_id: str
    title: str | None = None
    description: str | None = None
    status: TaskStatus | None = None
    priority: Literal["low", "medium", "high", "critical"] | None = None
    labels: list[str] | None = None
    due_at: str | None = None
    parent_id: str | None = None
    blockers: list[str] | None = None
    source: str | None = None
    owner: str | None = None
    owner_person_id: str | None = None
    metadata: dict[str, Any] | None = None


class MemorySearchRequest(BaseModel):
    query: str
    top_k: int = Field(default=8, ge=1, le=50)
    category: str | None = None
    status: str | None = None


class DecisionEmitRequest(BaseModel):
    title: str
    summary: str
    rationale: str = ""
    alternatives_considered: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    evidence_refs: list[str] = Field(default_factory=list)
    owner: str | None = None
    tags: list[str] = Field(default_factory=list)
    related_tasks: list[str] = Field(default_factory=list)
    outcome_status: Literal["DECIDED", "DEFERRED", "REJECTED", "ESCALATED"] = "DECIDED"
    decision_key: str = "agent.generated.decision"
    mirror_to_vault: bool = False
    vault_path: str | None = None
    run_id: str | None = None


class ContextPackBuildRequest(BaseModel):
    subject: str
    sources: list[str] = Field(default_factory=list)
    time_window_days: int | None = Field(default=None, ge=1, le=3650)
    budget_tokens: int = Field(default=800, ge=100, le=10000)
    pack_type: str = "general"
    top_k: int = Field(default=8, ge=1, le=50)


class EvalRunRequest(BaseModel):
    suite: str = "goldens"


class RunQueryRequest(BaseModel):
    sql: str
    sources: dict[str, str] = Field(default_factory=dict)
    row_limit: int = Field(default=100, ge=1, le=1000)
    preview: bool = False


class GitHubPRReviewRequest(BaseModel):
    repo_path: str = "."
    base_ref: str = "HEAD~1"
    head_ref: str = "HEAD"
    path: str | None = None
    limit: int = Field(default=50, ge=1, le=200)


class SlackMessageSearchRequest(BaseModel):
    query: str
    paths: list[str] | None = None
    channel: str | None = None
    sender: str | None = None
    limit: int = Field(default=20, ge=1, le=200)


class EmailDigestRequest(BaseModel):
    paths: list[str] | None = None
    query: str | None = None
    sender: str | None = None
    limit: int = Field(default=20, ge=1, le=200)


class ObsidianCanvasReadRequest(BaseModel):
    paths: list[str] | None = None
    limit: int = Field(default=10, ge=1, le=100)


class NotionSyncRequest(BaseModel):
    paths: list[str]
    profile: str = "notion"
    target_parent_id: str | None = None
    dry_run: bool = False
    limit: int = Field(default=20, ge=1, le=100)


@dataclass
class _ParsedCalendarEvent:
    title: str
    start_at: datetime
    end_at: datetime | None
    timezone: str | None
    attendees: list[str]
    location: str | None
    description: str | None
    source: str


class LocalPlatformToolService:
    """Shared implementation for local platform tools."""

    def __init__(
        self,
        *,
        settings: Settings,
        event_log: Any | None = None,
        task_store: AgentTaskStore | None = None,
        runtime_decision_store: RuntimeDecisionStore | None = None,
        memory_store: MemoryStore | None = None,
        memory_retriever: MemoryRetriever | None = None,
        context_pack_service: ContextPackService | None = None,
    ) -> None:
        self.settings = settings
        self.event_log = event_log
        self.task_store = task_store or AgentTaskStore(settings.paths.db_path)
        self.runtime_decision_store = runtime_decision_store or RuntimeDecisionStore(
            settings.paths.db_path
        )
        self.memory_store = memory_store
        self.memory_retriever = memory_retriever
        self.context_pack_service = context_pack_service
        self._apple_service = None

    def create_markdown(self, request: VaultWriteRequest) -> VaultWriteResult:
        return self.vault_write(request.model_copy(update={"operation": "create_markdown"}))

    def append_markdown(self, request: VaultWriteRequest) -> VaultWriteResult:
        return self.vault_write(request.model_copy(update={"operation": "append_markdown"}))

    def replace_section(self, request: VaultWriteRequest) -> VaultWriteResult:
        return self.vault_write(request.model_copy(update={"operation": "replace_section"}))

    def write_markdown(self, request: VaultWriteRequest) -> VaultWriteResult:
        return self.vault_write(request.model_copy(update={"operation": "write_markdown"}))

    def vault_write(self, request: VaultWriteRequest) -> VaultWriteResult:
        target_path = self._resolve_vault_path(
            request.path,
            allow_outside_vault=request.allow_outside_vault,
        )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        existed = target_path.exists()
        existing_text = target_path.read_text(encoding="utf-8", errors="replace") if existed else ""
        action = request.operation

        if request.operation == "create_markdown":
            if existed and request.conflict_mode == "fail":
                raise ValueError(f"File already exists: {target_path}")
            body = request.body.strip()
            if request.title and not body.startswith("# "):
                body = (
                    f"# {request.title.strip()}\n\n{body}"
                    if body
                    else f"# {request.title.strip()}\n"
                )
            rendered = f"{_render_frontmatter(request.frontmatter)}{body.strip()}\n"
            if existed:
                if request.conflict_mode == "append":
                    rendered = _merge_markdown(existing_text, rendered)
                    action = "append_markdown"
                elif request.conflict_mode == "merge_simple":
                    rendered = _merge_markdown(existing_text, request.body)
                    action = "merge_simple"
                elif request.conflict_mode == "overwrite":
                    action = "overwrite_markdown"
            created = not existed
        elif request.operation == "append_markdown":
            rendered = _append_section_text(existing_text, request.section_heading, request.body)
            created = not existed
        elif request.operation == "replace_section":
            if not request.section_heading:
                raise ValueError("section_heading is required for replace_section")
            rendered, replaced = _replace_section_text(
                existing_text, request.section_heading, request.body
            )
            if not replaced:
                if request.conflict_mode == "append":
                    rendered = _append_section_text(
                        existing_text, request.section_heading, request.body
                    )
                    action = "append_markdown"
                else:
                    raise ValueError(f"Section not found: {request.section_heading}")
            created = not existed
        else:
            if existed and not request.overwrite and request.conflict_mode == "fail":
                raise ValueError(f"File exists and overwrite is disabled: {target_path}")
            rendered = f"{request.body.rstrip()}\n"
            if request.frontmatter:
                rendered = f"{_render_frontmatter(request.frontmatter)}{rendered}"
            if existed and request.conflict_mode == "merge_simple":
                rendered = _merge_markdown(existing_text, request.body)
                action = "merge_simple"
            created = not existed

        preview = rendered[:240]
        bytes_written = len(rendered.encode("utf-8"))
        result = VaultWriteResult(
            path=str(target_path),
            action=action,
            bytes_written=bytes_written,
            created=created,
            updated=True,
            dry_run=request.dry_run,
            content_preview=preview,
        )
        if request.dry_run:
            return result

        try:
            checkpoint = create_mutation_checkpoint(
                [target_path],
                state_dir=self.settings.paths.state_dir,
                label=f"vault_write:{action}",
                metadata={
                    "tool_name": "vault_write",
                    "operation": request.operation,
                    "action": action,
                    "source": "LocalPlatformToolService.vault_write",
                },
                default_root=target_path.parent,
            )
            result.checkpoint_id = getattr(checkpoint, "checkpoint_id", None)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Pre-mutation checkpoint failed: {exc}") from exc

        target_path.write_text(rendered, encoding="utf-8")
        self._log_mutation(
            event_type="tools.vault_write",
            target=str(target_path),
            inputs=request.model_dump(mode="json"),
            outputs=result.model_dump(mode="json"),
        )
        return result

    def calendar_read(self, request: CalendarQueryRequest) -> CalendarReadResult:
        events, recurrence_limited = self._load_calendar_events(request.paths)
        start_at = (
            datetime.fromisoformat(request.start_at.replace("Z", "+00:00"))
            if request.start_at
            else _utc_now() - timedelta(days=1)
        )
        end_at = (
            datetime.fromisoformat(request.end_at.replace("Z", "+00:00"))
            if request.end_at
            else _utc_now() + timedelta(days=14)
        )
        keyword = (request.keyword or "").strip().lower()
        participant = (request.participant or "").strip().lower()
        location = (request.location or "").strip().lower()

        filtered: list[CalendarEvent] = []
        for event in sorted(events, key=lambda item: item.start_at):
            if event.start_at < start_at or event.start_at > end_at:
                continue
            haystack = " ".join(
                [
                    event.title.lower(),
                    (event.description or "").lower(),
                    (event.location or "").lower(),
                    " ".join(attendee.lower() for attendee in event.attendees),
                ]
            )
            if keyword and keyword not in haystack:
                continue
            if participant and participant not in " ".join(
                attendee.lower() for attendee in event.attendees
            ):
                continue
            if location and location not in (event.location or "").lower():
                continue
            filtered.append(
                CalendarEvent(
                    title=event.title,
                    start_at=event.start_at.isoformat(),
                    end_at=event.end_at.isoformat() if event.end_at else None,
                    timezone=event.timezone,
                    attendees=event.attendees,
                    location=event.location,
                    description=event.description,
                    source=event.source,
                )
            )
            if len(filtered) >= request.limit:
                break

        briefing = None
        if request.next_event_briefing and filtered:
            next_event = filtered[0]
            attendees = ", ".join(next_event.attendees[:4]) or "no attendees listed"
            briefing = (
                f"Next event: {next_event.title} at {next_event.start_at}"
                f" in {next_event.location or 'no location'} with {attendees}."
            )
        return CalendarReadResult(
            events=filtered,
            briefing=briefing,
            recurrence_limited=recurrence_limited,
        )

    def apple_health(self) -> dict[str, Any]:
        return self._get_apple_service().health().model_dump(mode="json")

    def apple_mail_search(self, request: AppleMailSearchRequest) -> dict[str, Any]:
        result = self._get_apple_service().search_mail(
            request.query,
            account=request.account,
            mailbox=request.mailbox,
            unread_only=request.unread_only,
            flagged_only=request.flagged_only,
            sender=request.sender,
            subject=request.subject,
            date_from=_parse_optional_iso(request.date_from),
            date_to=_parse_optional_iso(request.date_to),
            limit=request.limit,
        )
        return result.model_dump(mode="json")

    def apple_mailboxes(self, request: AppleMailboxListRequest) -> dict[str, Any]:
        mailboxes = self._get_apple_service().list_mailboxes(account=request.account)
        return {"mailboxes": [item.model_dump(mode="json") for item in mailboxes]}

    def apple_mail_get(self, request: AppleMessageGetRequest) -> dict[str, Any]:
        message = self._get_apple_service().get_message(request.identifier)
        return message.model_dump(mode="json") if message is not None else {}

    def apple_calendar_next(self) -> dict[str, Any]:
        event = self._get_apple_service().get_next_meeting()
        return event.model_dump(mode="json") if event is not None else {}

    def apple_calendar_events(self, request: AppleEventListRequest) -> dict[str, Any]:
        result = self._get_apple_service().list_upcoming_events(
            start=_parse_optional_iso(request.start),
            end=_parse_optional_iso(request.end),
            calendar_names=request.calendar_names,
            limit=request.limit,
        )
        return result.model_dump(mode="json")

    def apple_calendar_get(self, request: AppleEventGetRequest) -> dict[str, Any]:
        event = self._get_apple_service().get_event(request.identifier)
        return event.model_dump(mode="json") if event is not None else {}

    def apple_event_attendees(self, request: AppleEventGetRequest) -> dict[str, Any]:
        attendees = self._get_apple_service().get_event_attendees(request.identifier)
        return {"attendees": attendees}

    def apple_reminders(self, request: AppleReminderListRequest) -> dict[str, Any]:
        service = self._get_apple_service()
        if request.include_completed:
            reminders = service.list_recently_completed_reminders(
                list_names=request.list_names,
                limit=request.limit,
            )
        else:
            reminders = service.list_open_reminders(
                list_names=request.list_names,
                due_before=_parse_optional_iso(request.due_before),
                limit=request.limit,
            )
        return {"reminders": [item.model_dump(mode="json") for item in reminders]}

    def apple_reminder_get(self, request: AppleReminderGetRequest) -> dict[str, Any]:
        reminder = self._get_apple_service().get_reminder(request.identifier)
        return reminder.model_dump(mode="json") if reminder is not None else {}

    def apple_next_meeting_unread_mail(self, request: AppleWorkflowRequest) -> dict[str, Any]:
        service = self._get_apple_service()
        if request.lookback_days is None:
            return service.get_next_meeting_and_related_unread_emails().model_dump(mode="json")
        event = service.get_next_meeting()
        attendee_emails = []
        if event is not None:
            attendee_emails = [
                attendee.person.email for attendee in event.attendees if attendee.person.email
            ]
        unread = service.find_unread_from_attendees(
            attendee_emails=[item for item in attendee_emails if item],
            lookback_days=request.lookback_days,
        )
        summary = (
            f"Next meeting: {event.title}. Found {len(unread)} unread message(s) from attendees."
            if event is not None
            else "No upcoming meeting found."
        )
        return {
            "provider": service.health().provider,
            "event": event.model_dump(mode="json") if event is not None else None,
            "attendee_emails": attendee_emails,
            "unread_messages": [item.model_dump(mode="json") for item in unread],
            "summary": summary,
        }

    def apple_day_summary(self) -> dict[str, Any]:
        return (
            self._get_apple_service()
            .summarize_upcoming_day_with_actionable_mail()
            .model_dump(mode="json")
        )

    def apple_recent_attendee_mail(self, request: AppleWorkflowRequest) -> dict[str, Any]:
        days = request.lookback_days or self.settings.apple.unread_lookback_days
        messages = self._get_apple_service().find_recent_mail_from_calendar_attendees(days=days)
        return {
            "provider": self._get_apple_service().health().provider,
            "days": days,
            "messages": [item.model_dump(mode="json") for item in messages],
        }

    def _get_apple_service(self):
        if self._apple_service is None:
            from brain.apple import AppleIntegrationService

            self._apple_service = AppleIntegrationService(
                settings=self.settings,
                event_log=self.event_log,
            )
        return self._apple_service

    def git_file_history(self, request: GitQueryRequest) -> dict[str, Any]:
        repo_root, rel_path = self._resolve_git_path(request.path)
        cmd = [
            "git",
            "-C",
            str(repo_root),
            "log",
            f"-n{request.limit}",
            "--date=iso",
            "--pretty=format:%H%x1f%an%x1f%ad%x1f%s",
            "--",
            rel_path,
        ]
        completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ValueError(completed.stderr.strip() or "git log failed")
        commits = []
        for line in completed.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split("\x1f")
            if len(parts) != 4:
                continue
            commits.append(
                {
                    "commit": parts[0],
                    "author": parts[1],
                    "timestamp": parts[2],
                    "summary": parts[3],
                }
            )
        return {"path": rel_path, "repo_root": str(repo_root), "commits": commits}

    def git_recent_changes(self, request: GitQueryRequest) -> dict[str, Any]:
        repo_root, rel_path = self._resolve_git_path(request.path)
        cmd = [
            "git",
            "-C",
            str(repo_root),
            "log",
            f"-n{request.limit}",
            "--date=iso",
            "--name-status",
            "--pretty=format:commit:%H%x1f%an%x1f%ad%x1f%s",
            "--",
            rel_path,
        ]
        completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ValueError(completed.stderr.strip() or "git log failed")
        changes: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for line in completed.stdout.splitlines():
            if line.startswith("commit:"):
                if current is not None:
                    changes.append(current)
                _, payload = line.split("commit:", 1)
                parts = payload.split("\x1f")
                current = {
                    "commit": parts[0],
                    "author": parts[1],
                    "timestamp": parts[2],
                    "summary": parts[3],
                    "files": [],
                }
                continue
            if current is None or not line.strip():
                continue
            bits = line.split("\t")
            if len(bits) >= 2:
                current["files"].append({"status": bits[0], "path": bits[1]})
        if current is not None:
            changes.append(current)
        return {"path": rel_path, "repo_root": str(repo_root), "changes": changes}

    def git_line_blame(self, request: GitQueryRequest) -> dict[str, Any]:
        repo_root, rel_path = self._resolve_git_path(request.path)
        start_line = request.start_line or 1
        end_line = request.end_line or start_line
        cmd = [
            "git",
            "-C",
            str(repo_root),
            "blame",
            "--line-porcelain",
            f"-L{start_line},{end_line}",
            "--",
            rel_path,
        ]
        completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ValueError(completed.stderr.strip() or "git blame failed")
        lines: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for raw_line in completed.stdout.splitlines():
            if re.match(r"^[0-9a-f]{7,40}\s", raw_line):
                if current and "code" in current:
                    lines.append(current)
                commit = raw_line.split()[0]
                current = {"commit": commit}
            elif current is None:
                continue
            elif raw_line.startswith("author "):
                current["author"] = raw_line[7:]
            elif raw_line.startswith("author-time "):
                current["timestamp"] = datetime.fromtimestamp(
                    int(raw_line[12:]), tz=UTC
                ).isoformat()
            elif raw_line.startswith("summary "):
                current["summary"] = raw_line[8:]
            elif raw_line.startswith("\t"):
                current["code"] = raw_line[1:]
        if current and "code" in current:
            lines.append(current)
        return {
            "path": rel_path,
            "repo_root": str(repo_root),
            "start_line": start_line,
            "end_line": end_line,
            "lines": lines,
        }

    def shell_exec(self, request: ShellExecRequest) -> ShellExecResult:
        if not self.settings.shell_exec.enabled:
            raise ValueError("shell_exec is disabled by configuration")
        argv = self._resolve_shell_argv(request)
        cwd_root = self.settings.shell_exec.cwd_root
        cwd = (
            _ensure_within_root(Path(request.cwd), cwd_root) if request.cwd else cwd_root.resolve()
        )
        policy = shell_exec_policy_from_settings(
            self.settings.shell_exec,
            no_network=request.no_network,
        )
        preflight = policy.command_preflight(shlex.join(argv), cwd=cwd)
        if not preflight.allowed:
            raise ValueError(preflight.reason)

        timeout_s = request.timeout_s or self.settings.shell_exec.timeout_s
        if request.dry_run:
            return ShellExecResult(
                command=argv,
                cwd=str(cwd),
                sandbox_backend=policy.backend,
                duration_ms=0,
                dry_run=True,
            )

        before = _snapshot_tree(cwd) if request.max_file_writes is not None else {}
        start = time.perf_counter()
        result = self._run_shell_exec_command(
            argv=argv,
            cwd=cwd,
            timeout_s=timeout_s,
            backend=policy.backend,
            network_mode=policy.network_mode,
            start=start,
        )
        if request.max_file_writes is not None:
            after = _snapshot_tree(cwd)
            file_writes = sum(1 for path, state in after.items() if before.get(path) != state)
            if file_writes > request.max_file_writes:
                raise ValueError(
                    f"Command exceeded max_file_writes policy: {file_writes} > {request.max_file_writes}"  # noqa: E501
                )
            result.file_writes = file_writes

        self._log_mutation(
            event_type="tools.shell_exec",
            target=str(cwd),
            inputs=request.model_dump(mode="json"),
            outputs=result.model_dump(mode="json"),
            status="completed" if (result.exit_code or 0) == 0 else "failed",
        )
        return result

    def _run_shell_exec_command(
        self,
        *,
        argv: list[str],
        cwd: Path,
        timeout_s: int,
        backend: str,
        network_mode: str,
        start: float,
    ) -> ShellExecResult:
        if backend == "docker":
            return self._run_shell_exec_docker(
                argv=argv,
                cwd=cwd,
                timeout_s=timeout_s,
                network_mode=network_mode,
                start=start,
            )
        if backend == "e2b":
            raise ValueError(
                "shell_exec e2b isolation is not supported for arbitrary shell commands; "
                "use docker isolation or explicit unsafe local execution"
            )
        return self._run_shell_exec_local(argv=argv, cwd=cwd, timeout_s=timeout_s, start=start)

    def _run_shell_exec_local(
        self,
        *,
        argv: list[str],
        cwd: Path,
        timeout_s: int,
        start: float,
    ) -> ShellExecResult:
        try:
            completed = subprocess.run(
                argv,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
                shell=False,
            )
            stdout, stdout_truncated = _truncate_text(
                completed.stdout, self.settings.shell_exec.stdout_limit_bytes
            )
            stderr, stderr_truncated = _truncate_text(
                completed.stderr, self.settings.shell_exec.stderr_limit_bytes
            )
            return ShellExecResult(
                command=argv,
                cwd=str(cwd),
                sandbox_backend="local",
                exit_code=completed.returncode,
                stdout=stdout,
                stderr=stderr,
                truncated=stdout_truncated or stderr_truncated,
                duration_ms=int((time.perf_counter() - start) * 1000),
            )
        except (
            subprocess.TimeoutExpired
        ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            stdout, stdout_truncated = _truncate_text(
                (exc.stdout or ""), self.settings.shell_exec.stdout_limit_bytes
            )
            stderr, stderr_truncated = _truncate_text(
                (exc.stderr or "Command timed out"), self.settings.shell_exec.stderr_limit_bytes
            )
            return ShellExecResult(
                command=argv,
                cwd=str(cwd),
                sandbox_backend="local",
                exit_code=-1,
                stdout=stdout,
                stderr=stderr,
                truncated=stdout_truncated or stderr_truncated,
                duration_ms=int((time.perf_counter() - start) * 1000),
                blocked=True,
            )

    def _run_shell_exec_docker(
        self,
        *,
        argv: list[str],
        cwd: Path,
        timeout_s: int,
        network_mode: str,
        start: float,
    ) -> ShellExecResult:
        try:
            sandbox = get_sandbox(
                "docker",
                timeout=timeout_s,
                mem_limit=self.settings.sandbox.mem_limit,
                image=self.settings.sandbox.image,
                fail_if_unavailable=True,
            )
        except SandboxUnavailableError as exc:
            raise ValueError(str(exc)) from exc

        run_script = getattr(sandbox, "run_script", None)
        if run_script is None:
            raise ValueError("Docker shell_exec isolation backend is unavailable")

        result: SandboxResult = run_script(
            command=argv,
            working_dir=cwd,
            network_mode=_docker_network_mode(network_mode),
        )
        return self._shell_exec_result_from_sandbox(argv=argv, cwd=cwd, result=result, start=start)

    def _shell_exec_result_from_sandbox(
        self,
        *,
        argv: list[str],
        cwd: Path,
        result: SandboxResult,
        start: float,
    ) -> ShellExecResult:
        stdout, stdout_truncated = _truncate_text(
            result.stdout,
            self.settings.shell_exec.stdout_limit_bytes,
        )
        stderr, stderr_truncated = _truncate_text(
            result.stderr,
            self.settings.shell_exec.stderr_limit_bytes,
        )
        return ShellExecResult(
            command=argv,
            cwd=str(cwd),
            sandbox_backend=result.backend,
            exit_code=result.exit_code,
            stdout=stdout,
            stderr=stderr,
            truncated=stdout_truncated or stderr_truncated,
            duration_ms=int((time.perf_counter() - start) * 1000),
            blocked=result.timed_out,
        )

    def web_fetch(self, request: WebFetchRequest) -> WebFetchResult:
        if not self.settings.web_fetch.enabled:
            raise ValueError("web_fetch is disabled by configuration")
        parsed = urllib.parse.urlparse(request.url)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("Only http/https URLs are supported")
        domain = parsed.netloc.lower()
        if self.settings.web_fetch.allow_domains and domain not in {
            value.lower() for value in self.settings.web_fetch.allow_domains
        }:
            raise ValueError(f"Domain is not allowlisted: {domain}")
        if domain in {value.lower() for value in self.settings.web_fetch.deny_domains}:
            raise ValueError(f"Domain is denylisted: {domain}")

        max_chars = request.max_chars or self.settings.web_fetch.max_content_chars
        cache_dir = self.settings.paths.state_dir / "web_fetch_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.sha1(request.url.encode("utf-8")).hexdigest()
        cache_path = cache_dir / f"{cache_key}.json"
        if self.settings.web_fetch.cache_enabled and cache_path.exists():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                fetched_at = datetime.fromisoformat(cached["fetched_at"].replace("Z", "+00:00"))
                age = (_utc_now() - fetched_at).total_seconds()
                if age <= self.settings.web_fetch.cache_ttl_seconds:
                    return WebFetchResult.model_validate({**cached, "cache_hit": True})
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

        headers = {"User-Agent": "SecondBrain/0.3 (+local-first-web-fetch)"}
        req = urllib.request.Request(request.url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(
                req, timeout=request.timeout_s or self.settings.web_fetch.timeout_s
            ) as response:
                raw = response.read().decode("utf-8", errors="replace")
                final_url = response.geturl()
                content_type = response.headers.get_content_type()
        except urllib.error.HTTPError as exc:
            raise ValueError(f"HTTP error {exc.code} for {request.url}") from exc
        except urllib.error.URLError as exc:
            raise ValueError(f"Failed to fetch {request.url}: {exc.reason}") from exc

        title = ""
        canonical_url = final_url
        text = raw
        if "html" in content_type:
            title, canonical_url, text = self._extract_html_text(raw, base_url=final_url)
        else:
            text = raw
        if request.as_markdown:
            content = f"# {title or final_url}\n\n{text.strip()}\n"
        else:
            content = text.strip()
        content = content[:max_chars]
        chunks = [chunk for chunk in re.split(r"\n{2,}", content) if chunk.strip()]
        result = WebFetchResult(
            url=request.url,
            canonical_url=canonical_url,
            title=title,
            fetched_at=_iso_now(),
            content_type=content_type,
            text=content,
            chunks=chunks[:50],
            cache_hit=False,
        )
        if self.settings.web_fetch.cache_enabled:
            cache_path.write_text(
                result.model_dump_json(indent=2),
                encoding="utf-8",
            )
        return result

    def task_create(self, request: TaskCreateRequest) -> dict[str, Any]:
        owner_person_id = request.owner_person_id
        if request.owner and not owner_person_id:
            resolution = PeopleGraphService(self.settings.paths.db_path).resolve_owner(
                request.owner,
                source_kind="task_create",
                source_ref=request.title,
                create_stub=True,
            )
            owner_person_id = resolution.person_id
        task = self.task_store.create(
            AgentTask(
                title=request.title,
                description=request.description,
                status=request.status,
                priority=request.priority,
                labels=request.labels,
                due_at=request.due_at,
                parent_id=request.parent_id,
                blockers=request.blockers,
                source=request.source,
                owner=request.owner,
                owner_person_id=owner_person_id,
                metadata=request.metadata,
            )
        )
        PeopleGraphService(self.settings.paths.db_path).sync_from_agent_task(task)
        self._log_mutation(
            event_type="tools.task_create",
            target=task.task_id,
            inputs=request.model_dump(mode="json"),
            outputs=task.model_dump(mode="json"),
        )
        return {"task_id": task.task_id, "task": task.model_dump(mode="json")}

    def task_update(self, request: TaskUpdateRequest) -> dict[str, Any]:
        owner_person_id = request.owner_person_id
        if request.owner and not owner_person_id:
            resolution = PeopleGraphService(self.settings.paths.db_path).resolve_owner(
                request.owner,
                source_kind="task_update",
                source_ref=request.task_id,
                create_stub=True,
            )
            owner_person_id = resolution.person_id
        task = self.task_store.update(
            request.task_id,
            TaskUpdate(
                title=request.title,
                description=request.description,
                status=request.status,
                priority=request.priority,
                labels=request.labels,
                due_at=request.due_at,
                parent_id=request.parent_id,
                blockers=request.blockers,
                source=request.source,
                owner=request.owner,
                owner_person_id=owner_person_id,
                metadata=request.metadata,
            ),
        )
        PeopleGraphService(self.settings.paths.db_path).sync_from_agent_task(task)
        self._log_mutation(
            event_type="tools.task_update",
            target=task.task_id,
            inputs=request.model_dump(mode="json"),
            outputs=task.model_dump(mode="json"),
        )
        return {"task_id": task.task_id, "task": task.model_dump(mode="json")}

    def memory_search_semantic(self, request: MemorySearchRequest) -> dict[str, Any]:
        if self.memory_retriever is None:
            raise ValueError("Memory subsystem is disabled")
        rows = self.memory_retriever.search(
            request.query,
            top_k=request.top_k,
            category=request.category,
            status=request.status,
        )
        results = []
        for row in rows:
            timestamp = None
            if self.memory_store is not None:
                stored = self.memory_store.ltm_get(row.memory_id)
                timestamp = stored.updated_at if stored is not None else None
            results.append(
                {
                    "memory_id": row.memory_id,
                    "score": row.score,
                    "source": row.source,
                    "snippet": row.content,
                    "timestamp": timestamp,
                    "memory_type": row.category,
                }
            )
        return {"results": results}

    def decision_emit(self, request: DecisionEmitRequest) -> dict[str, Any]:
        record = RuntimeDecisionRecord(
            decision_key=request.decision_key,
            status=request.outcome_status,
            confidence=request.confidence,
            output={
                "title": request.title,
                "summary": request.summary,
                "owner": request.owner,
                "tags": request.tags,
                "related_tasks": request.related_tasks,
                "alternatives_considered": request.alternatives_considered,
            },
            rationale={"summary": request.rationale},
            evidence_refs=request.evidence_refs,
            lineage={"run_id": request.run_id} if request.run_id else {},
            metadata={
                "tool": "decision_emit",
                "tags": request.tags,
                "owner": request.owner,
            },
        )
        record_id = self.runtime_decision_store.emit(record, event_log=self.event_log)
        mirrored_path = None
        if request.mirror_to_vault:
            safe_title = (
                re.sub(r"[^A-Za-z0-9._-]+", "-", request.title.strip()).strip("-") or "decision"
            )
            vault_path = request.vault_path or f"decisions/{safe_title}.md"
            evidence_lines = [f"- {ref}" for ref in request.evidence_refs] or ["- none"]
            mirror_body = "\n".join(
                [
                    f"# {request.title}",
                    "",
                    f"Summary: {request.summary}",
                    f"Rationale: {request.rationale or 'n/a'}",
                    f"Confidence: {request.confidence:.2f}",
                    f"Outcome: {request.outcome_status}",
                    "",
                    "## Evidence",
                    *evidence_lines,
                ]
            )
            mirrored_path = self.vault_write(
                VaultWriteRequest(
                    operation="write_markdown",
                    path=vault_path,
                    body=mirror_body,
                    overwrite=True,
                    conflict_mode="overwrite",
                )
            ).path
        return {"record_id": record_id, "record": record.to_dict(), "mirrored_path": mirrored_path}

    def context_pack_build(self, request: ContextPackBuildRequest) -> dict[str, Any]:
        if self.context_pack_service is None:
            raise ValueError("Context pack service is unavailable")
        pack = self.context_pack_service.build(
            intent=request.subject,
            top_k=request.top_k,
            web_mode="off",
            persist=False,
            include_plan=True,
        )
        memory_hits = []
        if self.memory_retriever is not None:
            for row in self.memory_retriever.search(request.subject, top_k=5):
                timestamp = None
                if self.memory_store is not None:
                    stored = self.memory_store.ltm_get(row.memory_id)
                    timestamp = stored.updated_at if stored is not None else None
                memory_hits.append(
                    {
                        "memory_id": row.memory_id,
                        "score": row.score,
                        "snippet": row.content,
                        "memory_type": row.category,
                        "timestamp": timestamp,
                    }
                )
        tasks = [
            task.model_dump(mode="json") for task in self.task_store.list(status="open", limit=10)
        ]
        decisions = self.runtime_decision_store.query(limit=10)
        return {
            "metadata": {
                "subject": request.subject,
                "pack_type": request.pack_type,
                "budget_tokens": request.budget_tokens,
                "generated_at": _iso_now(),
            },
            "facts": [fact.model_dump(mode="json") for fact in pack.relevant_facts],
            "relevant_memory": memory_hits,
            "recent_decisions": decisions,
            "open_tasks": tasks,
            "provenance": {
                "context_pack_id": pack.pack_id,
                "sources": request.sources,
            },
            "constraints": pack.constraints,
            "preferences": pack.preferences,
        }

    def eval_run(self, request: EvalRunRequest) -> dict[str, Any]:
        runner = EvalHarnessRunner(
            db_path=self.settings.paths.db_path,
            goldens_dir=self.settings.paths.state_dir.parent / "brain" / "evals" / "goldens",
        )
        if not runner.goldens_dir.exists():
            runner = EvalHarnessRunner(
                db_path=self.settings.paths.db_path,
                goldens_dir=Path(__file__).resolve().parents[2] / "evals" / "goldens",
            )
        result = runner.run(suite=request.suite)
        return {
            "eval_run_id": result.eval_run_id,
            "suite": result.suite,
            "status": result.status,
            "total": result.total,
            "passed": result.passed,
            "failed": result.failed,
            "cases": [
                {
                    "case_id": case.case_id,
                    "status": case.status,
                    "reason": case.reason,
                    "metrics": case.metrics,
                }
                for case in result.cases
            ],
        }

    def run_query(self, request: RunQueryRequest) -> dict[str, Any]:
        sql = request.sql.strip()
        if not sql:
            raise ValueError("sql is required")
        normalized = sql.lower().lstrip()
        if not (
            normalized.startswith("select")
            or normalized.startswith("with")
            or normalized.startswith("explain")
        ):
            raise ValueError("run_query is read-only and only allows SELECT/WITH/EXPLAIN")
        payload = execute_duckdb_query(
            {
                "sql": sql,
                "sources": request.sources,
                "row_limit": 10 if request.preview else request.row_limit,
            }
        )
        if "error" in payload:
            raise ValueError(str(payload["error"]))
        payload["preview"] = request.preview
        return payload

    def github_pr_review(self, request: GitHubPRReviewRequest) -> dict[str, Any]:
        repo_root = self._resolve_git_repo(request.repo_path)
        range_expr = f"{request.base_ref}...{request.head_ref}"
        name_cmd = ["git", "-C", str(repo_root), "diff", "--name-only", range_expr]
        if request.path:
            name_cmd.extend(["--", request.path])
        names = subprocess.run(name_cmd, capture_output=True, text=True, check=False)
        if names.returncode != 0:
            raise ValueError(names.stderr.strip() or "git diff --name-only failed")
        changed_files = [line.strip() for line in names.stdout.splitlines() if line.strip()][
            : request.limit
        ]

        stat_cmd = ["git", "-C", str(repo_root), "diff", "--numstat", range_expr]
        if request.path:
            stat_cmd.extend(["--", request.path])
        stats = subprocess.run(stat_cmd, capture_output=True, text=True, check=False)
        if stats.returncode != 0:
            raise ValueError(stats.stderr.strip() or "git diff --numstat failed")

        files: list[dict[str, Any]] = []
        additions = 0
        deletions = 0
        for line in stats.stdout.splitlines():
            if not line.strip():
                continue
            added_raw, deleted_raw, path = (line.split("\t", 2) + ["", "", ""])[:3]
            added = 0 if added_raw == "-" else int(added_raw or 0)
            deleted = 0 if deleted_raw == "-" else int(deleted_raw or 0)
            additions += added
            deletions += deleted
            files.append({"path": path, "additions": added, "deletions": deleted})
        files = files[: request.limit]

        diff_cmd = ["git", "-C", str(repo_root), "diff", "--unified=1", range_expr]
        if request.path:
            diff_cmd.extend(["--", request.path])
        diff = subprocess.run(diff_cmd, capture_output=True, text=True, check=False)
        if diff.returncode != 0:
            raise ValueError(diff.stderr.strip() or "git diff failed")
        diff_text = diff.stdout

        code_files = [row["path"] for row in files if self._is_code_file(str(row["path"]))]
        test_files = [row["path"] for row in files if self._is_test_file(str(row["path"]))]
        risk_flags: list[str] = []
        if len(files) > 20:
            risk_flags.append("large_change_set")
        if additions + deletions > 800:
            risk_flags.append("large_diff")
        if (
            any(str(path).endswith((".sql", ".py", ".ts", ".tsx", ".js")) for path in code_files)
            and not test_files
        ):
            risk_flags.append("code_changed_without_tests")
        if "TODO" in diff_text or "FIXME" in diff_text:
            risk_flags.append("todo_markers_in_diff")
        if any(file["deletions"] > 200 for file in files):
            risk_flags.append("high_deletion_volume")

        summary_parts = [
            f"{len(files)} files changed",
            f"{additions} additions",
            f"{deletions} deletions",
        ]
        if test_files:
            summary_parts.append(f"{len(test_files)} test files updated")
        summary = ", ".join(summary_parts)
        likely_test_gaps = []
        if "code_changed_without_tests" in risk_flags:
            likely_test_gaps.append("Code changed but no test files were updated.")
        if any(path.endswith((".py", ".ts", ".tsx")) for path in code_files):
            likely_test_gaps.append("Review behavioral regressions in modified source files.")

        return {
            "mode": "local_git",
            "repo_root": str(repo_root),
            "compare_range": range_expr,
            "changed_files": changed_files,
            "files": files,
            "summary": summary,
            "risk_flags": risk_flags,
            "likely_test_gaps": likely_test_gaps,
        }

    def slack_message_search(self, request: SlackMessageSearchRequest) -> dict[str, Any]:
        query = request.query.strip().lower()
        if not query:
            raise ValueError("query is required")
        paths = request.paths or [
            str(path) for path in self.settings.integrations.slack_export_paths
        ]
        hits: list[dict[str, Any]] = []
        for file_path in self._iter_local_export_files(paths, suffixes={".json", ".jsonl"}):
            channel_name = (
                file_path.parent.name
                if file_path.parent != file_path.parent.parent
                else file_path.stem
            )
            if request.channel and request.channel.lower() not in channel_name.lower():
                continue
            for record in self._load_message_records(file_path):
                text = str(record.get("text") or "").strip()
                sender = str(record.get("user") or record.get("username") or "").strip()
                timestamp = str(record.get("ts") or record.get("timestamp") or "").strip()
                if request.sender and request.sender.lower() not in sender.lower():
                    continue
                score = self._score_text_match(text, query)
                if score <= 0:
                    continue
                hits.append(
                    {
                        "channel": channel_name,
                        "sender": sender,
                        "timestamp": timestamp,
                        "snippet": self._make_snippet(text, query),
                        "source": str(file_path),
                        "score": score,
                    }
                )
        hits.sort(key=lambda item: (-item["score"], item["timestamp"]), reverse=False)
        return {
            "query": request.query,
            "hits": hits[: request.limit],
            "searched_paths": paths,
        }

    def email_digest(self, request: EmailDigestRequest) -> dict[str, Any]:
        paths = request.paths or [str(path) for path in self.settings.integrations.email_mbox_paths]
        query = (request.query or "").strip().lower()
        sender_filter = (request.sender or "").strip().lower()
        messages: list[dict[str, Any]] = []
        task_candidates = 0
        decision_candidates = 0
        for raw_path in paths:
            path = Path(raw_path)
            if not path.exists() or not path.is_file():
                continue
            mbox = mailbox.mbox(path)
            try:
                for message in mbox:
                    parsed = self._summarize_email_message(message)
                    haystack = " ".join(
                        [
                            parsed["subject"].lower(),
                            parsed["sender"].lower(),
                            parsed["summary"].lower(),
                        ]
                    )
                    if query and query not in haystack:
                        continue
                    if sender_filter and sender_filter not in parsed["sender"].lower():
                        continue
                    task_candidates += len(parsed["candidate_tasks"])
                    decision_candidates += len(parsed["candidate_decisions"])
                    parsed["source"] = str(path)
                    messages.append(parsed)
            finally:
                mbox.close()
        messages = messages[: request.limit]
        return {
            "messages": messages,
            "summary": {
                "message_count": len(messages),
                "task_candidates": task_candidates,
                "decision_candidates": decision_candidates,
            },
        }

    def obsidian_canvas_read(self, request: ObsidianCanvasReadRequest) -> dict[str, Any]:
        paths = request.paths or [
            str(path) for path in self.settings.integrations.obsidian_canvas_paths
        ]
        canvases: list[dict[str, Any]] = []
        for raw_path in paths[: request.limit]:
            path = Path(raw_path)
            if not path.exists() or not path.is_file():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            nodes = payload.get("nodes") if isinstance(payload.get("nodes"), list) else []
            edges = payload.get("edges") if isinstance(payload.get("edges"), list) else []
            normalized_nodes = []
            linked_files: list[str] = []
            text_snippets: list[str] = []
            labels: list[str] = []
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                text = str(node.get("text") or "").strip()
                file_ref = str(node.get("file") or "").strip()
                label = str(node.get("label") or node.get("type") or "").strip()
                if file_ref:
                    linked_files.append(file_ref)
                if text:
                    text_snippets.append(text[:200])
                if label:
                    labels.append(label)
                normalized_nodes.append(
                    {
                        "id": node.get("id"),
                        "type": node.get("type"),
                        "label": label,
                        "text": text,
                        "file": file_ref or None,
                        "x": node.get("x"),
                        "y": node.get("y"),
                        "width": node.get("width"),
                        "height": node.get("height"),
                    }
                )
            normalized_edges = []
            for edge in edges:
                if not isinstance(edge, dict):
                    continue
                normalized_edges.append(
                    {
                        "id": edge.get("id"),
                        "from_node": edge.get("fromNode"),
                        "to_node": edge.get("toNode"),
                        "label": edge.get("label"),
                        "color": edge.get("color"),
                    }
                )
            canvases.append(
                {
                    "path": str(path),
                    "nodes": normalized_nodes,
                    "edges": normalized_edges,
                    "labels": sorted(set(label for label in labels if label)),
                    "linked_files": sorted(set(file_ref for file_ref in linked_files if file_ref)),
                    "text_snippets": text_snippets[:20],
                }
            )
        return {"canvases": canvases}

    def notion_sync(self, request: NotionSyncRequest) -> dict[str, Any]:
        from brain.runtime.auth_http import AuthProfileStore, http_request

        mapping_path = self.settings.integrations.notion_sync_mapping_path or (
            self.settings.paths.state_dir / "notion_sync_map.json"
        )
        mapping = self._load_json_payload(mapping_path, default={"pages": {}})
        pages_map = mapping.setdefault("pages", {})

        synced: list[dict[str, Any]] = []
        profile = None
        if not request.dry_run:
            if not self.settings.integrations.notion_enabled:
                raise ValueError("notion_sync is disabled by configuration")
            profile = AuthProfileStore(
                self.settings.paths.state_dir / "auth_profiles.json"
            ).get_profile(request.profile)
            if profile is None:
                raise ValueError(f"Unknown auth profile: {request.profile}")

        for raw_path in request.paths[: request.limit]:
            note_path = self._resolve_vault_path(raw_path, allow_outside_vault=False)
            if not note_path.exists() or not note_path.is_file():
                raise ValueError(f"Vault path does not exist: {note_path}")
            body = note_path.read_text(encoding="utf-8", errors="replace")
            title = self._extract_markdown_title(note_path, body)
            blocks = self._markdown_to_notion_blocks(body)
            existing = pages_map.get(str(note_path))
            page_payload: dict[str, Any] = {
                "path": str(note_path),
                "title": title,
                "block_count": len(blocks),
                "page_id": existing.get("page_id") if isinstance(existing, dict) else None,
                "target_parent_id": request.target_parent_id
                or (existing or {}).get("target_parent_id"),
                "dry_run": request.dry_run,
                "action": "plan",
            }
            if request.dry_run:
                page_payload["blocks_preview"] = blocks[:10]
                synced.append(page_payload)
                continue

            parent_id = request.target_parent_id or (
                existing.get("target_parent_id") if isinstance(existing, dict) else None
            )
            if not parent_id and not (isinstance(existing, dict) and existing.get("page_id")):
                raise ValueError(
                    f"target_parent_id is required for first-time notion sync of {note_path}"
                )
            notion_page_id = existing.get("page_id") if isinstance(existing, dict) else None
            if notion_page_id:
                create_result = {"json": {"id": notion_page_id}}
                page_payload["action"] = "append_snapshot"
            else:
                create_result = http_request(
                    profile=profile,
                    path_or_url="/v1/pages",
                    method="POST",
                    headers={"Notion-Version": "2022-06-28"},
                    json_body={
                        "parent": {"page_id": parent_id},
                        "properties": {
                            "title": {
                                "title": [
                                    {
                                        "type": "text",
                                        "text": {"content": title[:200]},
                                    }
                                ]
                            }
                        },
                    },
                )
                notion_page_id = (
                    (create_result.get("json") or {}) if isinstance(create_result, dict) else {}
                ).get("id")
                if not notion_page_id:
                    raise ValueError(
                        f"Failed to create Notion page for {note_path}: {create_result.get('error') or create_result.get('body') or 'unknown error'}"  # noqa: E501
                    )
                page_payload["action"] = "create_page"

            append_result = http_request(
                profile=profile,
                path_or_url=f"/v1/blocks/{notion_page_id}/children",
                method="PATCH",
                headers={"Notion-Version": "2022-06-28"},
                json_body={"children": blocks[:100]},
            )
            if append_result.get("error") or (append_result.get("status_code", 200) >= 400):
                raise ValueError(
                    f"Failed to append Notion blocks for {note_path}: {append_result.get('error') or append_result.get('body') or 'unknown error'}"  # noqa: E501
                )

            pages_map[str(note_path)] = {
                "page_id": notion_page_id,
                "title": title,
                "target_parent_id": parent_id,
                "last_synced_at": _iso_now(),
                "profile": request.profile,
            }
            page_payload["page_id"] = notion_page_id
            synced.append(page_payload)

        if not request.dry_run:
            self._save_json_payload(mapping_path, mapping)
            self._log_mutation(
                event_type="tools.notion_sync",
                target=str(mapping_path),
                inputs=request.model_dump(mode="json"),
                outputs={"synced": synced, "mapping_path": str(mapping_path)},
            )
        return {
            "synced": synced,
            "mapping_path": str(mapping_path),
            "dry_run": request.dry_run,
        }

    def _resolve_vault_path(self, raw_path: str, *, allow_outside_vault: bool) -> Path:
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = self.settings.paths.vault / candidate
        if allow_outside_vault:
            return candidate.expanduser().resolve()
        return _ensure_within_root(candidate, self.settings.paths.vault)

    def _resolve_git_path(self, raw_path: str) -> tuple[Path, str]:
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = (Path.cwd() / candidate).resolve()
        else:
            candidate = candidate.resolve()
        probe = subprocess.run(
            ["git", "-C", str(candidate.parent), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0:
            raise ValueError(f"Not inside a git repository: {candidate}")
        repo_root = Path(probe.stdout.strip()).resolve()
        if candidate != repo_root and repo_root not in candidate.parents:
            raise ValueError(f"Path is outside git repository: {candidate}")
        rel_path = str(candidate.relative_to(repo_root))
        return repo_root, rel_path

    def _resolve_git_repo(self, raw_path: str) -> Path:
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = (Path.cwd() / candidate).resolve()
        else:
            candidate = candidate.resolve()
        probe_path = candidate if candidate.is_dir() else candidate.parent
        probe = subprocess.run(
            ["git", "-C", str(probe_path), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0:
            raise ValueError(f"Not inside a git repository: {candidate}")
        return Path(probe.stdout.strip()).resolve()

    def _resolve_shell_argv(self, request: ShellExecRequest) -> list[str]:
        if request.argv:
            return [str(value) for value in request.argv]
        if not request.command:
            raise ValueError("Either argv or command is required")
        if any(token in request.command for token in _SHELL_META_CHARS):
            raise ValueError("Shell metacharacters are not allowed; pass argv instead")
        argv = shlex.split(request.command)
        if not argv:
            raise ValueError("Command is empty")
        return argv

    def _extract_html_text(self, html: str, *, base_url: str) -> tuple[str, str, str]:
        soup = BeautifulSoup(html, "lxml")
        for selector in ("script", "style", "noscript", "nav", "header", "footer", "aside"):
            for node in soup.select(selector):
                node.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        canonical = base_url
        canonical_node = soup.find("link", rel=lambda value: value and "canonical" in value.lower())
        if canonical_node and canonical_node.get("href"):
            canonical = urllib.parse.urljoin(base_url, canonical_node["href"])

        main = soup.find("main") or soup.find("article") or soup.body or soup
        text = main.get_text("\n", strip=True)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return title, canonical, text

    def _load_calendar_events(
        self, paths: list[str] | None
    ) -> tuple[list[_ParsedCalendarEvent], bool]:
        selected_paths = [
            Path(value)
            for value in (paths or [str(path) for path in self.settings.calendar.ics_paths])
        ]
        events: list[_ParsedCalendarEvent] = []
        recurrence_limited = False
        for path in selected_paths:
            if not path.exists() or not path.is_file():
                continue
            unfolded: list[str] = []
            previous = ""
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith((" ", "\t")) and unfolded:
                    unfolded[-1] = unfolded[-1] + line[1:]
                else:
                    unfolded.append(line)
                previous = line
                _ = previous
            blocks: list[dict[str, list[tuple[dict[str, str], str]]]] = []
            current: dict[str, list[tuple[dict[str, str], str]]] | None = None
            for line in unfolded:
                if line == "BEGIN:VEVENT":
                    current = {}
                    continue
                if line == "END:VEVENT":
                    if current is not None:
                        blocks.append(current)
                    current = None
                    continue
                if current is None or ":" not in line:
                    continue
                key, value = line.split(":", 1)
                parts = key.split(";")
                name = parts[0].upper()
                params: dict[str, str] = {}
                for chunk in parts[1:]:
                    if "=" in chunk:
                        p_key, p_value = chunk.split("=", 1)
                        params[p_key.upper()] = p_value
                current.setdefault(name, []).append((params, value))

            for block in blocks:
                parsed = self._parse_calendar_block(block, source=str(path))
                if parsed is None:
                    continue
                instances, limited = self._expand_calendar_event(parsed, block)
                recurrence_limited = recurrence_limited or limited
                events.extend(instances)
        return events, recurrence_limited

    def _parse_calendar_block(
        self,
        block: dict[str, list[tuple[dict[str, str], str]]],
        *,
        source: str,
    ) -> _ParsedCalendarEvent | None:
        if "DTSTART" not in block:
            return None
        dtstart_params, dtstart_value = block["DTSTART"][0]
        dtend_params, dtend_value = block.get("DTEND", [(dtstart_params, "")])[0]
        start_at = self._parse_ics_datetime(dtstart_value, dtstart_params)
        end_at = self._parse_ics_datetime(dtend_value, dtend_params) if dtend_value else None
        summary = block.get("SUMMARY", [({}, "Untitled event")])[0][1]
        location = block.get("LOCATION", [({}, "")])[0][1] or None
        description = block.get("DESCRIPTION", [({}, "")])[0][1] or None
        attendees = []
        for _, attendee_value in block.get("ATTENDEE", []):
            attendee_clean = attendee_value.replace("mailto:", "").replace("MAILTO:", "")
            attendees.append(attendee_clean)
        timezone = dtstart_params.get("TZID")
        return _ParsedCalendarEvent(
            title=summary,
            start_at=start_at,
            end_at=end_at,
            timezone=timezone,
            attendees=attendees,
            location=location,
            description=description,
            source=source,
        )

    def _parse_ics_datetime(self, raw: str, params: dict[str, str]) -> datetime:
        if not raw:
            return _utc_now()
        if raw.endswith("Z"):
            return datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        if "T" in raw:
            return datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
        return datetime.strptime(raw, "%Y%m%d").replace(tzinfo=UTC)

    def _expand_calendar_event(
        self,
        event: _ParsedCalendarEvent,
        raw_block: dict[str, list[tuple[dict[str, str], str]]],
    ) -> tuple[list[_ParsedCalendarEvent], bool]:
        rrule_values = raw_block.get("RRULE")
        if not rrule_values:
            return [event], False
        parts = {
            match.group("key"): match.group("value")
            for match in _RRULE_KV_RE.finditer(rrule_values[0][1])
        }
        freq = parts.get("FREQ", "").upper()
        interval = max(1, int(parts.get("INTERVAL", "1")))
        count = min(int(parts.get("COUNT", "10")), 25)
        until_raw = parts.get("UNTIL")
        until = self._parse_ics_datetime(until_raw, {}) if until_raw else None
        if freq not in {"DAILY", "WEEKLY"}:
            return [event], True
        delta = timedelta(days=interval if freq == "DAILY" else 7 * interval)
        events = [event]
        current_start = event.start_at
        current_end = event.end_at
        for _ in range(1, count):
            current_start = current_start + delta
            current_end = current_end + delta if current_end else None
            if until and current_start > until:
                break
            events.append(
                _ParsedCalendarEvent(
                    title=event.title,
                    start_at=current_start,
                    end_at=current_end,
                    timezone=event.timezone,
                    attendees=list(event.attendees),
                    location=event.location,
                    description=event.description,
                    source=event.source,
                )
            )
        return events, False

    @staticmethod
    def _is_test_file(path: str) -> bool:
        lowered = path.lower()
        return "/tests/" in lowered or lowered.startswith("tests/") or "test_" in Path(lowered).name

    @staticmethod
    def _is_code_file(path: str) -> bool:
        return Path(path).suffix.lower() in {
            ".py",
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".sql",
            ".go",
            ".rs",
        }

    @staticmethod
    def _score_text_match(text: str, query: str) -> int:
        text_lower = text.lower()
        tokens = [token for token in re.split(r"\s+", query) if token]
        if not tokens:
            return 0
        return sum(text_lower.count(token) for token in tokens)

    @staticmethod
    def _make_snippet(text: str, query: str, *, width: int = 220) -> str:
        text_clean = re.sub(r"\s+", " ", text).strip()
        if len(text_clean) <= width:
            return text_clean
        query_lower = query.lower()
        idx = text_clean.lower().find(query_lower)
        if idx < 0:
            return text_clean[:width].rstrip() + "..."
        start = max(0, idx - width // 3)
        end = min(len(text_clean), start + width)
        snippet = text_clean[start:end]
        if start > 0:
            snippet = "..." + snippet
        if end < len(text_clean):
            snippet = snippet + "..."
        return snippet

    @staticmethod
    def _iter_local_export_files(paths: list[str], *, suffixes: set[str]) -> list[Path]:
        files: list[Path] = []
        for raw_path in paths:
            path = Path(raw_path)
            if not path.exists():
                continue
            if path.is_file():
                if path.suffix.lower() in suffixes:
                    files.append(path)
                continue
            for child in path.rglob("*"):
                if child.is_file() and child.suffix.lower() in suffixes:
                    files.append(child)
        return sorted(set(files))

    @staticmethod
    def _load_message_records(path: Path) -> list[dict[str, Any]]:
        if path.suffix.lower() == ".jsonl":
            records = []
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except (
                    json.JSONDecodeError
                ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                    continue
                if isinstance(payload, dict):
                    records.append(payload)
            return records
        try:
            payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return []
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            messages = payload.get("messages")
            if isinstance(messages, list):
                return [item for item in messages if isinstance(item, dict)]
        return []

    def _summarize_email_message(self, message: Message) -> dict[str, Any]:
        subject = str(message.get("subject") or "").strip()
        sender = str(message.get("from") or "").strip()
        date = str(message.get("date") or "").strip()
        body = self._extract_email_body(message)
        summary = self._make_snippet(body, subject or sender or "message", width=260)
        candidate_tasks = self._extract_candidate_task_lines(body)
        candidate_decisions = self._extract_candidate_decision_lines(body)
        return {
            "subject": subject,
            "sender": sender,
            "date": date,
            "summary": summary,
            "candidate_tasks": candidate_tasks[:5],
            "candidate_decisions": candidate_decisions[:5],
        }

    @staticmethod
    def _extract_email_body(message: Message) -> str:
        if message.is_multipart():
            parts: list[str] = []
            for part in message.walk():
                if part.get_content_maintype() == "multipart":
                    continue
                if part.get_content_type() not in {"text/plain", "text/html"}:
                    continue
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                text = payload.decode(charset, errors="replace")
                if part.get_content_type() == "text/html":
                    soup = BeautifulSoup(text, "lxml")
                    text = soup.get_text("\n", strip=True)
                parts.append(text)
            return "\n".join(part for part in parts if part).strip()
        payload = message.get_payload(decode=True)
        if isinstance(payload, bytes):
            charset = message.get_content_charset() or "utf-8"
            return payload.decode(charset, errors="replace").strip()
        return str(payload or "").strip()

    @staticmethod
    def _extract_candidate_task_lines(text: str) -> list[str]:
        candidates = []
        for line in re.split(r"[\n\r]+", text):
            line = line.strip()
            if not line:
                continue
            if re.search(
                r"\b(todo|action item|follow up|need to|please|deadline|due)\b", line, re.I
            ):
                candidates.append(line[:240])
        return candidates

    @staticmethod
    def _extract_candidate_decision_lines(text: str) -> list[str]:
        candidates = []
        for line in re.split(r"[\n\r]+", text):
            line = line.strip()
            if not line:
                continue
            if re.search(
                r"\b(decided|decision|approve|approved|we will|chosen|select)\b", line, re.I
            ):
                candidates.append(line[:240])
        return candidates

    @staticmethod
    def _load_json_payload(path: Path, *, default: dict[str, Any]) -> dict[str, Any]:
        if not path.exists():
            return dict(default)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return dict(default)
        return payload if isinstance(payload, dict) else dict(default)

    @staticmethod
    def _save_json_payload(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    @staticmethod
    def _extract_markdown_title(path: Path, body: str) -> str:
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                return stripped[2:].strip()[:200]
        return path.stem.replace("-", " ").replace("_", " ").strip()[:200] or "Untitled"

    def _markdown_to_notion_blocks(self, body: str) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        current_list: list[str] = []
        paragraphs: list[str] = []

        def flush_paragraphs() -> None:
            while paragraphs:
                chunk = paragraphs.pop(0)
                blocks.append(self._notion_rich_text_block("paragraph", chunk))

        def flush_list() -> None:
            while current_list:
                chunk = current_list.pop(0)
                blocks.append(self._notion_rich_text_block("bulleted_list_item", chunk))

        for raw_line in body.splitlines():
            line = raw_line.rstrip()
            stripped = line.strip()
            if not stripped:
                flush_paragraphs()
                flush_list()
                continue
            if stripped.startswith("# "):
                flush_paragraphs()
                flush_list()
                blocks.append(self._notion_rich_text_block("heading_1", stripped[2:].strip()))
                continue
            if stripped.startswith("## "):
                flush_paragraphs()
                flush_list()
                blocks.append(self._notion_rich_text_block("heading_2", stripped[3:].strip()))
                continue
            if stripped.startswith("### "):
                flush_paragraphs()
                flush_list()
                blocks.append(self._notion_rich_text_block("heading_3", stripped[4:].strip()))
                continue
            if stripped.startswith(("- ", "* ")):
                flush_paragraphs()
                current_list.append(stripped[2:].strip()[:1800])
                continue
            paragraphs.append(stripped[:1800])
        flush_paragraphs()
        flush_list()
        return blocks[:100]

    @staticmethod
    def _notion_rich_text_block(block_type: str, text: str) -> dict[str, Any]:
        return {
            "object": "block",
            "type": block_type,
            block_type: {
                "rich_text": [
                    {
                        "type": "text",
                        "text": {"content": text[:1800]},
                    }
                ]
            },
        }

    def _log_mutation(
        self,
        *,
        event_type: str,
        target: str,
        inputs: dict[str, Any],
        outputs: dict[str, Any],
        status: str = "completed",
    ) -> None:
        if self.event_log is None:
            return
        try:
            self.event_log.log_event(
                event_type=event_type,
                actor="agent",
                inputs={"target": target, **inputs},
                outputs=outputs,
                status=status,
            )
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return


def kernel_vault_write(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.vault_write(VaultWriteRequest(**kwargs)).model_dump(mode="json")


def kernel_calendar_read(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.calendar_read(CalendarQueryRequest(**kwargs)).model_dump(mode="json")


def kernel_apple_health(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    _ = kwargs
    return service.apple_health()


def kernel_apple_mail_search(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.apple_mail_search(AppleMailSearchRequest(**kwargs))


def kernel_apple_mailboxes(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.apple_mailboxes(AppleMailboxListRequest(**kwargs))


def kernel_apple_mail_get(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.apple_mail_get(AppleMessageGetRequest(**kwargs))


def kernel_apple_calendar_next(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    _ = kwargs
    return service.apple_calendar_next()


def kernel_apple_calendar_events(
    service: LocalPlatformToolService, **kwargs: Any
) -> dict[str, Any]:
    return service.apple_calendar_events(AppleEventListRequest(**kwargs))


def kernel_apple_calendar_get(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.apple_calendar_get(AppleEventGetRequest(**kwargs))


def kernel_apple_event_attendees(
    service: LocalPlatformToolService, **kwargs: Any
) -> dict[str, Any]:
    return service.apple_event_attendees(AppleEventGetRequest(**kwargs))


def kernel_apple_reminders(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.apple_reminders(AppleReminderListRequest(**kwargs))


def kernel_apple_reminder_get(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.apple_reminder_get(AppleReminderGetRequest(**kwargs))


def kernel_apple_next_meeting_unread_mail(
    service: LocalPlatformToolService, **kwargs: Any
) -> dict[str, Any]:
    return service.apple_next_meeting_unread_mail(AppleWorkflowRequest(**kwargs))


def kernel_apple_day_summary(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    _ = kwargs
    return service.apple_day_summary()


def kernel_apple_recent_attendee_mail(
    service: LocalPlatformToolService, **kwargs: Any
) -> dict[str, Any]:
    return service.apple_recent_attendee_mail(AppleWorkflowRequest(**kwargs))


def kernel_git_file_history(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.git_file_history(GitQueryRequest(**kwargs))


def kernel_git_recent_changes(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.git_recent_changes(GitQueryRequest(**kwargs))


def kernel_git_line_blame(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.git_line_blame(GitQueryRequest(**kwargs))


def kernel_shell_exec(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.shell_exec(ShellExecRequest(**kwargs)).model_dump(mode="json")


def kernel_web_fetch(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.web_fetch(WebFetchRequest(**kwargs)).model_dump(mode="json")


def kernel_task_create(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.task_create(TaskCreateRequest(**kwargs))


def kernel_task_update(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.task_update(TaskUpdateRequest(**kwargs))


def kernel_memory_search(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.memory_search_semantic(MemorySearchRequest(**kwargs))


def kernel_decision_emit(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.decision_emit(DecisionEmitRequest(**kwargs))


def kernel_context_pack_build(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.context_pack_build(ContextPackBuildRequest(**kwargs))


def kernel_eval_run(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.eval_run(EvalRunRequest(**kwargs))


def kernel_run_query(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.run_query(RunQueryRequest(**kwargs))


def kernel_github_pr_review(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.github_pr_review(GitHubPRReviewRequest(**kwargs))


def kernel_slack_message_search(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.slack_message_search(SlackMessageSearchRequest(**kwargs))


def kernel_email_digest(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.email_digest(EmailDigestRequest(**kwargs))


def kernel_obsidian_canvas_read(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.obsidian_canvas_read(ObsidianCanvasReadRequest(**kwargs))


def kernel_notion_sync(service: LocalPlatformToolService, **kwargs: Any) -> dict[str, Any]:
    return service.notion_sync(NotionSyncRequest(**kwargs))


class MusicRecommendRequest(BaseModel):
    mood: str | None = None
    provider: str = "spotify"


def kernel_music_recommend(
    service: LocalPlatformToolService,
    request: MusicRecommendRequest | dict[str, Any] = None,
    **kwargs,
) -> dict[str, Any]:
    if request is None:
        request = MusicRecommendRequest(**kwargs)
    elif isinstance(request, dict):
        request = MusicRecommendRequest(**request)

    from brain.integrations.music.recommend import MusicRecommender
    from brain.integrations.music.store import MusicStore

    store = MusicStore()
    recommender = MusicRecommender(store)
    result = recommender.recommend(request.provider, request.mood)

    return {
        "vibe": result.vibe,
        "rationale": result.rationale,
        "recommended_track": {
            "name": result.track.name,
            "artists": [a.name for a in result.track.artists],
            "uri": result.track.uri,
        }
        if result.track
        else None,
        "candidates": [
            {"name": t.name, "artists": [a.name for a in t.artists], "uri": t.uri}
            for t in result.candidates
        ],
    }


__all__ = [
    "AppleMailSearchRequest",
    "AppleWorkflowRequest",
    "CalendarEvent",
    "CalendarQueryRequest",
    "CalendarReadResult",
    "ContextPackBuildRequest",
    "DecisionEmitRequest",
    "EmailDigestRequest",
    "EvalRunRequest",
    "GitHubPRReviewRequest",
    "GitQueryRequest",
    "LocalPlatformToolService",
    "MemorySearchRequest",
    "NotionSyncRequest",
    "ObsidianCanvasReadRequest",
    "RunQueryRequest",
    "ShellExecRequest",
    "SlackMessageSearchRequest",
    "ShellExecResult",
    "TaskCreateRequest",
    "TaskUpdateRequest",
    "VaultWriteRequest",
    "VaultWriteResult",
    "WebFetchRequest",
    "WebFetchResult",
    "kernel_apple_calendar_next",
    "kernel_apple_calendar_events",
    "kernel_apple_calendar_get",
    "kernel_apple_day_summary",
    "kernel_apple_event_attendees",
    "kernel_apple_health",
    "kernel_apple_mail_get",
    "kernel_apple_mailboxes",
    "kernel_apple_mail_search",
    "kernel_apple_next_meeting_unread_mail",
    "kernel_apple_recent_attendee_mail",
    "kernel_calendar_read",
    "kernel_context_pack_build",
    "kernel_decision_emit",
    "kernel_email_digest",
    "kernel_eval_run",
    "kernel_git_file_history",
    "kernel_git_line_blame",
    "kernel_git_recent_changes",
    "kernel_github_pr_review",
    "kernel_memory_search",
    "kernel_music_recommend",
    "kernel_notion_sync",
    "kernel_obsidian_canvas_read",
    "kernel_run_query",
    "kernel_shell_exec",
    "kernel_slack_message_search",
    "kernel_task_create",
    "kernel_task_update",
    "kernel_vault_write",
    "kernel_web_fetch",
]

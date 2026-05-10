"""Inbound channels router — accepts external pushes into SecondBrain.

Endpoints:
  POST /inbound/ingest   — ingest a file path or raw text into the vault
  POST /inbound/alert    — triage an incoming alert against vault context
  POST /inbound/meeting  — process a meeting transcript

Auth: Bearer token via SB_CHANNEL_TOKEN env var.
If SB_CHANNEL_TOKEN is unset the endpoints are disabled (503).

Mount in create_serve_app() via:
    from .routers import inbound
    app.include_router(inbound.build_router())
"""

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_TOKEN_ENV = "SB_CHANNEL_TOKEN"


# ── request / response models ─────────────────────────────────────────────────


class IngestRequest(BaseModel):
    path: str = Field("", description="Absolute path to file or directory to ingest")
    text: str = Field("", description="Raw text content to ingest (written to a temp vault file)")
    filename: str = Field(
        "", description="Filename hint when text is provided (default: inbound.md)"
    )
    source: str = Field("inbound", description="Source label for the event log")


class AlertRequest(BaseModel):
    title: str = Field("", description="Alert title or name")
    body: str = Field(..., description="Full alert body / stack trace")
    severity: str = Field("unknown", description="critical | high | medium | low | unknown")
    service: str = Field("", description="Affected service or component")
    source: str = Field("external", description="Alerting system name")


class MeetingRequest(BaseModel):
    transcript: str = Field(..., description="Full meeting transcript text")
    title: str = Field("", description="Optional meeting title")
    participants: list[str] = Field(default_factory=list)
    save_to_vault: bool = Field(True, description="Persist the processed output to vault/00_inbox/")


class ReadwiseHighlight(BaseModel):
    id: int | str
    text: str
    note: str = ""
    location: int | str | None = None
    highlighted_at: str = ""


class ReadwiseBook(BaseModel):
    title: str = "Untitled"
    author: str = ""
    category: str = ""
    highlights: list[ReadwiseHighlight] = Field(default_factory=list)


class ReadwiseRequest(BaseModel):
    """Readwise export-style payload — see https://readwise.io/api_deets."""

    books: list[ReadwiseBook] = Field(default_factory=list)


class ChannelResponse(BaseModel):
    ok: bool
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


# ── auth ──────────────────────────────────────────────────────────────────────


def _check_token(request: Request) -> None:
    expected = os.environ.get(_TOKEN_ENV, "")
    if not expected:
        raise HTTPException(
            status_code=503,
            detail=(
                f"Inbound channels are disabled. "
                f"Set the {_TOKEN_ENV} environment variable to enable them."
            ),
        )
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    if auth_header[7:] != expected:
        raise HTTPException(status_code=403, detail="Invalid token")


# ── router ────────────────────────────────────────────────────────────────────


def build_router() -> APIRouter:
    router = APIRouter(prefix="/inbound", tags=["inbound-channels"])

    @router.get("/health")
    def inbound_health() -> dict[str, Any]:
        """Check if inbound channels are enabled (no auth required)."""
        enabled = bool(os.environ.get(_TOKEN_ENV))
        return {
            "enabled": enabled,
            "endpoints": ["/ingest", "/alert", "/meeting", "/readwise"],
        }

    @router.post("/ingest", response_model=ChannelResponse)
    def inbound_ingest(request: Request, body: IngestRequest) -> ChannelResponse:
        """Ingest a file path or raw text into the SecondBrain vault."""
        _check_token(request)
        try:
            from pathlib import Path
            from brain.runtime.service_factory import (
                ensure_runtime_initialized,
                get_event_log,
                get_file_hash_store,
                get_vector_store,
            )
            from brain.ingest import IngestService, IngestOptions

            settings = ensure_runtime_initialized()

            if body.text:
                filename = body.filename or "inbound.md"
                tmp_path = Path(settings.paths.vault) / "00_inbox" / filename
                tmp_path.parent.mkdir(parents=True, exist_ok=True)
                # Wrap raw captures in Obsidian-friendly frontmatter so the
                # Properties view renders source/captured_at and the tag pane
                # filters them. Skip if the body already starts with `---`.
                from datetime import datetime, timezone

                raw_body = body.text
                if not raw_body.lstrip().startswith("---"):
                    src = body.source or "inbound"
                    captured_at = datetime.now(timezone.utc).isoformat()
                    front = (
                        "---\n"
                        f"source: {src}\n"
                        "type: capture\n"
                        f"captured_at: {captured_at}\n"
                        f"tags: [capture, capture/{src}]\n"
                        "---\n\n"
                    )
                    raw_body = front + raw_body
                tmp_path.write_text(raw_body, encoding="utf-8")
                target = tmp_path
            elif body.path:
                target = Path(body.path)
            else:
                raise HTTPException(status_code=400, detail="Provide 'path' or 'text'")

            svc = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
            opts = IngestOptions(supported_extensions=tuple(settings.ingest.supported_extensions))
            summary = svc.ingest_path(target, opts)

            chunks_added = getattr(summary, "total_chunks", 0)
            files_processed = getattr(summary, "indexed_count", 0)
            files_skipped = getattr(summary, "skipped_count", 0)
            logger.info("inbound/ingest: %s — %d chunks", target, chunks_added)
            return ChannelResponse(
                ok=True,
                message=f"Ingested {target.name}",
                data={
                    "path": str(target),
                    "files_processed": files_processed,
                    "chunks_added": chunks_added,
                    "files_skipped": files_skipped,
                },
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("inbound/ingest failed")
            raise HTTPException(status_code=500, detail=str(exc))

    @router.post("/alert", response_model=ChannelResponse)
    def inbound_alert(request: Request, body: AlertRequest) -> ChannelResponse:
        """Triage an incoming alert against vault context and return a summary."""
        _check_token(request)
        try:
            from brain.runtime.service_factory import (
                ensure_runtime_initialized,
                get_event_log,
                get_vector_store,
            )
            from brain.data_agent import DataAgent

            settings = ensure_runtime_initialized()

            question = (
                f"Alert from {body.source}: [{body.severity.upper()}] {body.title}\n\n"
                f"{body.body}\n\n"
                f"Find any relevant context in the vault about the service '{body.service}' "
                "and suggest immediate triage actions."
            )
            agent = DataAgent(settings, get_event_log(), vector_store=get_vector_store())
            result = agent.answer(question)

            logger.info("inbound/alert: triaged — %s", body.title)
            return ChannelResponse(
                ok=True,
                message="Alert triaged",
                data={
                    "answer": result.answer,
                    "confidence": result.confidence,
                    "sources": result.sources[:5],
                    "severity": body.severity,
                },
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("inbound/alert failed")
            raise HTTPException(status_code=500, detail=str(exc))

    @router.post("/meeting", response_model=ChannelResponse)
    def inbound_meeting(request: Request, body: MeetingRequest) -> ChannelResponse:
        """Process a meeting transcript through the SecondBrain meeting copilot."""
        _check_token(request)
        try:
            from pathlib import Path
            from brain.meeting import run_meeting_copilot
            from brain.runtime.service_factory import ensure_runtime_initialized

            settings = ensure_runtime_initialized()

            output = run_meeting_copilot(
                body.transcript,
                title=body.title,
                participants=body.participants or None,
            )

            saved_path = None
            if body.save_to_vault and (output.action_items or output.summary):
                from brain.runtime.service_factory import (
                    get_event_log,
                    get_file_hash_store,
                    get_vector_store,
                )
                from brain.ingest import IngestService, IngestOptions
                import re
                from datetime import date

                from datetime import datetime, timezone

                slug = re.sub(r"[^a-z0-9]+", "-", (body.title or "meeting").lower()).strip("-")
                today_iso = date.today().isoformat()
                filename = f"{today_iso}-{slug}.md"
                vault_path = Path(settings.paths.vault) / "00_inbox" / filename
                vault_path.parent.mkdir(parents=True, exist_ok=True)

                # Obsidian-friendly frontmatter so the meeting is filterable
                # and renders structured fields in the Properties view.
                participants_yaml = (
                    "[" + ", ".join(repr(p) for p in (body.participants or [])) + "]"
                )
                front_lines = [
                    "---",
                    f"date: {today_iso}",
                    "type: meeting",
                    f'title: "{body.title or "Meeting"}"',
                    f"participants: {participants_yaml}",
                    f"action_item_count: {len(output.action_items)}",
                    f"created_at: {datetime.now(timezone.utc).isoformat()}",
                    "tags: [meeting, sb/meeting]",
                    "---",
                    "",
                ]
                md_lines = list(front_lines)
                md_lines.append(f"# {body.title or 'Meeting'}")
                md_lines.append("")
                md_lines.append(output.summary)
                md_lines.append("")
                if output.action_items:
                    md_lines.append("## Action Items")
                    md_lines.append("")
                    for item in output.action_items:
                        owner = getattr(item, "owner", "?")
                        # GFM checkbox + owner-as-wikilink so Obsidian renders
                        # the action as a task and links the assignee.
                        owner_link = (
                            f"[[{owner}]]" if owner and owner != "?" else "(unassigned)"
                        )
                        md_lines.append(f"- [ ] {owner_link}: {item.text}")
                    md_lines.append("")
                vault_path.write_text("\n".join(md_lines), encoding="utf-8")

                svc = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
                ingest_opts = IngestOptions(
                    supported_extensions=tuple(settings.ingest.supported_extensions)
                )
                svc.ingest_path(vault_path, ingest_opts)
                saved_path = str(vault_path)

            action_items = [
                {"text": a.text, "owner": getattr(a, "owner", "")} for a in output.action_items
            ]
            logger.info(
                "inbound/meeting: %d action items, saved=%s",
                len(action_items),
                saved_path,
            )
            return ChannelResponse(
                ok=True,
                message=f"Processed meeting — {len(action_items)} action items",
                data={
                    "summary": output.summary,
                    "action_items": action_items,
                    "risks": [str(r) for r in output.risks],
                    "follow_ups": [str(f) for f in output.follow_ups],
                    "saved_to": saved_path,
                },
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("inbound/meeting failed")
            raise HTTPException(status_code=500, detail=str(exc))

    @router.post("/readwise", response_model=ChannelResponse)
    def inbound_readwise(request: Request, body: ReadwiseRequest) -> ChannelResponse:
        """Receive Readwise export-style highlights and ingest each one."""
        _check_token(request)
        try:
            from datetime import date
            from pathlib import Path
            import re

            from brain.runtime.service_factory import (
                ensure_runtime_initialized,
                get_event_log,
                get_file_hash_store,
                get_vector_store,
            )
            from brain.ingest import IngestService, IngestOptions

            settings = ensure_runtime_initialized()
            books = body.books or []
            if not books:
                raise HTTPException(status_code=400, detail="No books in payload")

            highlights_written = 0
            book_summaries: list[dict[str, Any]] = []
            today_str = date.today().isoformat()
            base_dir = Path(settings.paths.vault) / "00_inbox" / "readwise"

            def _slugify(value: str, fallback: str = "untitled") -> str:
                s = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
                return s or fallback

            def _yaml_list(items: list[str]) -> str:
                return "[" + ", ".join(items) + "]"

            for book in books:
                slug = _slugify(book.title, "untitled")
                book_dir = base_dir / slug
                book_dir.mkdir(parents=True, exist_ok=True)

                tag_list = ["readwise"]
                if book.category:
                    tag_list.append(f"readwise/{_slugify(book.category, 'misc')}")
                if book.title:
                    tag_list.append(f"book/{slug}")

                book_count = 0
                for h in book.highlights or []:
                    fname = f"{h.id}.md"
                    fpath = book_dir / fname
                    if fpath.exists():
                        continue
                    front_lines = [
                        "---",
                        "source: readwise",
                        "type: highlight",
                        f'book: "{book.title}"',
                        f'author: "{book.author}"',
                        f'category: "{book.category}"',
                        f"highlight_id: {h.id}",
                        f'location: "{h.location or ""}"',
                        f'highlighted_at: "{h.highlighted_at or ""}"',
                        f"received_at: {today_str}",
                        f"tags: {_yaml_list(tag_list)}",
                        "---",
                        "",
                    ]
                    body_lines = [(h.text or "").strip(), ""]
                    note_text = (h.note or "").strip()
                    if note_text:
                        body_lines.append(f"> _Note:_ {note_text}")
                        body_lines.append("")
                    if book.title:
                        body_lines.append(
                            f"_From [[readwise/{slug}/index|{book.title}]]._"
                        )
                    fpath.write_text(
                        "\n".join(front_lines + body_lines) + "\n", encoding="utf-8"
                    )
                    book_count += 1
                    highlights_written += 1

                # Per-book index page makes the per-highlight wikilinks resolve.
                index_path = book_dir / "index.md"
                if not index_path.exists() and book_count > 0:
                    idx_lines = [
                        "---",
                        f'title: "{book.title}"',
                        "type: readwise-book",
                        f'author: "{book.author}"',
                        f'category: "{book.category}"',
                        f"tags: {_yaml_list(tag_list)}",
                        "---",
                        "",
                        f"# {book.title}",
                        "",
                    ]
                    if book.author:
                        idx_lines.append(f"By {book.author}.")
                        idx_lines.append("")
                    idx_lines.append(
                        "Readwise highlights are saved as individual notes in this folder."
                    )
                    idx_lines.append("")
                    index_path.write_text("\n".join(idx_lines), encoding="utf-8")

                if book_count > 0:
                    book_summaries.append(
                        {"title": book.title, "slug": slug, "highlights_added": book_count}
                    )

            chunks_added_total = 0
            if highlights_written > 0:
                svc = IngestService(
                    get_vector_store(), get_file_hash_store(), get_event_log()
                )
                opts = IngestOptions(
                    supported_extensions=tuple(settings.ingest.supported_extensions)
                )
                summary = svc.ingest_path(base_dir, opts)
                chunks_added_total = getattr(summary, "total_chunks", 0)

            logger.info(
                "inbound/readwise: %d highlights across %d books, %d chunks indexed",
                highlights_written,
                len(book_summaries),
                chunks_added_total,
            )
            return ChannelResponse(
                ok=True,
                message=(
                    f"Ingested {highlights_written} highlight(s) "
                    f"across {len(book_summaries)} book(s)"
                ),
                data={
                    "highlights_added": highlights_written,
                    "books": book_summaries,
                    "chunks_added": chunks_added_total,
                },
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("inbound/readwise failed")
            raise HTTPException(status_code=500, detail=str(exc))

    return router

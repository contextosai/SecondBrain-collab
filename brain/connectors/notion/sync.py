"""Notion sync engine — pull-index, project-writeback, selective round-trip,
and append-only evidence modes.

This replaces the single-method NotionConnector.sync() with a richer
engine that uses NotionRESTClient (httpx) instead of the notion-client SDK
and adds content-hash change detection via NotionSyncStore.

NotionConnector in __init__.py is a thin backward-compat shim over this.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

from brain.connectors.notion.auth import NotionAuth
from brain.connectors.notion.client import NotionRESTClient
from brain.connectors.notion.mapper import page_to_ingest_item
from brain.connectors.notion.markdown import blocks_to_markdown, markdown_to_blocks
from brain.connectors.notion.models import IngestItem
from brain.connectors.notion.policy import NotionSyncPolicy
from brain.connectors.notion.store import NotionSyncStore
from brain.connectors.state import ConnectorStateStore

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "notion"


class NotionSyncEngine:
    """Full sync engine for Notion → SecondBrain and SecondBrain → Notion flows.

    Supports four sync modes:

    - **pull-index**: incremental pull of modified pages into IngestItems
      (replicates legacy NotionConnector.sync() semantics exactly)
    - **project-writeback**: push a local document to a specific Notion page
    - **selective-round-trip**: pull specific pages by ID with change detection
    - **append-evidence**: append-only evidence blocks to a Notion page
    """

    def __init__(
        self,
        auth: NotionAuth,
        *,
        root_page_ids: list[str] | None = None,
        state_store: ConnectorStateStore | None = None,
        sync_store: NotionSyncStore | None = None,
        policy: NotionSyncPolicy | None = None,
    ):
        self._auth = auth
        self._root_page_ids = root_page_ids or []
        self._state_store = state_store
        self._sync_store = sync_store
        self._policy = policy or NotionSyncPolicy()
        self._rest = NotionRESTClient(auth)

    # ── Pull-index (primary ingest mode) ─────────────────────────────────────

    def pull_index(self) -> list[IngestItem]:
        """Incremental pull: fetch pages modified since the last cursor.

        Semantics are identical to the legacy NotionConnector.sync():
        - Uses ConnectorStateStore to persist the last_edited_time cursor
        - Sorts by descending last_edited_time, stops at already-seen pages
        - Converts each page to an IngestItem with markdown content
        - Updates the cursor after a successful run

        Also updates NotionSyncStore with content hashes when available.
        """
        items: list[IngestItem] = []
        last_cursor: str | None = None

        if self._state_store:
            last_cursor = self._state_store.get_cursor(CONNECTOR_NAME, "last_edited_time")

        has_more = True
        start_cursor: str | None = None
        newest_ts: str | None = None
        processed = 0

        while has_more and processed < self._policy.max_pages_per_sync:
            try:
                response = self._rest.search_all_pages(start_cursor=start_cursor)
            except Exception:
                logger.error("notion: search failed", exc_info=True)
                break

            for page in response.get("results", []):
                edited = page.get("last_edited_time", "")
                if last_cursor and edited <= last_cursor:
                    has_more = False
                    break

                page_id = str(page.get("id", ""))
                if not self._policy.is_page_allowed(page_id):
                    continue

                if newest_ts is None:
                    newest_ts = edited

                try:
                    blocks = self._rest.get_block_children(page_id)
                except Exception:
                    logger.warning(
                        "notion: failed to fetch blocks for page %s", page_id, exc_info=True
                    )
                    blocks = []

                md_content = blocks_to_markdown(blocks)
                item = page_to_ingest_item(page, md_content)
                items.append(item)

                if self._sync_store:
                    content_hash = NotionSyncStore.hash_content(md_content)
                    self._sync_store.upsert_record(page_id, edited, content_hash, sync_mode="pull")

                processed += 1
                if processed >= self._policy.max_pages_per_sync:
                    break

            has_more = has_more and bool(response.get("has_more"))
            start_cursor = response.get("next_cursor")

        if newest_ts and self._state_store:
            self._state_store.set_cursor(
                CONNECTOR_NAME,
                "last_edited_time",
                newest_ts,
                {"synced_count": len(items)},
            )

        logger.info("notion: pull_index complete — %d items", len(items))
        return items

    # ── Selective round-trip ──────────────────────────────────────────────────

    def selective_round_trip(self, page_ids: list[str]) -> list[IngestItem]:
        """Pull specific pages by ID, skipping pages whose content is unchanged.

        Uses NotionSyncStore content hashes for change detection.
        Falls back to always-fetch if no sync_store is configured.
        """
        items: list[IngestItem] = []
        for page_id in page_ids:
            if not self._policy.is_page_allowed(page_id):
                continue
            try:
                page = self._rest.get_page(page_id)
                edited = str(page.get("last_edited_time", ""))
                blocks = self._rest.get_block_children(page_id)
                md_content = blocks_to_markdown(blocks)
                content_hash = NotionSyncStore.hash_content(md_content)

                if self._sync_store and not self._sync_store.is_changed(
                    page_id, edited, content_hash
                ):
                    logger.debug("notion: page %s unchanged, skipping", page_id)
                    continue

                item = page_to_ingest_item(page, md_content)
                items.append(item)

                if self._sync_store:
                    self._sync_store.upsert_record(
                        page_id, edited, content_hash, sync_mode="round_trip"
                    )
            except Exception:
                logger.warning("notion: failed to fetch page %s", page_id, exc_info=True)

        logger.info("notion: selective_round_trip — %d items fetched", len(items))
        return items

    # ── Project writeback ─────────────────────────────────────────────────────

    def project_writeback(self, page_id: str, content_md: str) -> None:
        """Overwrite the content of a Notion page with local markdown.

        Requires policy.write_enabled = True.
        Converts markdown to blocks and appends to the page.
        """
        self._policy.assert_write_enabled()
        blocks = markdown_to_blocks(content_md)
        if not blocks:
            logger.warning("notion: project_writeback called with empty content")
            return
        self._rest.append_block_children(page_id, blocks)
        logger.info("notion: wrote %d blocks to page %s", len(blocks), page_id)

        if self._sync_store:
            try:
                page = self._rest.get_page(page_id)
                edited = str(page.get("last_edited_time", ""))
                self._sync_store.upsert_record(
                    page_id,
                    edited,
                    NotionSyncStore.hash_content(content_md),
                    sync_mode="project",
                )
            except Exception:
                logger.debug("notion: could not update store after writeback", exc_info=True)

    # ── Append-only evidence ──────────────────────────────────────────────────

    def append_evidence(self, page_id: str, evidence_md: str) -> None:
        """Append evidence blocks to a Notion page without overwriting existing content.

        Requires policy.write_enabled = True.
        """
        self._policy.assert_write_enabled()
        blocks = markdown_to_blocks(evidence_md)
        if not blocks:
            return
        self._rest.append_block_children(page_id, blocks)
        logger.info("notion: appended %d evidence blocks to page %s", len(blocks), page_id)

    # ── Vault write (unchanged from legacy) ──────────────────────────────────

    def write_items_to_vault(self, items: list[IngestItem], vault_path: Path) -> list[Path]:
        """Write IngestItems as Markdown files into the vault for ingest.

        Body-for-body identical to the original NotionConnector.write_items_to_vault().
        """
        output_dir = Path(vault_path) / "00_inbox" / "notion"
        output_dir.mkdir(parents=True, exist_ok=True)
        paths: list[Path] = []

        for item in items:
            safe_name = "".join(c if c.isalnum() or c in " -_" else "_" for c in item.title)
            safe_name = safe_name.strip()[:80] or item.source_id.replace(":", "_")
            uid = uuid.uuid4().hex[:8]
            out_path = output_dir / f"{safe_name}_{uid}.md"

            fm_data = {
                "title": item.title,
                "source": item.source_url,
                "connector": CONNECTOR_NAME,
                "synced_at": datetime.now(timezone.utc).isoformat(),
            }
            frontmatter = (
                f"---\n{yaml.dump(fm_data, allow_unicode=True, default_flow_style=False)}---\n\n"
            )
            out_path.write_text(frontmatter + item.content, encoding="utf-8")
            paths.append(out_path)

        return paths

"""Lightweight Notion webhook receiver.

Notion integration webhooks:
- Signal that something changed; do NOT include the changed content
- Delivery is typically within ~1 minute
- POST body contains entity type, page/database IDs, workspace ID
- Signature validation via HMAC-SHA256 (X-Notion-Signature header)

Flow:
  Notion fires POST → _wsgi_app validates signature → enqueues event
  → worker thread dequeues → fetches fresh content → computes diff
  → updates NotionSyncStore → calls on_change callback

See: https://developers.notion.com/reference/webhooks
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import queue
import threading
from typing import Any, Callable
from wsgiref.simple_server import WSGIServer, make_server

from brain.connectors.notion.client import NotionRESTClient
from brain.connectors.notion.markdown import blocks_to_markdown
from brain.connectors.notion.store import NotionSyncStore

logger = logging.getLogger(__name__)

OnChangeFn = Callable[[str, dict[str, Any]], None]


class NotionWebhookServer:
    """WSGI webhook receiver for Notion change events.

    Endpoints:
        POST /webhook  — receives Notion webhook POST

    Authentication: validates X-Notion-Signature header against the
    configured signing_secret using HMAC-SHA256.

    Thread model:
        - Main thread: WSGI server (handles HTTP, validates, enqueues)
        - Worker thread: dequeues events, fetches content, calls on_change

    Usage::

        server = NotionWebhookServer(
            signing_secret="your-secret",
            rest_client=rest_client,
            sync_store=sync_store,
            on_change=lambda page_id, data: print(page_id, data),
        )
        server.start(host="127.0.0.1", port=8765)
        # ... later ...
        server.stop()
    """

    _WEBHOOK_PATH = "/webhook"

    def __init__(
        self,
        signing_secret: str,
        rest_client: NotionRESTClient,
        sync_store: NotionSyncStore,
        *,
        on_change: OnChangeFn | None = None,
    ):
        self._secret = signing_secret
        self._client = rest_client
        self._store = sync_store
        self._on_change = on_change
        self._event_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=500)
        self._server: WSGIServer | None = None
        self._worker_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    # ── Public API ────────────────────────────────────────────────────────────

    def start(self, host: str = "127.0.0.1", port: int = 8765) -> None:
        """Start the WSGI server and background worker thread."""
        self._stop_event.clear()
        self._server = make_server(host, port, self._wsgi_app)
        self._worker_thread = threading.Thread(
            target=self._worker, daemon=True, name="notion-webhook-worker"
        )
        self._worker_thread.start()
        logger.info("notion: webhook server listening on %s:%d", host, port)
        try:
            self._server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        """Stop the server and worker thread gracefully."""
        self._stop_event.set()
        if self._server:
            self._server.shutdown()
            self._server = None
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=5.0)
        logger.info("notion: webhook server stopped")

    # ── WSGI application ──────────────────────────────────────────────────────

    def _wsgi_app(self, environ: Any, start_response: Any) -> list[bytes]:
        method = environ.get("REQUEST_METHOD", "GET")
        path = environ.get("PATH_INFO", "/")

        if method != "POST" or path != self._WEBHOOK_PATH:
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"not found"]

        try:
            length = int(environ.get("CONTENT_LENGTH", 0) or 0)
            body = environ["wsgi.input"].read(length) if length > 0 else b""
        except Exception:
            start_response("400 Bad Request", [("Content-Type", "text/plain")])
            return [b"bad request"]

        sig_header = environ.get("HTTP_X_NOTION_SIGNATURE", "")
        if self._secret and not self._verify_signature(body, sig_header):
            logger.warning("notion: webhook signature mismatch")
            start_response("401 Unauthorized", [("Content-Type", "text/plain")])
            return [b"unauthorized"]

        try:
            event = json.loads(body.decode("utf-8")) if body else {}
        except json.JSONDecodeError:
            start_response("400 Bad Request", [("Content-Type", "text/plain")])
            return [b"invalid json"]

        try:
            self._event_queue.put_nowait(event)
        except queue.Full:
            logger.warning("notion: webhook event queue full, dropping event")

        start_response("200 OK", [("Content-Type", "application/json")])
        return [b'{"ok":true}']

    # ── Signature validation ──────────────────────────────────────────────────

    def _verify_signature(self, body: bytes, signature_header: str) -> bool:
        """Validate X-Notion-Signature using HMAC-SHA256."""
        expected = (
            "sha256=" + hmac.new(self._secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        )
        return hmac.compare_digest(expected, signature_header)

    # ── Worker thread ─────────────────────────────────────────────────────────

    def _worker(self) -> None:
        """Process enqueued webhook events."""
        while not self._stop_event.is_set():
            try:
                event = self._event_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                self._process_event(event)
            except Exception:
                logger.error("notion: error processing webhook event", exc_info=True)
            finally:
                self._event_queue.task_done()

    def _process_event(self, event: dict[str, Any]) -> None:
        """Fetch fresh content after a change event and update the store."""
        entity = event.get("entity") or {}
        page_id = str(entity.get("id", ""))
        entity_type = str(entity.get("type", ""))

        if not page_id:
            logger.debug("notion: webhook event missing entity.id, skipping")
            return

        logger.debug("notion: processing webhook event type=%s page=%s", entity_type, page_id)

        try:
            page = self._client.get_page(page_id)
            last_edited = str(page.get("last_edited_time", ""))
            blocks = self._client.get_block_children(page_id)
            md = blocks_to_markdown(blocks)
            content_hash = NotionSyncStore.hash_content(md)

            changed = self._store.is_changed(page_id, last_edited, content_hash)
            if changed:
                self._store.upsert_record(page_id, last_edited, content_hash, sync_mode="pull")
                if self._on_change:
                    self._on_change(page_id, {"page": page, "markdown": md, "event": event})
        except Exception:
            logger.warning(
                "notion: failed to process webhook event for page %s", page_id, exc_info=True
            )

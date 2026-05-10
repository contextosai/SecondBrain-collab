"""Tests for brain.connectors.notion.webhook_server — NotionWebhookServer."""

from __future__ import annotations

import hashlib
import hmac
import json
from io import BytesIO
from unittest.mock import MagicMock


from brain.connectors.notion.webhook_server import NotionWebhookServer
from brain.connectors.notion.store import NotionSyncStore


def _make_server(
    secret: str = "test-secret",
    on_change=None,
    tmp_path=None,
) -> NotionWebhookServer:
    rest = MagicMock()
    rest.get_page.return_value = {"id": "page-1", "last_edited_time": "2026-03-01Z"}
    rest.get_block_children.return_value = []
    store = NotionSyncStore(tmp_path / "sync.db") if tmp_path else MagicMock()
    return NotionWebhookServer(
        signing_secret=secret,
        rest_client=rest,
        sync_store=store,
        on_change=on_change,
    )


def _make_environ(
    body: bytes,
    path: str = "/webhook",
    method: str = "POST",
    signature: str = "",
) -> dict:
    return {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": BytesIO(body),
        "HTTP_X_NOTION_SIGNATURE": signature,
    }


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class TestSignatureValidation:
    def test_valid_signature(self):
        server = _make_server()
        body = b'{"entity": {"id": "p1", "type": "page"}}'
        sig = _sign("test-secret", body)
        assert server._verify_signature(body, sig)

    def test_invalid_signature(self):
        server = _make_server()
        body = b'{"entity": {"id": "p1"}}'
        assert not server._verify_signature(body, "sha256=badhash")

    def test_wrong_secret(self):
        server = _make_server(secret="correct-secret")
        body = b'{"entity": {"id": "p1"}}'
        wrong_sig = _sign("wrong-secret", body)
        assert not server._verify_signature(body, wrong_sig)

    def test_empty_body(self):
        server = _make_server()
        sig = _sign("test-secret", b"")
        assert server._verify_signature(b"", sig)


class TestWsgiApp:
    def _call(self, server, environ):
        responses = []

        def start_response(status, headers):
            responses.append(status)

        body = server._wsgi_app(environ, start_response)
        return responses[0] if responses else None, body

    def test_valid_request_returns_200(self, tmp_path):
        server = _make_server(tmp_path=tmp_path)
        body = b'{"entity": {"id": "p1", "type": "page"}}'
        sig = _sign("test-secret", body)
        environ = _make_environ(body, signature=sig)
        status, _ = self._call(server, environ)
        assert status.startswith("200")

    def test_wrong_path_returns_404(self, tmp_path):
        server = _make_server(tmp_path=tmp_path)
        environ = _make_environ(b"{}", path="/other")
        status, _ = self._call(server, environ)
        assert status.startswith("404")

    def test_get_method_returns_404(self, tmp_path):
        server = _make_server(tmp_path=tmp_path)
        environ = _make_environ(b"{}", method="GET")
        status, _ = self._call(server, environ)
        assert status.startswith("404")

    def test_invalid_signature_returns_401(self, tmp_path):
        server = _make_server(tmp_path=tmp_path)
        body = b'{"entity": {"id": "p1"}}'
        environ = _make_environ(body, signature="sha256=bad")
        status, _ = self._call(server, environ)
        assert status.startswith("401")

    def test_invalid_json_returns_400(self, tmp_path):
        server = _make_server(tmp_path=tmp_path)
        body = b"not json"
        sig = _sign("test-secret", body)
        environ = _make_environ(body, signature=sig)
        status, _ = self._call(server, environ)
        assert status.startswith("400")

    def test_event_enqueued(self, tmp_path):
        server = _make_server(tmp_path=tmp_path)
        body = json.dumps({"entity": {"id": "p1", "type": "page"}}).encode()
        sig = _sign("test-secret", body)
        environ = _make_environ(body, signature=sig)
        start_calls = []
        server._wsgi_app(environ, lambda s, h: start_calls.append(s))
        assert server._event_queue.qsize() == 1

    def test_empty_secret_skips_validation(self, tmp_path):
        server = _make_server(secret="", tmp_path=tmp_path)
        body = b'{"entity": {"id": "p1"}}'
        environ = _make_environ(body, signature="wrong-sig")
        responses = []
        server._wsgi_app(environ, lambda s, h: responses.append(s))
        assert responses[0].startswith("200")


class TestProcessEvent:
    def test_calls_on_change_when_changed(self, tmp_path):
        on_change = MagicMock()
        server = _make_server(on_change=on_change, tmp_path=tmp_path)
        event = {"entity": {"id": "page-1", "type": "page"}}
        server._process_event(event)
        on_change.assert_called_once()
        call_args = on_change.call_args[0]
        assert call_args[0] == "page-1"

    def test_skips_event_without_entity_id(self, tmp_path):
        on_change = MagicMock()
        server = _make_server(on_change=on_change, tmp_path=tmp_path)
        server._process_event({"entity": {}})
        on_change.assert_not_called()

    def test_rest_error_does_not_crash(self, tmp_path):
        server = _make_server(tmp_path=tmp_path)
        server._rest_client = MagicMock()
        server._rest_client.get_page.side_effect = RuntimeError("network error")
        # Should not raise
        server._process_event({"entity": {"id": "p1", "type": "page"}})

"""brain/channels/capture.py — #capture interception helpers."""

from __future__ import annotations

from brain.channels.capture import (
    extract_capture_payload,
    forward_to_inbound,
    is_capture_message,
)


def test_is_capture_message_recognises_tag():
    assert is_capture_message("hello #capture random thought")
    assert is_capture_message("#CAPTURE shouting also works")
    assert is_capture_message("note about platform readiness #capture")


def test_is_capture_message_rejects_slash_commands_and_blanks():
    assert not is_capture_message("")
    assert not is_capture_message("/ask question with #capture mention")
    assert not is_capture_message("just a normal message")


def test_extract_capture_payload_strips_tag_and_builds_filename():
    payload = extract_capture_payload(
        "platform readiness review #capture",
        source="telegram",
        chat_id="42",
        message_id="7",
    )
    assert payload["filename"] == "telegram-42-7.md"
    assert payload["source"] == "telegram"
    assert "#capture" not in payload["text"].lower()
    assert "platform readiness review" in payload["text"]


def test_extract_capture_payload_handles_only_tag():
    payload = extract_capture_payload(
        "#capture",
        source="telegram",
        chat_id="1",
        message_id="2",
    )
    assert payload["text"] == "(empty capture)"


def test_forward_to_inbound_uses_injected_transport():
    captured: dict = {}

    def fake_transport(*, url, headers, json):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return {"ok": True, "data": {"chunks_added": 3}}

    payload = {"text": "hello", "source": "telegram", "filename": "t-1-1.md"}
    out = forward_to_inbound(
        payload,
        base_url="http://example.test",
        token="secret",
        transport=fake_transport,
    )
    assert out == {"ok": True, "data": {"chunks_added": 3}}
    assert captured["url"] == "http://example.test/inbound/ingest"
    assert captured["headers"]["Authorization"] == "Bearer secret"
    assert captured["json"] == payload

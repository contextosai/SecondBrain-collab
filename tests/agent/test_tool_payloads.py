from __future__ import annotations

import json

from brain.agent.tool_payloads import model_facing_tool_output


def test_calendar_events_payload_is_bounded_for_model() -> None:
    events = [
        {
            "event_id": f"evt_{i}",
            "stable_ref": f"cal/evt_{i}",
            "title": f"Calendar item {i}",
            "start_at": "2026-05-22T09:00:00+05:30",
            "end_at": "2026-05-22T09:30:00+05:30",
            "notes": "agenda " * 1000,
            "attendees": [
                {
                    "person": {
                        "display_name": f"Person {j}",
                        "email": f"person{j}@example.com",
                    },
                    "status": "accepted",
                }
                for j in range(20)
            ],
            "all_day": False,
            "source_mode": "native",
        }
        for i in range(80)
    ]

    payload = model_facing_tool_output(
        "apple_calendar_events",
        {"provider": "native", "events": events},
    )

    assert payload["_model_payload"] == "compacted"
    assert payload["event_count"] == 80
    assert payload["events"][0]["title"] == "Calendar item 0"
    assert payload["events"][-1] == {"omitted_events": 65}
    assert "notes" not in payload["events"][0]
    assert len(json.dumps(payload, ensure_ascii=True)) < 12_000


def test_calendar_next_payload_keeps_top_level_event_fields() -> None:
    payload = model_facing_tool_output(
        "apple_calendar_next",
        {
            "event_id": "evt_1",
            "stable_ref": "cal/evt_1",
            "title": "Architecture sync",
            "start_at": "2026-05-22T10:00:00+05:30",
            "end_at": "2026-05-22T10:30:00+05:30",
            "notes": "agenda " * 1000,
            "attendees": [
                {"person": {"email": "pm@example.com"}, "status": "accepted"},
                {"person": {"email": "eng@example.com"}, "status": "accepted"},
                {"person": {"email": "extra@example.com"}, "status": "accepted"},
            ],
            "source_mode": "native",
        },
    )

    assert payload["title"] == "Architecture sync"
    assert payload["attendee_count"] == 3
    assert payload["omitted_attendees"] == 1
    assert "notes" not in payload
    assert payload["notes_preview"].startswith("agenda")


# ─── opt-in content-aware tool-output compression ──────────────────────────


def test_compression_disabled_by_default(monkeypatch) -> None:
    from brain.agent.tool_payloads import (
        build_compressed_tool_output,
        tool_output_compression_enabled,
    )

    monkeypatch.delenv("SB_COMPRESS_TOOL_OUTPUT", raising=False)
    assert tool_output_compression_enabled() is False
    # With the flag off, the helper never compresses — caller keeps its
    # existing artifact-reference behavior.
    big = json.dumps([{"id": i, "status": "ok"} for i in range(500)])
    assert build_compressed_tool_output(big, artifact_id="a1", max_inline_chars=100) is None


def test_compression_enabled_produces_reversible_digest(monkeypatch) -> None:
    from brain.agent.tool_payloads import build_compressed_tool_output
    from brain.kernel.compression import retrieve_original

    monkeypatch.setenv("SB_COMPRESS_TOOL_OUTPUT", "1")
    big = json.dumps([{"id": i, "status": "ok"} for i in range(500)])
    digest = build_compressed_tool_output(big, artifact_id="art-123", max_inline_chars=12_000)
    assert digest is not None
    assert digest["_compressed_tool_output"] is True
    assert digest["artifact_id"] == "art-123"
    assert digest["tokens_after"] < digest["tokens_before"]
    # Reversible: the embedded restore hash resolves to the full original.
    assert retrieve_original(digest["restore_hash"]) == big


def test_compression_returns_none_when_no_win(monkeypatch) -> None:
    from brain.agent.tool_payloads import build_compressed_tool_output

    monkeypatch.setenv("SB_COMPRESS_TOOL_OUTPUT", "1")
    # Incompressible/short content can't beat the inline budget → None, so the
    # caller falls back to its artifact path.
    assert build_compressed_tool_output("short", artifact_id=None, max_inline_chars=12_000) is None

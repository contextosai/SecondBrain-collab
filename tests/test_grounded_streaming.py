"""Tests for the streaming /v1/grounded/answer/stream SSE route + plugin."""

from __future__ import annotations
import pytest

import json
import re
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from brain.grounded.harness.trajectory import (
    Citation,
    RetrievalEvent,
    StepKind,
    Trajectory,
)
from brain.grounded.plugins.streaming import StreamingPlugin, is_done_sentinel
from brain.serve import create_serve_app

pytestmark = [pytest.mark.integration]


_TOKEN = "stream-test-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


# ── StreamingPlugin in isolation ───────────────────────────────────────────


class TestStreamingPlugin:
    def test_on_start_emits_run_started_event(self):
        plugin = StreamingPlugin()
        traj = Trajectory(prompt="hello world")
        plugin.on_start(traj)

        item = plugin.events.get_nowait()
        assert item["type"] == "run_started"
        assert item["data"]["prompt"] == "hello world"
        assert item["data"]["trajectory_id"].startswith("traj_")

    def test_after_step_emits_step_event_with_retrieval_payload(self):
        plugin = StreamingPlugin()
        traj = Trajectory(prompt="q")
        step = traj.add_step(
            StepKind.RETRIEVE,
            retrieval=RetrievalEvent(
                query="q",
                chunk_ids=["c1", "c2"],
                scores=[0.9, 0.7],
                source_paths=["/v/a.md", "/v/b.md"],
            ),
        )
        plugin.after_step(traj, step)

        item = plugin.events.get_nowait()
        assert item["type"] == "step"
        data = item["data"]
        assert data["kind"] == "retrieve"
        assert data["retrieval"]["chunk_count"] == 2
        assert data["retrieval"]["chunk_ids"] == ["c1", "c2"]
        assert data["retrieval"]["scores"] == [0.9, 0.7]
        assert data["retrieval"]["source_paths"] == ["/v/a.md", "/v/b.md"]

    def test_on_finish_emits_run_complete_with_citations_and_marks_done(self):
        plugin = StreamingPlugin()
        traj = Trajectory(prompt="q")
        traj.citations = [
            Citation(
                chunk_id="/v/x.md#abc1234567890def",
                source_path="/v/x.md",
                score=0.85,
            )
        ]
        traj.metadata["citation_gate"] = {"passed": True, "reason": "ok"}
        traj.finalize("the answer", reason="completed")
        plugin.on_finish(traj)

        # Find the run_complete event (skip any other events)
        completed = None
        sentinel_seen = False
        while not plugin.events.empty():
            item = plugin.events.get_nowait()
            if is_done_sentinel(item):
                sentinel_seen = True
                continue
            if item.get("type") == "run_complete":
                completed = item
        assert completed is not None
        cit = completed["data"]["citations"][0]
        assert cit["chunk_hash"] == "abc1234567890def"
        assert cit["source_path"] == "/v/x.md"
        assert completed["data"]["final_answer"] == "the answer"
        assert completed["data"]["citation_gate"]["passed"] is True
        assert sentinel_seen

    def test_emit_error_records_error_event_and_marks_done(self):
        plugin = StreamingPlugin()
        plugin.emit_error(RuntimeError("simulated"))

        item = plugin.events.get_nowait()
        assert item["type"] == "error"
        assert item["data"]["error_type"] == "RuntimeError"
        assert "simulated" in item["data"]["message"]

        next_item = plugin.events.get_nowait()
        assert is_done_sentinel(next_item)


# ── Route SSE smoke tests ──────────────────────────────────────────────────


def _client(test_env):
    _ = test_env
    return TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))


_EVENT_PATTERN = re.compile(r"event: (\S+)\ndata: (.+?)\n\n", re.DOTALL)


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    """Parse the test client's SSE body into [(event_type, data), …]."""
    out: list[tuple[str, dict]] = []
    for match in _EVENT_PATTERN.finditer(body):
        event_type = match.group(1)
        try:
            data = json.loads(match.group(2))
        except json.JSONDecodeError:
            data = {"_raw": match.group(2)}
        out.append((event_type, data))
    return out


def test_stream_unauthenticated_rejected(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/grounded/answer/stream", json={"question": "q", "top_k": 3}
    )
    assert r.status_code == 401


def test_stream_emits_run_started_and_run_complete(test_env):
    """Smoke: hit the route, drain the SSE body, verify the run_started
    and run_complete events both fire and frame the trajectory."""
    client = _client(test_env)
    r = client.post(
        "/v1/grounded/answer/stream",
        json={"question": "what is secondbrain", "top_k": 3},
        headers=_AUTH,
    )
    assert r.status_code == 200
    assert "text/event-stream" in r.headers.get("content-type", "")

    events = _parse_sse(r.text)
    types = [t for t, _ in events]
    assert "run_started" in types
    assert "run_complete" in types

    # run_started must come first
    assert types.index("run_started") < types.index("run_complete")

    # run_complete carries the same shape as the non-streaming response
    complete = next(d for t, d in events if t == "run_complete")
    assert "trajectory_id" in complete
    assert complete["trajectory_id"].startswith("traj_")
    assert "citations" in complete
    assert "citation_gate" in complete


def test_stream_response_headers_disable_buffering(test_env):
    """The SSE response must declare itself live: no caching, no nginx
    buffering, no chunk batching beyond what's necessary."""
    client = _client(test_env)
    r = client.post(
        "/v1/grounded/answer/stream",
        json={"question": "q", "top_k": 1},
        headers=_AUTH,
    )
    assert r.headers.get("cache-control") == "no-cache"
    assert r.headers.get("x-accel-buffering") == "no"


def test_stream_emits_at_least_one_step_event(test_env):
    """Every grounded run produces at least a THINK and a RETRIEVE step.
    Confirm at least one ``step`` event lands between run_started and
    run_complete."""
    client = _client(test_env)
    r = client.post(
        "/v1/grounded/answer/stream",
        json={"question": "what is secondbrain", "top_k": 3},
        headers=_AUTH,
    )
    events = _parse_sse(r.text)
    types = [t for t, _ in events]
    step_count = types.count("step")
    assert step_count >= 1, f"expected at least one step event, got {types}"

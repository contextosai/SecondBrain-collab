"""Tests for the in-process WS hub used by serve-ui realtime push."""

from __future__ import annotations

import asyncio
import threading

import pytest

from brain.serve.ws_hub import EventType, HubEvent, WSHub


def _drain(queue: asyncio.Queue, *, timeout: float = 0.1):
    """Pull whatever's queued without blocking longer than ``timeout``."""
    out = []
    loop = asyncio.new_event_loop()
    try:
        while True:
            try:
                item = loop.run_until_complete(asyncio.wait_for(queue.get(), timeout))
            except asyncio.TimeoutError:
                break
            out.append(item)
    finally:
        loop.close()
    return out


class TestSubscribe:
    @pytest.mark.asyncio
    async def test_subscribe_delivers_welcome(self):
        hub = WSHub()
        hub.start(asyncio.get_running_loop())
        try:
            sub = hub.subscribe()
            event = await asyncio.wait_for(sub.queue.get(), timeout=0.5)
            assert isinstance(event, HubEvent)
            assert event.event_type == EventType.HUB_WELCOME
            assert event.payload["sid"] == sub.sid
        finally:
            await hub.stop()

    @pytest.mark.asyncio
    async def test_unsubscribe_drops_subscriber(self):
        hub = WSHub()
        hub.start(asyncio.get_running_loop())
        try:
            sub = hub.subscribe()
            assert hub.subscriber_count() == 1
            hub.unsubscribe(sub.sid)
            assert hub.subscriber_count() == 0
        finally:
            await hub.stop()

    @pytest.mark.asyncio
    async def test_subscriber_count_tracks_subs(self):
        hub = WSHub()
        hub.start(asyncio.get_running_loop())
        try:
            assert hub.subscriber_count() == 0
            a = hub.subscribe()
            b = hub.subscribe()
            assert hub.subscriber_count() == 2
            hub.unsubscribe(a.sid)
            assert hub.subscriber_count() == 1
            hub.unsubscribe(b.sid)
            assert hub.subscriber_count() == 0
        finally:
            await hub.stop()


class TestEmit:
    @pytest.mark.asyncio
    async def test_emit_async_delivers_to_all(self):
        hub = WSHub()
        hub.start(asyncio.get_running_loop())
        try:
            a = hub.subscribe()
            b = hub.subscribe()
            # Drain welcome frames
            await asyncio.wait_for(a.queue.get(), 0.5)
            await asyncio.wait_for(b.queue.get(), 0.5)
            await hub.emit_async("test.event", {"x": 1})
            ea = await asyncio.wait_for(a.queue.get(), 0.5)
            eb = await asyncio.wait_for(b.queue.get(), 0.5)
            assert ea.event_type == "test.event"
            assert eb.event_type == "test.event"
            assert ea.payload == {"x": 1}
        finally:
            await hub.stop()

    @pytest.mark.asyncio
    async def test_filter_drops_unmatched_event_types(self):
        hub = WSHub()
        hub.start(asyncio.get_running_loop())
        try:
            sub = hub.subscribe(event_types=["only.this"])
            await asyncio.wait_for(sub.queue.get(), 0.5)  # welcome
            await hub.emit_async("ignored.event", {})
            await hub.emit_async("only.this", {"hit": True})
            event = await asyncio.wait_for(sub.queue.get(), 0.5)
            assert event.event_type == "only.this"
            # Make sure nothing else is queued
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(sub.queue.get(), 0.05)
        finally:
            await hub.stop()

    @pytest.mark.asyncio
    async def test_emit_from_other_thread_works(self):
        hub = WSHub()
        loop = asyncio.get_running_loop()
        hub.start(loop)
        try:
            sub = hub.subscribe()
            await asyncio.wait_for(sub.queue.get(), 0.5)  # welcome

            def emitter():
                hub.emit("from.thread", {"thread_id": threading.get_ident()})

            t = threading.Thread(target=emitter)
            t.start()
            t.join()
            event = await asyncio.wait_for(sub.queue.get(), 0.5)
            assert event.event_type == "from.thread"
        finally:
            await hub.stop()

    def test_emit_when_not_started_is_silent(self):
        hub = WSHub()
        # Should not raise
        hub.emit("noop", {"x": 1})


class TestQueueOverflow:
    @pytest.mark.asyncio
    async def test_overflow_drops_oldest(self):
        hub = WSHub(queue_max=2)
        hub.start(asyncio.get_running_loop())
        try:
            sub = hub.subscribe()
            # Welcome event takes one slot. Filling adds 2 more → overflow.
            await hub.emit_async("a", {})
            await hub.emit_async("b", {})
            await hub.emit_async("c", {})
            # Read up to 4 quickly, expecting the newest survived.
            received = []
            for _ in range(3):
                try:
                    event = await asyncio.wait_for(sub.queue.get(), 0.05)
                    received.append(event.event_type)
                except asyncio.TimeoutError:
                    break
            # Newest 'c' must be present; 'a' (or welcome) was dropped first.
            assert "c" in received
        finally:
            await hub.stop()


class TestHubEvent:
    def test_to_dict_roundtrips(self):
        event = HubEvent(event_type="x", payload={"k": 1})
        d = event.to_dict()
        assert d["event_type"] == "x"
        assert d["payload"] == {"k": 1}
        assert "event_id" in d
        assert "timestamp" in d

    def test_to_json_is_parseable(self):
        import json

        event = HubEvent(event_type="x", payload={"k": [1, 2]})
        loaded = json.loads(event.to_json())
        assert loaded["event_type"] == "x"
        assert loaded["payload"]["k"] == [1, 2]

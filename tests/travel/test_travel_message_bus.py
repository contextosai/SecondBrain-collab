"""Tests for AgentMessageBus — inter-agent publish/subscribe."""

from __future__ import annotations

import threading


from brain.travel.message_bus import AgentMessageBus, AgentMessage


class TestAgentMessageBus:
    def test_publish_and_latest(self):
        bus = AgentMessageBus()
        bus.publish("flight_researcher", {"flights": [{"airline": "IndiGo"}]})
        latest = bus.latest("flight_researcher")
        assert latest is not None
        assert latest["flights"][0]["airline"] == "IndiGo"

    def test_latest_returns_none_for_unknown_topic(self):
        bus = AgentMessageBus()
        assert bus.latest("nonexistent_agent") is None

    def test_history_returns_all_messages_in_order(self):
        bus = AgentMessageBus()
        bus.publish("hotel_researcher", {"hotels": [{"name": "A"}]})
        bus.publish("hotel_researcher", {"hotels": [{"name": "B"}]})
        h = bus.history("hotel_researcher")
        assert len(h) == 2
        assert h[0].payload["hotels"][0]["name"] == "A"
        assert h[1].payload["hotels"][0]["name"] == "B"

    def test_latest_returns_most_recent(self):
        bus = AgentMessageBus()
        bus.publish("agent", {"v": 1})
        bus.publish("agent", {"v": 2})
        assert bus.latest("agent") == {"v": 2}

    def test_subscribe_callback_called_on_publish(self):
        bus = AgentMessageBus()
        received: list[AgentMessage] = []
        bus.subscribe("flight_researcher", received.append)
        bus.publish("flight_researcher", {"flights": []})
        assert len(received) == 1
        assert received[0].agent_name == "flight_researcher"

    def test_unsubscribe_stops_callback(self):
        bus = AgentMessageBus()
        received: list[AgentMessage] = []
        bus.subscribe("agent", received.append)
        bus.unsubscribe("agent", received.append)
        bus.publish("agent", {"data": "x"})
        assert len(received) == 0

    def test_custom_topic(self):
        bus = AgentMessageBus()
        bus.publish("flight_researcher", {"flights": []}, topic="flight_leg0")
        assert bus.latest("flight_leg0") is not None
        assert bus.latest("flight_researcher") is None  # published to custom topic

    def test_snapshot_mirrors_prior_results_shape(self):
        bus = AgentMessageBus()
        bus.publish("flight_researcher", {"flights": [1, 2]})
        bus.publish("hotel_researcher", {"hotels": [3]})
        snap = bus.snapshot()
        assert "flight_researcher" in snap
        assert "hotel_researcher" in snap
        assert snap["flight_researcher"]["flights"] == [1, 2]

    def test_all_topics(self):
        bus = AgentMessageBus()
        bus.publish("a", {})
        bus.publish("b", {})
        topics = bus.all_topics()
        assert set(topics) == {"a", "b"}

    def test_clear_resets_bus(self):
        bus = AgentMessageBus()
        bus.publish("agent", {"x": 1})
        bus.clear()
        assert bus.latest("agent") is None
        assert bus.all_topics() == []

    def test_thread_safe_concurrent_publish(self):
        bus = AgentMessageBus()
        _results: list = []
        errors: list = []

        def publisher(name: str) -> None:
            try:
                for i in range(10):
                    bus.publish(name, {"i": i})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=publisher, args=(f"agent_{j}",)) for j in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        for j in range(4):
            h = bus.history(f"agent_{j}")
            assert len(h) == 10

    def test_message_has_timestamp(self):
        bus = AgentMessageBus()
        msg = bus.publish("agent", {"k": "v"})
        assert isinstance(msg, AgentMessage)
        assert msg.timestamp  # non-empty ISO timestamp

    def test_to_dict(self):
        bus = AgentMessageBus()
        msg = bus.publish("agent", {"x": 1})
        d = msg.to_dict()
        assert d["agent_name"] == "agent"
        assert d["payload"] == {"x": 1}
        assert "timestamp" in d

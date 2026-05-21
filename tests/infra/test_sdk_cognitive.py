"""SDK cognitive facade tests."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from brain.sdk import (
    CognitiveClient,
    CognitiveConfig,
    CognitiveHealth,
    CognitiveLayerState,
    CognitiveLayerSummary,
    CognitiveRunRequest,
    CognitiveRunResult,
    CognitiveSnapshot,
    CognitiveStackState,
    CognitiveTrace,
    SecondBrain,
)
from brain.sdk.compat.registry import SchemaVersionRegistry

pytestmark = [pytest.mark.slow]

EXPECTED_COGNITIVE_LAYER_IDS = [
    "prana",
    "indriya",
    "dhyana",
    "manas",
    "ahamkara",
    "sankalpa",
    "buddhi",
    "viveka",
    "sabha",
    "karma",
    "chitta",
    "atman",
    "bhava_monitor",
]


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        import json

        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._body


def test_cognitive_client_runs_local_loop_and_returns_trace(tmp_path) -> None:
    client = CognitiveClient.local(
        db_path=tmp_path / "antahkarana.db",
        config=CognitiveConfig(enabled=False),
    )

    health = client.health()
    assert isinstance(health, CognitiveHealth)
    assert health.enabled is False
    assert health.registered_layers == []

    result = client.process(
        CognitiveRunRequest(
            query="What should I focus on?",
            trace_id="sdk-cognitive-trace",
        )
    )

    assert isinstance(result, CognitiveRunResult)
    assert result.trace_id == "sdk-cognitive-trace"
    assert result.impression_count >= 1
    assert result.trace

    trace = client.trace("sdk-cognitive-trace")
    assert isinstance(trace, CognitiveTrace)
    assert trace.rows

    snapshot = client.snapshot()
    assert isinstance(snapshot, CognitiveSnapshot)
    assert snapshot.recent_traces[0]["trace_id"] == "sdk-cognitive-trace"

    layers = client.layers()
    assert all(isinstance(layer, CognitiveLayerSummary) for layer in layers)
    assert [layer.layer_id for layer in layers] == EXPECTED_COGNITIVE_LAYER_IDS
    assert not any(layer.registered for layer in layers)
    by_id = {layer.layer_id: layer for layer in layers}
    assert by_id["dhyana"].display_name == "Dharana/Dhyana"
    assert by_id["dhyana"].source_status == "focus_discipline"
    assert by_id["atman"].display_name == "Witness/Sakshi"
    assert by_id["atman"].source_status == "witness_style_audit_surface"

    for layer_id in EXPECTED_COGNITIVE_LAYER_IDS:
        layer = client.layer_state(layer_id)
        assert isinstance(layer, CognitiveLayerState)
        assert layer.layer_id == layer_id
        assert layer.display_name
        assert isinstance(layer.state, dict)
        assert isinstance(layer.recent_impulses, list)
        assert isinstance(layer.recent_impressions, list)

    assert client.layer_state("functional-state").layer_id == "bhava_monitor"
    assert client.layer_state("dharana").layer_id == "dhyana"
    assert client.layer_state("witness").layer_id == "atman"
    assert client.layer_state("chitta").state["stats"]["total_memories"] >= 0

    stack_state = client.stack_state(limit=3)
    assert isinstance(stack_state, CognitiveStackState)
    assert [layer.layer_id for layer in stack_state.layers] == EXPECTED_COGNITIVE_LAYER_IDS
    assert set(stack_state.layer_states) == set(EXPECTED_COGNITIVE_LAYER_IDS)
    assert "chitta" in stack_state.layer_states
    assert stack_state.layer_states["chitta"].state["stats"]["total_memories"] >= 0


def test_cognitive_client_http_mode_uses_sdk_routes(monkeypatch) -> None:
    calls: list[tuple[str, str, dict[str, list[str]]]] = []

    def fake_urlopen(request, timeout):  # noqa: ANN001
        parsed = urlparse(request.full_url)
        calls.append((request.get_method(), parsed.path, parse_qs(parsed.query)))
        if parsed.path == "/sdk/cognitive/health":
            return _FakeHTTPResponse(
                {"enabled": True, "registered_layers": ["manas"], "layer_health": {}}
            )
        if parsed.path == "/sdk/cognitive/snapshot":
            assert parse_qs(parsed.query) == {"trace_limit": ["3"]}
            return _FakeHTTPResponse(
                {
                    "health": {
                        "enabled": True,
                        "registered_layers": ["manas"],
                        "layer_health": {},
                    },
                    "recent_traces": [
                        {"trace_id": "http-trace", "impulse_count": 1, "last_seen_at": "now"}
                    ],
                }
            )
        if parsed.path == "/sdk/cognitive/layers":
            return _FakeHTTPResponse(
                {
                    "layers": [
                        {
                            "layer_id": "manas",
                            "registered": True,
                            "enabled": True,
                            "health": {"layer": "manas"},
                        }
                    ]
                }
            )
        if parsed.path == "/sdk/cognitive/layers/manas":
            assert parse_qs(parsed.query) == {"limit": ["4"]}
            return _FakeHTTPResponse(
                {
                    "layer_id": "manas",
                    "registered": True,
                    "enabled": True,
                    "health": {"layer": "manas"},
                    "state": {"salience_log": []},
                    "recent_impulses": [],
                    "recent_impressions": [],
                }
            )
        if parsed.path == "/sdk/cognitive/state":
            assert parse_qs(parsed.query) == {"limit": ["2"]}
            return _FakeHTTPResponse(
                {
                    "db_path": "/tmp/antahkarana.db",
                    "health": {"registered_layers": ["manas"]},
                    "layers": [
                        {
                            "layer_id": "manas",
                            "registered": True,
                            "enabled": True,
                            "health": {"layer": "manas"},
                        }
                    ],
                    "layer_states": {
                        "manas": {
                            "layer_id": "manas",
                            "registered": True,
                            "enabled": True,
                            "health": {"layer": "manas"},
                            "state": {},
                            "recent_impulses": [],
                            "recent_impressions": [],
                        }
                    },
                }
            )
        if parsed.path == "/sdk/cognitive/goals":
            return _FakeHTTPResponse({"goals": []})
        if parsed.path == "/sdk/cognitive/karma":
            return _FakeHTTPResponse({"recent_entries": [], "regrets": []})
        if parsed.path == "/sdk/cognitive/chitta":
            return _FakeHTTPResponse({"stats": {"total_memories": 0}})
        if parsed.path == "/sdk/cognitive/identity":
            return _FakeHTTPResponse({"self_model": {"user_id": "default"}})
        if parsed.path == "/sdk/cognitive/functional-state":
            return _FakeHTTPResponse({"recent_states": []})
        if parsed.path == "/sdk/cognitive/process":
            return _FakeHTTPResponse(
                {
                    "answer": None,
                    "confidence": 0.0,
                    "plan": None,
                    "karma_id": None,
                    "blocked": False,
                    "block_reason": None,
                    "trace_id": "http-trace",
                    "impression_count": 1,
                    "impressions": [],
                    "trace": [],
                }
            )
        if parsed.path == "/sdk/cognitive/traces/http-trace":
            return _FakeHTTPResponse({"trace_id": "http-trace", "rows": [{"layer": "manas"}]})
        raise AssertionError(request.full_url)

    monkeypatch.setattr("brain.sdk.cognitive.urlopen", fake_urlopen)

    client = CognitiveClient.connect("http://localhost:8765", auth_token="token")
    assert client.health().registered_layers == ["manas"]
    assert client.snapshot(trace_limit=3).recent_traces[0]["trace_id"] == "http-trace"
    assert client.layers()[0].layer_id == "manas"
    assert client.layer_state("manas", limit=4).registered is True
    assert client.stack_state(limit=2).layer_states["manas"].registered is True
    assert client.goals()["goals"] == []
    assert client.karma()["recent_entries"] == []
    assert client.chitta()["stats"]["total_memories"] == 0
    assert client.identity()["self_model"]["user_id"] == "default"
    assert client.functional_state()["recent_states"] == []
    assert client.process("hello").trace_id == "http-trace"
    assert client.trace("http-trace").rows == [{"layer": "manas"}]
    assert calls == [
        ("GET", "/sdk/cognitive/health", {}),
        ("GET", "/sdk/cognitive/snapshot", {"trace_limit": ["3"]}),
        ("GET", "/sdk/cognitive/layers", {}),
        ("GET", "/sdk/cognitive/layers/manas", {"limit": ["4"]}),
        ("GET", "/sdk/cognitive/state", {"limit": ["2"]}),
        ("GET", "/sdk/cognitive/goals", {"limit": ["20"]}),
        ("GET", "/sdk/cognitive/karma", {"limit": ["20"]}),
        ("GET", "/sdk/cognitive/chitta", {"limit": ["20"]}),
        ("GET", "/sdk/cognitive/identity", {"limit": ["20"]}),
        ("GET", "/sdk/cognitive/functional-state", {"limit": ["20"]}),
        ("POST", "/sdk/cognitive/process", {}),
        ("GET", "/sdk/cognitive/traces/http-trace", {}),
    ]


def test_cognitive_client_local_forwards_full_stack_dependencies(tmp_path, monkeypatch) -> None:
    config = CognitiveConfig(enabled=True)
    policy_catalog = object()
    decision_store = object()
    memory_store = object()
    llm_provider = object()
    seen: dict[str, object] = {}

    class _FakeStack:
        def __init__(self) -> None:
            self.db_path = str(tmp_path / "antahkarana.db")
            self.config = config

        def health(self) -> dict:
            return {
                "config_enabled": True,
                "registered_layers": ["manas"],
                "layer_health": {"manas": {"enabled": True}},
            }

    def fake_build_stack(
        db_path,  # noqa: ANN001
        config=None,  # noqa: ANN001
        policy_catalog=None,  # noqa: ANN001
        *,
        decision_store=None,  # noqa: ANN001
        memory_store=None,  # noqa: ANN001
        llm_provider=None,  # noqa: ANN001
    ) -> _FakeStack:
        seen.update(
            {
                "db_path": db_path,
                "config": config,
                "policy_catalog": policy_catalog,
                "decision_store": decision_store,
                "memory_store": memory_store,
                "llm_provider": llm_provider,
            }
        )
        return _FakeStack()

    monkeypatch.setattr("brain.antahkarana.builder.build_stack", fake_build_stack)

    client = CognitiveClient.local(
        db_path=tmp_path / "antahkarana.db",
        config=config,
        policy_catalog=policy_catalog,
        decision_store=decision_store,
        memory_store=memory_store,
        llm_provider=llm_provider,
    )

    health = client.health()

    assert health.enabled is True
    assert health.registered_layers == ["manas"]
    assert seen["db_path"] == tmp_path / "antahkarana.db"
    assert seen["config"] is config
    assert seen["policy_catalog"] is policy_catalog
    assert seen["decision_store"] is decision_store
    assert seen["memory_store"] is memory_store
    assert seen["llm_provider"] is llm_provider


def test_secondbrain_exposes_cognitive_subclient_and_v2_snapshot(tmp_path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    sb = SecondBrain.local(
        vault_path=vault,
        db_path=tmp_path / "runtime.db",
        chroma_dir=tmp_path / "chroma",
        antahkarana_db_path=tmp_path / "antahkarana.db",
    )

    health = sb.cognitive_health()
    assert isinstance(health, CognitiveHealth)
    assert isinstance(sb.cognitive_snapshot(), CognitiveSnapshot)
    assert any(layer.layer_id == "manas" and layer.registered for layer in sb.cognitive_layers())
    assert sb.cognitive_layer_state("karma").layer_id == "karma"
    assert sb.cognitive_stack_state(limit=2).layer_states["manas"].registered is True
    assert "goals" in sb.cognitive_goals()
    assert "recent_entries" in sb.cognitive_karma()
    assert "stats" in sb.cognitive_chitta()
    assert "self_model" in sb.cognitive_identity()
    assert "recent_states" in sb.cognitive_functional_state()

    snapshot = sb.snapshot(
        include=["cognitive"],
        schema_version="v2",
        cache=False,
    )

    assert snapshot.meta.schema_version == "v2"
    assert snapshot.meta.sources_included == ["cognitive"]
    cognitive_payload = snapshot.payload.model_extra["cognitive"]
    assert cognitive_payload["health"]["db_path"].endswith("antahkarana.db")

    errors = SchemaVersionRegistry().validate(snapshot)
    assert errors == [], f"Snapshot v2 validation failed: {errors}"

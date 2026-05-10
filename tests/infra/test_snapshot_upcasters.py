"""Upcaster chain correctness tests."""

from __future__ import annotations

import pytest

from brain.sdk.compat.registry import SchemaVersionRegistry
from brain.sdk.compat.upcasters import UPCASTERS
from brain.sdk.errors import SBVersionError


class TestSchemaVersionRegistry:
    def test_current_version_is_v1(self):
        reg = SchemaVersionRegistry()
        assert reg.current() == "v1"

    def test_supported_contains_v1(self):
        reg = SchemaVersionRegistry()
        assert "v1" in reg.supported()
        assert "v2" in reg.supported()

    def test_upcast_same_version_returns_unchanged(self):
        reg = SchemaVersionRegistry()
        snap = {
            "meta": {"schema_version": "v1", "snapshot_id": "abc", "sources_included": []},
            "payload": {},
        }
        result = reg.upcast(snap, to_version="v1")
        assert result["meta"]["schema_version"] == "v1"

    def test_upcast_v1_to_v2_adds_cognitive_section(self):
        reg = SchemaVersionRegistry()
        snap = {
            "meta": {"schema_version": "v1", "snapshot_id": "abc", "sources_included": []},
            "payload": {},
        }
        result = reg.upcast(snap, to_version="v2")
        assert result["meta"]["schema_version"] == "v2"
        assert result["payload"]["cognitive"] is None

    def test_upcast_to_latest_returns_current(self):
        reg = SchemaVersionRegistry()
        snap = {
            "meta": {"schema_version": "v1", "snapshot_id": "abc", "sources_included": []},
            "payload": {},
        }
        result = reg.upcast(snap, to_version="latest")
        assert result["meta"]["schema_version"] == reg.current()

    def test_upcast_unknown_from_version_raises(self):
        reg = SchemaVersionRegistry()
        snap = {
            "meta": {"schema_version": "v0", "snapshot_id": "abc", "sources_included": []},
            "payload": {},
        }
        with pytest.raises(SBVersionError):
            reg.upcast(snap, to_version="v1")

    def test_upcast_accepts_json_string(self):
        import json

        reg = SchemaVersionRegistry()
        snap = {
            "meta": {"schema_version": "v1", "snapshot_id": "abc", "sources_included": []},
            "payload": {},
        }
        raw = json.dumps(snap)
        result = reg.upcast(raw, to_version="latest")
        assert isinstance(result, dict)

    def test_upcasters_dict_is_importable(self):
        assert isinstance(UPCASTERS, dict)

    def test_validate_returns_list(self):
        reg = SchemaVersionRegistry()
        snap = {
            "meta": {
                "schema_version": "v1",
                "snapshot_id": "a" * 64,
                "created_at": "2026-03-04T00:00:00Z",
                "as_of": "2026-03-04T00:00:00Z",
                "sources_included": ["events"],
                "sdk_version": "0.3.0",
            },
            "payload": {
                "memory_summary": None,
                "context": None,
                "recent_events": {"events": [], "cursor": None},
                "retrieved_documents": None,
                "derived_signals": None,
                "ontology_context": None,
            },
        }
        errors = reg.validate(snap)
        assert isinstance(errors, list)

    def test_validate_valid_snapshot_returns_empty(self):
        reg = SchemaVersionRegistry()
        snap = {
            "meta": {
                "schema_version": "v1",
                "snapshot_id": "a" * 64,
                "created_at": "2026-03-04T00:00:00Z",
                "as_of": "2026-03-04T00:00:00Z",
                "sources_included": ["events"],
                "sdk_version": "0.3.0",
            },
            "payload": {
                "memory_summary": None,
                "context": None,
                "recent_events": {"events": [], "cursor": None},
                "retrieved_documents": None,
                "derived_signals": None,
                "ontology_context": None,
            },
        }
        errors = reg.validate(snap)
        assert errors == [], f"Unexpected errors: {errors}"

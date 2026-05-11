"""Snapshot contract tests — validates that a live snapshot conforms to the v1 schema."""

from __future__ import annotations

import pytest

from brain.sdk.snapshot import PRESET_SOURCES, Snapshot, SnapshotFilters, SnapshotRetriever


@pytest.fixture
def minimal_retriever(test_env):
    """SnapshotRetriever backed only by a real EventLog; all other stores absent."""
    from pathlib import Path

    from brain.state import EventLog, run_migrations

    db_path = Path(test_env["state"]) / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    return SnapshotRetriever(
        event_log=event_log,
        memory_store=None,
        retriever=None,
        ontology_service=None,
        vault_path=test_env["vault"],
    )


@pytest.fixture
def light_snapshot(minimal_retriever):
    flt = SnapshotFilters(max_items=10)
    return minimal_retriever.retrieve(
        include=PRESET_SOURCES["light"],
        filters=flt,
        as_of=None,
    )


@pytest.fixture
def default_snapshot(minimal_retriever):
    flt = SnapshotFilters(max_items=10)
    return minimal_retriever.retrieve(
        include=PRESET_SOURCES["default"],
        filters=flt,
        as_of=None,
    )


class TestSnapshotModel:
    def test_light_snapshot_is_snapshot_instance(self, light_snapshot):
        assert isinstance(light_snapshot, Snapshot)

    def test_default_snapshot_is_snapshot_instance(self, default_snapshot):
        assert isinstance(default_snapshot, Snapshot)

    def test_meta_fields_present(self, light_snapshot):
        meta = light_snapshot.meta
        assert meta.schema_version == "v1"
        assert meta.snapshot_id  # non-empty
        assert meta.created_at is not None
        assert meta.as_of is not None
        assert meta.sdk_version

    def test_sources_included_matches_preset(self, light_snapshot):
        assert set(light_snapshot.meta.sources_included) == set(PRESET_SOURCES["light"])

    def test_snapshot_id_is_sha256_hex(self, light_snapshot):
        sid = light_snapshot.meta.snapshot_id
        assert len(sid) == 64
        assert all(c in "0123456789abcdef" for c in sid)

    def test_to_json_is_valid_json(self, light_snapshot):
        import json

        raw = light_snapshot.to_json()
        parsed = json.loads(raw)
        assert "meta" in parsed
        assert "payload" in parsed

    def test_from_json_roundtrip(self, light_snapshot):
        raw = light_snapshot.to_json()
        restored = Snapshot.from_json(raw)
        assert restored.meta.snapshot_id == light_snapshot.meta.snapshot_id
        assert restored.meta.schema_version == "v1"

    def test_snapshot_id_is_stable_for_same_payload(self, minimal_retriever):
        """Two snapshots from an empty event log have the same snapshot_id."""
        flt = SnapshotFilters(max_items=5)
        snap1 = minimal_retriever.retrieve(include=["events"], filters=flt, as_of=None)
        snap2 = minimal_retriever.retrieve(include=["events"], filters=flt, as_of=None)
        # Both have empty event lists → same payload → same id
        assert snap1.meta.snapshot_id == snap2.meta.snapshot_id


class TestSchemaValidation:
    def test_light_snapshot_validates_against_v1(self, light_snapshot, test_env):
        from brain.sdk.compat.registry import SchemaVersionRegistry

        reg = SchemaVersionRegistry()
        errors = reg.validate(light_snapshot)
        assert errors == [], f"Schema validation errors: {errors}"

    def test_default_snapshot_validates_against_v1(self, default_snapshot, test_env):
        from brain.sdk.compat.registry import SchemaVersionRegistry

        reg = SchemaVersionRegistry()
        errors = reg.validate(default_snapshot)
        assert errors == [], f"Schema validation errors: {errors}"

    def test_invalid_snapshot_dict_returns_errors(self):
        from brain.sdk.compat.registry import SchemaVersionRegistry

        reg = SchemaVersionRegistry()
        bad = {"meta": {"schema_version": "v1"}, "payload": {"unknown_field": True}}
        errors = reg.validate(bad)
        # Should fail: payload has unknown_field but additionalProperties is false
        # (or meta is missing required fields)
        assert len(errors) > 0

    def test_validate_accepts_json_string(self, light_snapshot):
        from brain.sdk.compat.registry import SchemaVersionRegistry

        reg = SchemaVersionRegistry()
        raw = light_snapshot.to_json()
        errors = reg.validate(raw)
        assert errors == [], f"Schema validation errors on JSON string: {errors}"

"""Golden-file comparison tests for snapshots.

Normalises timestamps and snapshot_id before comparison to avoid flapping.
Update golden files intentionally with: pytest --update-goldens
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

GOLDEN_DIR = Path(__file__).parent.parent / "golden"
UPDATE_FLAG = "--update-goldens"


def pytest_addoption(parser):  # type: ignore[override]
    parser.addoption(UPDATE_FLAG, action="store_true", default=False)


def _normalise(snap_dict: dict) -> dict:
    """Strip volatile fields before golden comparison."""
    import copy

    d = copy.deepcopy(snap_dict)
    meta = d.get("meta", {})
    meta.pop("snapshot_id", None)
    meta.pop("created_at", None)
    meta.pop("as_of", None)
    meta.pop("sdk_version", None)
    d["meta"] = meta
    return d


def _build_snapshot(preset: str, test_env: dict) -> dict:
    from pathlib import Path as _Path

    from brain.sdk.snapshot import PRESET_SOURCES, SnapshotFilters, SnapshotRetriever
    from brain.state import EventLog, run_migrations

    db_path = _Path(test_env["state"]) / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)

    retriever = SnapshotRetriever(
        event_log=event_log,
        memory_store=None,
        retriever=None,
        ontology_service=None,
        vault_path=test_env["vault"],
    )
    flt = SnapshotFilters(max_items=10)
    snap = retriever.retrieve(include=PRESET_SOURCES[preset], filters=flt, as_of=None)
    return snap.model_dump(mode="json")


@pytest.fixture
def update_goldens(request):
    return request.config.getoption(UPDATE_FLAG, default=False)


@pytest.mark.parametrize("preset", ["light", "default"])
def test_snapshot_golden(preset: str, test_env, update_goldens):
    """Compare normalised snapshot to the committed golden file."""
    golden_path = GOLDEN_DIR / f"snapshot_v1_{preset}.json"
    actual = _normalise(_build_snapshot(preset, test_env))

    if update_goldens or not golden_path.exists():
        golden_path.write_text(json.dumps(actual, sort_keys=True, indent=2))
        pytest.skip(f"Golden file updated: {golden_path}")

    expected = _normalise(json.loads(golden_path.read_text()))
    assert actual == expected, (
        f"Snapshot golden mismatch for preset={preset!r}.\n"
        "Run `pytest --update-goldens` to update the golden file if the change is intentional."
    )

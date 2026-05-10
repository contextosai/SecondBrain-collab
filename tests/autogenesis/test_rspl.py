"""RSPL core tests — entity, version lineage, manager, registry, contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.autogenesis.rspl.contracts import render_contract
from brain.autogenesis.rspl.entity import (
    EntityType,
    ResourceEntity,
    ResourceRecord,
)
from brain.autogenesis.rspl.manager import SimpleContextManager
from brain.autogenesis.rspl.registry import ResourceRegistry
from brain.autogenesis.rspl.version import VersionManager


@pytest.fixture
def registry(tmp_path: Path) -> ResourceRegistry:
    return ResourceRegistry(tmp_path / "agp.db")


@pytest.fixture
def vm(tmp_path: Path) -> VersionManager:
    return VersionManager(tmp_path / "agp.db")


# ── Entity ────────────────────────────────────────────────────────────────────


def test_resource_entity_roundtrip() -> None:
    e = ResourceEntity(type=EntityType.PROMPT, name="p", description="d", trainable=False)
    restored = ResourceEntity.from_dict(e.to_dict())
    assert restored == e
    assert restored.trainable is False


def test_resource_record_roundtrip() -> None:
    rec = ResourceRecord(
        entity=ResourceEntity(type=EntityType.TOOL, name="t"),
        version="v1.0.0",
        impl_descriptor="kernel:t",
        exported_schemas={"k": "v"},
    )
    restored = ResourceRecord.from_dict(rec.to_dict())
    assert restored.version == "v1.0.0"
    assert restored.exported_schemas == {"k": "v"}


# ── VersionManager ────────────────────────────────────────────────────────────


def _rec(name: str, version: str, *, parent: str | None = None) -> ResourceRecord:
    return ResourceRecord(
        entity=ResourceEntity(type=EntityType.PROMPT, name=name),
        version=version,
        impl_descriptor="mem",
        parent_version=parent,
    )


def test_version_manager_commit_latest(vm: VersionManager) -> None:
    vm.commit(_rec("p", "v1.0.0"))
    latest = vm.latest(EntityType.PROMPT, "p")
    assert latest is not None and latest.version == "v1.0.0"


def test_version_manager_next_version_bumps(vm: VersionManager) -> None:
    vm.commit(_rec("p", "v1.0.0"))
    assert vm.next_version(EntityType.PROMPT, "p", kind="minor") == "v1.1.0"
    assert vm.next_version(EntityType.PROMPT, "p", kind="major") == "v2.0.0"
    assert vm.next_version(EntityType.PROMPT, "p", kind="patch") == "v1.0.1"


def test_version_manager_lineage_order(vm: VersionManager) -> None:
    vm.commit(_rec("p", "v1.0.0"))
    vm.commit(_rec("p", "v1.1.0", parent="v1.0.0"))
    vm.commit(_rec("p", "v2.0.0", parent="v1.1.0"))
    versions = [r.version for r in vm.lineage(EntityType.PROMPT, "p")]
    assert versions == ["v1.0.0", "v1.1.0", "v2.0.0"]


def test_version_manager_first_version_is_v1(vm: VersionManager) -> None:
    assert vm.next_version(EntityType.PROMPT, "new", kind="minor") == "v1.0.0"


# ── ContextManager (Simple) ───────────────────────────────────────────────────


def test_simple_manager_register_and_list(vm: VersionManager) -> None:
    mgr = SimpleContextManager(EntityType.MEM, vm)
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.MEM, name="cfg"),
            version="",  # auto-assigned
            impl_descriptor="mem",
            exported_schemas={"weights": {"a": 1.0}},
        )
    )
    assert mgr.list() == ["cfg"]
    assert mgr.get_variables("cfg") == {"weights": {"a": 1.0}}


def test_simple_manager_set_variables_bumps_version(vm: VersionManager) -> None:
    mgr = SimpleContextManager(EntityType.MEM, vm)
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.MEM, name="cfg"),
            version="v1.0.0",
            impl_descriptor="mem",
            exported_schemas={"x": 1},
        )
    )
    updated = mgr.set_variables("cfg", {"x": 2})
    assert updated.version == "v1.1.0"
    assert updated.parent_version == "v1.0.0"
    assert updated.exported_schemas == {"x": 2}


def test_simple_manager_restore_creates_new_version(vm: VersionManager) -> None:
    mgr = SimpleContextManager(EntityType.MEM, vm)
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.MEM, name="cfg"),
            version="v1.0.0",
            impl_descriptor="mem",
            exported_schemas={"x": 1},
        )
    )
    mgr.set_variables("cfg", {"x": 2})
    restored = mgr.restore("cfg", "v1.0.0")
    assert restored.exported_schemas == {"x": 1}
    # Restored record should be a new version, never overwriting the old one
    assert restored.version != "v1.0.0"
    lineage = vm.lineage(EntityType.MEM, "cfg")
    assert len(lineage) == 3  # original, bumped, restored


def test_simple_manager_retrieve_by_description(vm: VersionManager) -> None:
    mgr = SimpleContextManager(EntityType.MEM, vm)
    for name, desc in [("cfg_a", "salience weights"), ("cfg_b", "thresholds")]:
        mgr.register(
            ResourceRecord(
                entity=ResourceEntity(type=EntityType.MEM, name=name, description=desc),
                version="v1.0.0",
                impl_descriptor="mem",
            )
        )
    hits = mgr.retrieve("salience")
    assert [r.name for r in hits] == ["cfg_a"]


def test_simple_manager_save_and_load_json(vm: VersionManager, tmp_path: Path) -> None:
    mgr = SimpleContextManager(EntityType.MEM, vm)
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.MEM, name="cfg"),
            version="v1.0.0",
            impl_descriptor="mem",
            exported_schemas={"x": 1},
        )
    )
    path = mgr.save_to_json(tmp_path / "dump.json")
    assert path.exists()
    # Re-load into a fresh manager
    mgr2 = SimpleContextManager(EntityType.MEM, VersionManager(tmp_path / "other.db"))
    count = mgr2.load_from_json(path)
    assert count == 1
    assert mgr2.list() == ["cfg"]


# ── Registry ──────────────────────────────────────────────────────────────────


def test_registry_auto_creates_simple_manager(registry: ResourceRegistry) -> None:
    mgr = registry.manager(EntityType.MEM)
    assert isinstance(mgr, SimpleContextManager)
    assert EntityType.MEM in registry.bound_types()


def test_registry_register_and_list_all(registry: ResourceRegistry) -> None:
    registry.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.MEM, name="a"),
            version="v1.0.0",
            impl_descriptor="x",
        )
    )
    records = registry.list_all()
    assert [r.name for r in records] == ["a"]


# ── Contract rendering ────────────────────────────────────────────────────────


def test_contract_renders_all_registered(vm: VersionManager) -> None:
    mgr = SimpleContextManager(EntityType.TOOL, vm)
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.TOOL, name="search", description="vault search"),
            version="v1.0.0",
            impl_descriptor="kernel:search",
            exported_schemas={"args": [{"name": "q", "type": "string"}]},
        )
    )
    md = render_contract(mgr)
    assert "# tool contract" in md
    assert "`search`" in md
    assert "vault search" in md
    assert "v1.0.0" in md


def test_contract_empty_type(vm: VersionManager) -> None:
    mgr = SimpleContextManager(EntityType.ENV, vm)
    md = render_contract(mgr)
    assert "No env resources registered" in md

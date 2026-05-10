"""Adapter tests — PromptAdapter + ToolAdapter parity with backing stores."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.autogenesis.rspl.adapters.prompt_adapter import PromptAdapter
from brain.autogenesis.rspl.adapters.tool_adapter import ToolAdapter
from brain.autogenesis.rspl.entity import EntityType
from brain.autogenesis.rspl.version import VersionManager


# ── Prompt adapter ────────────────────────────────────────────────────────────


class _StubPromptStore:
    def __init__(self, templates):
        self._templates = templates

    def load_all(self):
        return list(self._templates)

    def render(self, prompt_id, variables, *, version=None):
        return f"rendered:{prompt_id}:{sorted(variables.items())}"


def _template(prompt_id: str, text: str):
    return SimpleNamespace(
        prompt_id=prompt_id,
        version="v1.0.0",
        description=f"desc-{prompt_id}",
        kind="system",
        status="active",
        tags=["t"],
        engine="minimal",
        text=text,
        messages=[],
        variables=[],
    )


@pytest.fixture
def prompt_vm(tmp_path: Path) -> VersionManager:
    return VersionManager(tmp_path / "agp.db")


def test_prompt_adapter_seeds_records(prompt_vm: VersionManager) -> None:
    store = _StubPromptStore([_template("p1", "hello"), _template("p2", "world")])
    adapter = PromptAdapter(prompt_vm, store_factory=lambda: store)
    names = adapter.list()
    assert set(names) == {"p1", "p2"}


def test_prompt_adapter_exposes_text_as_variable(prompt_vm: VersionManager) -> None:
    store = _StubPromptStore([_template("p1", "hello")])
    adapter = PromptAdapter(prompt_vm, store_factory=lambda: store)
    adapter.list()  # force seed
    variables = adapter.get_variables("p1")
    assert variables["text"] == "hello"
    assert variables["messages"] == []


def test_prompt_adapter_set_variables_bumps_version(prompt_vm: VersionManager) -> None:
    store = _StubPromptStore([_template("p1", "hello")])
    adapter = PromptAdapter(prompt_vm, store_factory=lambda: store)
    adapter.list()
    updated = adapter.set_variables("p1", {"text": "goodbye"})
    assert updated.version == "v1.1.0"
    assert updated.exported_schemas["text"] == "goodbye"
    assert "sepl_variable_update" in updated.tags


def test_prompt_adapter_seeds_only_once(prompt_vm: VersionManager) -> None:
    # After set_variables, calling list() again must NOT re-seed and wipe the update
    store = _StubPromptStore([_template("p1", "hello")])
    adapter = PromptAdapter(prompt_vm, store_factory=lambda: store)
    adapter.list()
    adapter.set_variables("p1", {"text": "changed"})
    adapter.list()
    latest = prompt_vm.latest(EntityType.PROMPT, "p1")
    assert latest is not None and latest.exported_schemas["text"] == "changed"


def test_prompt_adapter_materialise_is_callable(prompt_vm: VersionManager) -> None:
    store = _StubPromptStore([_template("p1", "hello")])
    adapter = PromptAdapter(prompt_vm, store_factory=lambda: store)
    adapter.list()
    live = adapter.get("p1")
    assert callable(live)
    assert live({"k": "v"}) == "rendered:p1:[('k', 'v')]"


# ── Tool adapter ──────────────────────────────────────────────────────────────


class _StubArg:
    def model_dump(self):
        return {"name": "q", "type": "string"}


class _StubReturns:
    def model_dump(self):
        return {"type": "object"}


class _StubSpec:
    def __init__(self, tool_id):
        self.tool_id = tool_id
        self.name = tool_id
        self.description = f"desc-{tool_id}"
        self.safety_class = SimpleNamespace(value="read_only")
        self.idempotent = True
        self.allowlisted_agents = ["researcher"]
        self.args_schema = [_StubArg()]
        self.returns_schema = _StubReturns()
        self.requires_env = []


class _StubToolRegistry:
    def __init__(self, specs):
        self._specs = specs
        self._called_with = None

    def list_all(self):
        return list(self._specs)

    def get_callable(self, tool_id):
        def _fn(**kwargs):
            self._called_with = (tool_id, kwargs)
            return {"tool": tool_id, "kwargs": kwargs}

        return _fn


@pytest.fixture
def tool_vm(tmp_path: Path) -> VersionManager:
    return VersionManager(tmp_path / "agp.db")


def test_tool_adapter_seeds_and_lists(tool_vm: VersionManager) -> None:
    kr = _StubToolRegistry([_StubSpec("search"), _StubSpec("write")])
    adapter = ToolAdapter(tool_vm, registry_factory=lambda: kr)
    assert set(adapter.list()) == {"search", "write"}


def test_tool_adapter_materialise_invokes_kernel_callable(
    tool_vm: VersionManager,
) -> None:
    kr = _StubToolRegistry([_StubSpec("search")])
    adapter = ToolAdapter(tool_vm, registry_factory=lambda: kr)
    adapter.list()
    live = adapter.get("search")
    assert live(q="x") == {"tool": "search", "kwargs": {"q": "x"}}


def test_tool_adapter_set_variables_updates_description(
    tool_vm: VersionManager,
) -> None:
    kr = _StubToolRegistry([_StubSpec("search")])
    adapter = ToolAdapter(tool_vm, registry_factory=lambda: kr)
    adapter.list()
    updated = adapter.set_variables("search", {"description": "better search"})
    assert updated.exported_schemas["description"] == "better search"
    # Original args schema preserved
    assert updated.exported_schemas["args"] == [{"name": "q", "type": "string"}]

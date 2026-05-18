from __future__ import annotations

from brain.runtime.tool_contract_baselines import (
    ToolContractBaselineStore,
    ToolContractSnapshot,
)


def _snapshot(
    tool_name: str,
    *,
    fingerprint: str = "sha256:current",
    surface: str = "runtime",
) -> ToolContractSnapshot:
    return ToolContractSnapshot(
        surface=surface,
        tool_name=tool_name,
        contract_fingerprint=fingerprint,
        contract_payload={"name": tool_name, "version": fingerprint},
        safety_class="read_only",
        side_effect_level="read_only",
        source="test",
        metadata={"fixture": True},
    )


def test_tool_contract_baseline_store_compares_current_and_approved(tmp_path) -> None:
    store = ToolContractBaselineStore(tmp_path / "events.db")
    baseline = store.approve(
        _snapshot("local_search", fingerprint="sha256:approved"),
        approved_by="test",
        reason="initial test baseline",
    )

    assert baseline.tool_name == "local_search"
    assert baseline.contract_fingerprint == "sha256:approved"

    comparisons = store.compare(
        [
            _snapshot("local_search", fingerprint="sha256:approved"),
            _snapshot("memory_store", fingerprint="sha256:new"),
        ],
        surfaces=("runtime",),
    )
    by_tool = {comparison.tool_name: comparison for comparison in comparisons}
    assert by_tool["local_search"].status == "matched"
    assert by_tool["memory_store"].status == "new"

    drift = store.compare(
        [_snapshot("local_search", fingerprint="sha256:changed")],
        surfaces=("runtime",),
    )
    assert drift[0].status == "mismatch"
    assert drift[0].approved_contract_fingerprint == "sha256:approved"
    assert drift[0].current_contract_fingerprint == "sha256:changed"

    missing = store.compare([], surfaces=("runtime",))
    assert [(comparison.tool_name, comparison.status) for comparison in missing] == [
        ("local_search", "missing")
    ]

    one = store.compare_one(_snapshot("memory_store", fingerprint="sha256:new"))
    assert one.status == "new"


def test_tool_contract_baseline_store_is_scoped_by_surface(tmp_path) -> None:
    store = ToolContractBaselineStore(tmp_path / "events.db")
    store.approve(_snapshot("local_search", surface="runtime"))
    store.approve(_snapshot("local_search", surface="kernel"))

    runtime_missing = store.compare([], surfaces=("runtime",))
    assert [(comparison.surface, comparison.tool_name) for comparison in runtime_missing] == [
        ("runtime", "local_search")
    ]

    kernel_missing = store.compare([], surfaces=("kernel",))
    assert [(comparison.surface, comparison.tool_name) for comparison in kernel_missing] == [
        ("kernel", "local_search")
    ]

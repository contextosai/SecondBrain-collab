"""Integration test: ChittaStore accepts the new ``code`` store_type."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.antahkarana.chitta.store import ChittaStore


def test_chitta_accepts_code_store_type(tmp_path: Path):
    store = ChittaStore(tmp_path / "antahkarana.db")
    mid = store.store(
        content="brain.codebase.sensor — walks the repo and yields parsed files.",
        store_type="code",
        metadata={"kind": "code.module", "path": "brain/codebase/sensor.py"},
    )
    assert mid
    mem = store.get(mid)
    assert mem is not None
    assert mem.store_type == "code"
    recalled = store.recall("codebase.sensor", store_types=["code"])
    assert any(m.id == mid for m in recalled)


def test_chitta_rejects_unknown_store_type(tmp_path: Path):
    store = ChittaStore(tmp_path / "antahkarana.db")
    with pytest.raises(ValueError):
        store.store(content="x", store_type="not_a_store")

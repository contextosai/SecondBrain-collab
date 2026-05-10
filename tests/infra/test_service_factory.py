from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from brain.runtime import service_factory


def test_ensure_runtime_initialized_reports_unopenable_state_db(tmp_path, monkeypatch):
    settings = SimpleNamespace(
        paths=SimpleNamespace(
            state_dir=tmp_path,
            db_path=tmp_path / "runtime.db",
        )
    )

    def fail_split_ready(_path):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(service_factory, "get_settings", lambda: settings)
    monkeypatch.setattr(service_factory, "assert_split_ready", fail_split_ready)

    with pytest.raises(RuntimeError) as exc_info:
        service_factory.ensure_runtime_initialized()

    message = str(exc_info.value)
    assert "Unable to open SecondBrain state database" in message
    assert "SB_STATE_DIR" in message
    assert str(tmp_path / "runtime.db") in message

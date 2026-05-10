from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from brain.cli import _factory


def test_get_autonomous_research_learner_reuses_injected_dependencies(monkeypatch):
    settings = SimpleNamespace(
        intelligence=SimpleNamespace(
            enabled=True,
            autonomous_research_enabled=True,
            research_patch_dir="vault/05_playbooks/knowledge_patches",
            ignorance_auto_queue=True,
            research_queue_max_pending=25,
        ),
        paths=SimpleNamespace(vault="/tmp/vault"),
    )
    queue_store = MagicMock()
    provided_retriever = MagicMock()
    provided_event_log = MagicMock()

    monkeypatch.setattr(_factory, "_ensure_initialized", lambda: settings)
    monkeypatch.setattr(_factory, "get_research_queue_store", lambda: queue_store)
    monkeypatch.setattr(
        _factory,
        "get_retriever",
        lambda: (_ for _ in ()).throw(AssertionError("get_retriever should not be called")),
    )
    monkeypatch.setattr(
        _factory,
        "get_event_log",
        lambda: (_ for _ in ()).throw(AssertionError("get_event_log should not be called")),
    )

    learner = _factory.get_autonomous_research_learner(
        retriever=provided_retriever,
        event_log=provided_event_log,
    )

    assert learner is not None
    assert learner.retriever is provided_retriever
    assert learner.event_log is provided_event_log
    assert learner.queue_store is queue_store

"""Shared operator-grade health snapshots for optional integrations."""

from __future__ import annotations

import os
from typing import Any

from brain.integrations.dify.registry_bridge import dify_status_snapshot
from brain.integrations.n8n.registry_bridge import n8n_status_snapshot
from brain.providers.embedding_factory import build_embedding_backend
from brain.providers.ollama import DEFAULT_OLLAMA_MODEL


def ollama_status_snapshot() -> dict[str, Any]:
    host = (os.environ.get("SB_OLLAMA_HOST") or "http://localhost:11434").strip()
    chat_model = (os.environ.get("SB_OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL).strip()
    backend = build_embedding_backend()
    # If the factory wrapped a legacy backend (Ollama/sentence-transformers),
    # report the inner class name so operator dashboards and existing
    # contracts continue to work.
    inner = getattr(backend, "_backend", None)
    embed_backend = type(inner).__name__ if inner is not None else type(backend).__name__
    embed_model = getattr(backend, "model_name", "")
    reachable = False
    available_models: list[str] = []

    try:
        from ollama import Client  # type: ignore[import]

        client = Client(host=host, timeout=10.0)
        models_resp = client.list()
        available_models = [m.model for m in (getattr(models_resp, "models", None) or [])]
        reachable = True
        message = "Ollama daemon is reachable."
    except ImportError:
        message = "ollama Python package is not installed. Install it with `.venv/bin/pip install ollama`."  # noqa: E501
    except Exception as exc:
        message = (
            f"Ollama is unreachable at {host}: {exc}. "
            "Start the daemon and confirm SB_OLLAMA_HOST is correct."
        )

    return {
        "enabled": True,
        "host": host,
        "chat_model": chat_model,
        "auth_configured": True,
        "health_reachable": reachable,
        "mode": "http",
        "active_embedding_backend": embed_backend,
        "embedding_model": embed_model,
        "available_models": available_models,
        "message": message,
    }


def stack_status_snapshot() -> dict[str, Any]:
    ollama = ollama_status_snapshot()
    n8n = n8n_status_snapshot()
    dify = dify_status_snapshot()
    services = {"ollama": ollama, "n8n": n8n, "dify": dify}
    ok = True
    for name, payload in services.items():
        if name == "ollama":
            ok = ok and bool(payload["health_reachable"])
            continue
        if payload["enabled"] and not payload["health_reachable"]:
            ok = False
    return {"ok": ok, "services": services}

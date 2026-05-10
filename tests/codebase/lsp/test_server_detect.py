"""Tests for LSP server detection."""

from __future__ import annotations

from brain.codebase.lsp import available_servers, best_server_for
from brain.codebase.lsp import server_detect


def test_available_servers_returns_list_filtered_by_what_is_on_path(monkeypatch):
    def fake_which(name: str) -> str | None:
        return "/usr/local/bin/" + name if name in {"pyright-langserver", "gopls"} else None

    monkeypatch.setattr(server_detect.shutil, "which", fake_which)
    all_found = available_servers()
    names = {s.name for s in all_found}
    assert "pyright" in names
    assert "gopls" in names
    assert "rust-analyzer" not in names


def test_available_servers_filters_by_language(monkeypatch):
    monkeypatch.setattr(server_detect.shutil, "which", lambda n: "/x/" + n)
    py_servers = available_servers(language="python")
    assert all(s.language == "python" for s in py_servers)
    assert "gopls" not in {s.name for s in py_servers}


def test_best_server_returns_first_priority_for_language(monkeypatch):
    # Only pyright is installed, basedpyright is not.
    def fake_which(name: str) -> str | None:
        return "/x/" + name if name == "pyright-langserver" else None

    monkeypatch.setattr(server_detect.shutil, "which", fake_which)
    spec = best_server_for("python")
    assert spec is not None
    assert spec.name == "pyright"


def test_best_server_returns_none_when_nothing_installed(monkeypatch):
    monkeypatch.setattr(server_detect.shutil, "which", lambda n: None)
    assert best_server_for("python") is None
    assert available_servers() == []


def test_basedpyright_takes_priority_over_pyright(monkeypatch):
    # Both available — based should win because it's listed first.
    monkeypatch.setattr(server_detect.shutil, "which", lambda n: "/x/" + n)
    spec = best_server_for("python")
    assert spec is not None
    assert spec.name == "basedpyright"

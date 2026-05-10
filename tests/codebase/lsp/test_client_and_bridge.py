"""Integration tests using a Python-implemented mock LSP server."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from brain.codebase.lsp import LspBridge, LspClient, LspServerSpec, path_to_uri
from brain.codebase.models import SymbolKind

_MOCK = str(Path(__file__).parent / "_mock_server.py")
_MOCK_CMD = [sys.executable, _MOCK]


def test_path_to_uri_round_trip(tmp_path: Path):
    p = tmp_path / "x.py"
    p.write_text("x = 1\n")
    uri = path_to_uri(p)
    assert uri.startswith("file://")
    assert uri.endswith("x.py")


def test_client_initialize_and_document_symbol(tmp_path: Path):
    src = tmp_path / "mod.py"
    src.write_text("def greet(): pass\n")
    with LspClient(_MOCK_CMD, request_timeout_s=10) as client:
        info = client.initialize(root_path=tmp_path)
        assert "capabilities" in info
        client.did_open(src)
        symbols = client.document_symbol(src)
        client.did_close(src)
    assert len(symbols) == 2
    assert symbols[0]["name"] == "greet"


def test_bridge_returns_codebase_symbols(tmp_path: Path):
    src = tmp_path / "mod.py"
    src.write_text("def greet(): pass\n")
    spec = LspServerSpec("mock", "python", _MOCK_CMD)
    with LspBridge(spec, repo_root=tmp_path, request_timeout_s=10) as bridge:
        syms = bridge.symbols(src)
    by_qual = {s.qualified_name: s for s in syms}
    assert "greet" in by_qual
    assert by_qual["greet"].kind is SymbolKind.FUNCTION
    assert by_qual["greet"].signature == "(name: str) -> str"
    assert "Greeter" in by_qual
    assert by_qual["Greeter"].kind is SymbolKind.CLASS
    assert "Greeter.say" in by_qual
    assert by_qual["Greeter.say"].parent_qualified == "Greeter"
    # File path is repo-relative
    assert by_qual["greet"].file_path == "mod.py"


def test_bridge_auto_returns_none_when_no_server(monkeypatch):
    from brain.codebase.lsp import server_detect

    monkeypatch.setattr(server_detect.shutil, "which", lambda n: None)
    assert LspBridge.auto(language="python") is None


def test_probe_file_reports_missing_server(monkeypatch, tmp_path):
    from brain.codebase.lsp import server_detect
    from brain.codebase.lsp.bridge import probe_file

    monkeypatch.setattr(server_detect.shutil, "which", lambda n: None)
    target = tmp_path / "x.py"
    target.write_text("pass\n")
    result = probe_file(target)
    assert not result.ok
    assert "no LSP server" in (result.error or "")


def test_client_request_timeout_raises(tmp_path: Path):
    """Pass an executable that never responds — request should time out."""
    # Use `cat` which reads stdin and writes stdout but won't speak LSP.
    pytest.importorskip("shutil")
    import shutil

    cat = shutil.which("cat")
    if cat is None:
        pytest.skip("cat unavailable")
    from brain.codebase.lsp import LspClientError

    with LspClient([cat], request_timeout_s=0.5) as client:
        with pytest.raises(LspClientError):
            client.initialize(root_path=tmp_path)

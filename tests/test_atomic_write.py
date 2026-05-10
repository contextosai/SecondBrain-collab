"""Tests for atomic file write utilities."""

from __future__ import annotations

import json
import threading
from pathlib import Path


from brain.utils.atomic_write import atomic_write_bytes, atomic_write_json, atomic_write_text


class TestAtomicWriteText:
    def test_creates_file(self, tmp_path):
        p = tmp_path / "out.txt"
        atomic_write_text(p, "hello world")
        assert p.read_text() == "hello world"

    def test_overwrites_existing(self, tmp_path):
        p = tmp_path / "out.txt"
        p.write_text("old content")
        atomic_write_text(p, "new content")
        assert p.read_text() == "new content"

    def test_creates_parent_dirs(self, tmp_path):
        p = tmp_path / "a" / "b" / "c.txt"
        atomic_write_text(p, "deep")
        assert p.read_text() == "deep"

    def test_no_tmp_file_left_on_success(self, tmp_path):
        p = tmp_path / "out.txt"
        atomic_write_text(p, "data")
        # Only the target file should exist (no .~ leftovers)
        assert list(tmp_path.iterdir()) == [p]

    def test_unicode_content(self, tmp_path):
        p = tmp_path / "unicode.txt"
        text = "こんにちは世界 🌍"
        atomic_write_text(p, text)
        assert p.read_text(encoding="utf-8") == text

    def test_default_mode_644(self, tmp_path):
        p = tmp_path / "note.md"
        atomic_write_text(p, "x", mode=0o644)
        mode = oct(p.stat().st_mode)[-3:]
        assert mode == "644"

    def test_secure_mode_600(self, tmp_path):
        p = tmp_path / "secret.txt"
        atomic_write_text(p, "secret", mode=0o600)
        mode = oct(p.stat().st_mode)[-3:]
        assert mode == "600"

    def test_tilde_expansion(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        p = Path("~/expanded.txt")
        atomic_write_text(p, "expanded")
        assert (tmp_path / "expanded.txt").read_text() == "expanded"


class TestAtomicWriteBytes:
    def test_writes_bytes(self, tmp_path):
        p = tmp_path / "data.bin"
        atomic_write_bytes(p, b"\x00\x01\x02\x03")
        assert p.read_bytes() == b"\x00\x01\x02\x03"

    def test_empty_bytes(self, tmp_path):
        p = tmp_path / "empty.bin"
        atomic_write_bytes(p, b"")
        assert p.read_bytes() == b""

    def test_large_file(self, tmp_path):
        p = tmp_path / "large.bin"
        data = b"x" * (1024 * 1024)  # 1 MB
        atomic_write_bytes(p, data)
        assert p.read_bytes() == data


class TestAtomicWriteJson:
    def test_writes_valid_json(self, tmp_path):
        p = tmp_path / "config.json"
        atomic_write_json(p, {"key": "value", "num": 42})
        loaded = json.loads(p.read_text())
        assert loaded == {"key": "value", "num": 42}

    def test_trailing_newline(self, tmp_path):
        p = tmp_path / "data.json"
        atomic_write_json(p, {})
        assert p.read_text().endswith("\n")

    def test_indentation(self, tmp_path):
        p = tmp_path / "pretty.json"
        atomic_write_json(p, {"a": 1}, indent=4)
        text = p.read_text()
        assert "    " in text  # 4-space indent

    def test_nested_structures(self, tmp_path):
        p = tmp_path / "nested.json"
        data = {"list": [1, 2, 3], "nested": {"deep": True}}
        atomic_write_json(p, data)
        assert json.loads(p.read_text()) == data

    def test_default_mode_600(self, tmp_path):
        p = tmp_path / "secret.json"
        atomic_write_json(p, {"api_key": "sk-..."})
        mode = oct(p.stat().st_mode)[-3:]
        assert mode == "600"

    def test_unicode_in_json(self, tmp_path):
        p = tmp_path / "i18n.json"
        atomic_write_json(p, {"greeting": "こんにちは"})
        loaded = json.loads(p.read_text())
        assert loaded["greeting"] == "こんにちは"


class TestAtomicWriteConcurrency:
    def test_concurrent_writes_all_succeed(self, tmp_path):
        p = tmp_path / "concurrent.txt"
        errors = []

        def writer(i):
            try:
                atomic_write_text(p, f"content-{i}")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        # File exists and has valid content from one of the writers
        content = p.read_text()
        assert content.startswith("content-")

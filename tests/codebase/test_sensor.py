"""Tests for CodebaseSensor."""

from __future__ import annotations

import textwrap
from pathlib import Path

from brain.codebase.sensor import CodebaseSensor, SensorReport


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content))
    return path


def test_sensor_walks_python_files_and_skips_excluded(tmp_path: Path):
    _write(tmp_path, "pkg/__init__.py", '"""pkg docs."""\n')
    _write(tmp_path, "pkg/mod.py", "def f():\n    return 1\n")
    _write(tmp_path, ".venv/should_skip.py", "x = 1\n")
    _write(tmp_path, "__pycache__/cache.py", "x = 1\n")
    _write(tmp_path, "notes.md", "not python\n")

    sensor = CodebaseSensor(tmp_path)
    report = SensorReport()
    results = list(sensor.scan(report))

    paths = sorted(r.file.path for r in results)
    assert paths == ["pkg/__init__.py", "pkg/mod.py"]
    assert report.files_scanned == 2
    assert report.files_parsed == 2
    assert report.syntax_errors == 0
    assert any(r.file.docstring == "pkg docs." for r in results)


def test_sensor_counts_syntax_errors(tmp_path: Path):
    _write(tmp_path, "bad.py", "def broken(:\n    pass\n")
    sensor = CodebaseSensor(tmp_path)
    report = SensorReport()
    list(sensor.scan(report))
    assert report.syntax_errors == 1


def test_sensor_respects_max_file_bytes(tmp_path: Path):
    _write(tmp_path, "big.py", "x = 1\n" * 100)
    sensor = CodebaseSensor(tmp_path, max_file_bytes=10)
    report = SensorReport()
    results = list(sensor.scan(report))
    assert results == []
    assert report.files_skipped == 1

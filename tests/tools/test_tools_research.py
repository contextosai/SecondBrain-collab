"""Tests for research tools."""

from __future__ import annotations

from pathlib import Path


def test_summarize_document_from_file(tmp_path):
    """Test summarize_document with a file path."""
    from brain.agent.toolsets.research import _summarize_document

    doc = tmp_path / "test.md"
    doc.write_text("# Test Document\n\nThis is a test document with some content.\n")

    class MockRegistry:
        pass

    result = _summarize_document(MockRegistry(), {"path": str(doc), "style": "bullets"})
    assert "error" not in result
    assert result["style"] == "bullets"
    assert result["source_count"] == 1
    assert "Test Document" in result["content"]


def test_summarize_document_missing_file():
    from brain.agent.toolsets.research import _summarize_document

    class MockRegistry:
        pass

    result = _summarize_document(MockRegistry(), {"path": "/nonexistent/file.md"})
    assert "error" in result


def test_summarize_document_no_input():
    from brain.agent.toolsets.research import _summarize_document

    class MockRegistry:
        pass

    result = _summarize_document(MockRegistry(), {})
    assert "error" in result


def test_compare_sources_needs_two(tmp_path):
    from brain.agent.toolsets.research import _compare_sources

    doc = tmp_path / "single.md"
    doc.write_text("only one")

    class MockRegistry:
        pass

    result = _compare_sources(MockRegistry(), {"paths": [str(doc)]})
    assert "error" in result
    assert "at least 2" in result["error"]


def test_compare_sources_two_files(tmp_path):
    from brain.agent.toolsets.research import _compare_sources

    f1 = tmp_path / "a.md"
    f1.write_text("Document A content")
    f2 = tmp_path / "b.md"
    f2.write_text("Document B content")

    class MockRegistry:
        pass

    result = _compare_sources(
        MockRegistry(),
        {
            "paths": [str(f1), str(f2)],
            "criteria": ["themes", "tone"],
        },
    )
    assert "error" not in result
    assert result["source_count"] == 2
    assert result["criteria"] == ["themes", "tone"]


def test_generate_report(tmp_path):
    from brain.agent.toolsets.research import _generate_report

    class MockSettings:
        class paths:
            vault = tmp_path / "vault"

    class MockRegistry:
        settings = MockSettings()

    result = _generate_report(
        MockRegistry(),
        {
            "title": "Test Report",
            "content": "Some findings here.",
        },
    )
    assert "error" not in result
    assert result["title"] == "Test Report"
    out_path = Path(result["path"])
    assert out_path.exists()
    content = out_path.read_text()
    assert "# Test Report" in content
    assert "Some findings here." in content

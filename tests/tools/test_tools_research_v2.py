"""Tests for SOTA research toolset additions (web_search, fact_check, extract_citations, evidence_strength, annotate)."""  # noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def registry_mock():
    mock = MagicMock()
    r1 = MagicMock()
    r1.source_path = "vault/doc1.md"
    r1.content = "Python is a programming language created in 2024-01-15. It is widely used."
    r1.score = 0.9
    r2 = MagicMock()
    r2.source_path = "vault/doc2.md"
    r2.content = "JavaScript is not Python. They are different languages."
    r2.score = 0.7
    mock.retriever.search.return_value = [r1, r2]
    return mock


@pytest.fixture
def md_file(tmp_path: Path) -> Path:
    content = (
        "# Research Notes\n\n"
        "See [Wikipedia](https://en.wikipedia.org/wiki/Python) for details.\n"
        "Also check [PEP 8](https://peps.python.org/pep-0008/).\n\n"
        "Reference doi:10.1234/test.5678 for the paper.\n\n"
        "[^1]: This is a footnote reference.\n"
        "[^2]: Another footnote with https://example.com/raw-url in it.\n"
    )
    f = tmp_path / "notes.md"
    f.write_text(content)
    return f


# ---------------------------------------------------------------------------
# web_search
# ---------------------------------------------------------------------------


class TestWebSearch:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.research import _web_search

        return _web_search(registry, kwargs)

    def test_success(self, registry_mock):
        result_obj = MagicMock()
        result_obj.title = "Python.org"
        result_obj.url = "https://python.org"
        result_obj.snippet = "The official Python website."
        registry_mock.web_search_client.search.return_value = [result_obj]
        result = self._call(registry_mock, query="Python")
        assert result["count"] == 1
        assert result["results"][0]["title"] == "Python.org"

    def test_no_client(self):
        registry = MagicMock(spec=[])  # no web_search_client
        from brain.agent.toolsets.research import _web_search

        result = _web_search(registry, {"query": "test"})
        assert "error" in result
        assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in result["error"]

    def test_missing_query(self, registry_mock):
        result = self._call(registry_mock, query="")
        assert "error" in result


# ---------------------------------------------------------------------------
# fact_check
# ---------------------------------------------------------------------------


class TestFactCheck:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.research import _fact_check

        return _fact_check(registry, kwargs)

    def test_supporting_evidence(self, registry_mock):
        result = self._call(registry_mock, claim="Python is a programming language")
        assert result["sources_checked"] == 2
        assert len(result["supporting_evidence"]) >= 1

    def test_contradicting_evidence(self, registry_mock):
        result = self._call(registry_mock, claim="Python is not a language")
        # doc2 has "not" and overlaps with claim
        assert "contradicting_evidence" in result

    def test_no_claim(self, registry_mock):
        result = self._call(registry_mock, claim="")
        assert "error" in result

    def test_confidence_range(self, registry_mock):
        result = self._call(registry_mock, claim="Python programming")
        assert 0.0 <= result["confidence"] <= 1.0


# ---------------------------------------------------------------------------
# extract_citations
# ---------------------------------------------------------------------------


class TestExtractCitations:
    def _call(self, **kwargs):
        from brain.agent.toolsets.research import _extract_citations

        return _extract_citations(kwargs)

    def test_extracts_links(self, md_file):
        result = self._call(path=str(md_file))
        assert result["count"] >= 2
        types = {c["type"] for c in result["citations"]}
        assert "markdown_link" in types

    def test_extracts_doi(self, md_file):
        result = self._call(path=str(md_file))
        doi_citations = [c for c in result["citations"] if c["type"] == "doi"]
        assert len(doi_citations) >= 1

    def test_extracts_footnotes(self, md_file):
        result = self._call(path=str(md_file))
        footnotes = [c for c in result["citations"] if c["type"] == "footnote"]
        assert len(footnotes) >= 2

    def test_extracts_urls(self, md_file):
        result = self._call(path=str(md_file))
        urls = [c for c in result["citations"] if c["type"] == "url"]
        # raw URL in footnote should be captured
        assert any("example.com" in c.get("url", "") for c in urls)

    def test_format_counts(self, md_file):
        result = self._call(path=str(md_file))
        assert "markdown_link" in result["formats_detected"]

    def test_file_not_found(self):
        result = self._call(path="/tmp/zzz_no_file.md")
        assert "error" in result


# ---------------------------------------------------------------------------
# evidence_strength
# ---------------------------------------------------------------------------


class TestEvidenceStrength:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.research import _evidence_strength

        return _evidence_strength(registry, kwargs)

    def test_basic_scoring(self, registry_mock):
        result = self._call(registry_mock, thesis="Python is widely used")
        assert 0 <= result["overall_score"] <= 100
        assert "diversity" in result["dimensions"]
        assert "recency" in result["dimensions"]
        assert "specificity" in result["dimensions"]
        assert "consistency" in result["dimensions"]

    def test_with_file_paths(self, registry_mock, tmp_path):
        (tmp_path / "a.md").write_text("Python is great for 2024-01-01 data analysis")
        (tmp_path / "b.md").write_text("Python is used in 2025-01-01 machine learning")
        result = self._call(
            registry_mock,
            thesis="Python is used in data analysis",
            paths=[str(tmp_path / "a.md"), str(tmp_path / "b.md")],
        )
        assert result["sources_analyzed"] >= 2

    def test_no_sources(self):
        registry = MagicMock()
        registry.retriever.search.return_value = []
        from brain.agent.toolsets.research import _evidence_strength

        result = _evidence_strength(registry, {"thesis": "unicorns exist"})
        assert result["overall_score"] == 0.0

    def test_missing_thesis(self, registry_mock):
        result = self._call(registry_mock, thesis="")
        assert "error" in result


# ---------------------------------------------------------------------------
# annotate_document
# ---------------------------------------------------------------------------


class TestAnnotateDocument:
    def _call(self, **kwargs):
        from brain.agent.toolsets.research import _annotate_document

        return _annotate_document(kwargs)

    def test_sidecar_mode(self, tmp_path):
        doc = tmp_path / "doc.md"
        doc.write_text("# Test\n\nSome content.\n")
        result = self._call(
            path=str(doc),
            annotations=[{"type": "highlight", "content": "important", "line": 1}],
        )
        assert result["annotations_added"] == 1
        sidecar = Path(result["sidecar_path"])
        assert sidecar.exists()
        data = json.loads(sidecar.read_text())
        assert len(data) == 1
        assert data[0]["type"] == "highlight"

    def test_sidecar_append(self, tmp_path):
        doc = tmp_path / "doc.md"
        doc.write_text("# Test\n")
        self._call(
            path=str(doc),
            annotations=[{"type": "comment", "content": "first"}],
        )
        result = self._call(
            path=str(doc),
            annotations=[{"type": "tag", "content": "second"}],
        )
        assert result["total_annotations"] == 2

    def test_file_not_found(self):
        result = self._call(
            path="/tmp/zzz_no_file.md", annotations=[{"type": "comment", "content": "x"}]
        )
        assert "error" in result

    def test_empty_annotations(self, tmp_path):
        doc = tmp_path / "doc.md"
        doc.write_text("content")
        result = self._call(path=str(doc), annotations=[])
        assert "error" in result

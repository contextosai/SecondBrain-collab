"""Tests for the `sb research deep` pipeline (brain.research.deep)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from brain.research.deep import (
    DeepResearchBuilder,
    _coerce_sections,
    _parse_json_array,
    _parse_json_object,
    _slugify,
    render_report_markdown,
)
from brain.research.models import DeepCitation, DeepResearchReport
from brain.research.web_search import (
    DuckDuckGoBackend,
    SearchHit,
    WebSearcher,
    _unwrap_ddg_redirect,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class _StubGenResult:
    text: str


@dataclass
class _StubRuntime:
    result: _StubGenResult


def _stub_runtime(text: str) -> _StubRuntime:
    return _StubRuntime(result=_StubGenResult(text=text))


class _RecordingSearcher:
    """A WebSearcher stand-in that returns pre-canned hits."""

    def __init__(self, hits: list[SearchHit]) -> None:
        self._hits = hits
        self.calls: list[tuple[list[str], int, int]] = []

    def search_many(
        self, queries: list[str], *, max_per_query: int = 5, max_total: int = 20
    ) -> list[SearchHit]:
        self.calls.append((list(queries), max_per_query, max_total))
        return self._hits[:max_total]


@dataclass
class _StubFetchResult:
    canonical_url: str
    title: str
    fetched_at: str
    text: str


class _StubPlatformTools:
    """Stand-in for LocalPlatformToolService.web_fetch."""

    def __init__(self, results: dict[str, _StubFetchResult], *, raise_for: set[str] | None = None):
        self.results = results
        self.raise_for = raise_for or set()
        self.fetched: list[str] = []

    def web_fetch(self, request: Any) -> _StubFetchResult:
        self.fetched.append(request.url)
        if request.url in self.raise_for:
            raise RuntimeError("simulated fetch failure")
        if request.url not in self.results:
            raise RuntimeError(f"unexpected url {request.url}")
        return self.results[request.url]


class _NoopEventLog:
    def log_action(self, **_kwargs: Any) -> None:  # pragma: no cover - trivial
        return None


# ---------------------------------------------------------------------------
# slug / parse helpers
# ---------------------------------------------------------------------------


def test_slugify_normalises_topic():
    assert _slugify("Agent Identity & Attestation!") == "agent-identity-attestation"
    assert _slugify("") == "topic"
    assert _slugify("a" * 100).startswith("aaa") and len(_slugify("a" * 100)) == 60


def test_parse_json_array_handles_fences_and_bad_input():
    assert _parse_json_array('```json\n["a", "b"]\n```') == ["a", "b"]
    assert _parse_json_array("not json") == []
    assert _parse_json_array('{"obj": true}') == []  # object isn't an array


def test_parse_json_object_handles_fences_and_bad_input():
    assert _parse_json_object('```\n{"k": 1}\n```') == {"k": 1}
    assert _parse_json_object("not json") == {}
    assert _parse_json_object("[1, 2, 3]") == {}


def test_coerce_sections_filters_invalid_entries():
    sections = _coerce_sections(
        [
            {"heading": "Defs", "body": "Body 1"},
            "not a dict",
            {"heading": "", "body": ""},
            {"body": "Body only"},
        ]
    )
    assert sections == [
        {"heading": "Defs", "body": "Body 1"},
        {"heading": "Untitled", "body": "Body only"},
    ]


# ---------------------------------------------------------------------------
# WebSearcher / DDG backend
# ---------------------------------------------------------------------------


def test_unwrap_ddg_redirect_handles_uddg_param():
    href = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage&rut=abc"
    assert _unwrap_ddg_redirect(href) == "https://example.com/page"


def test_unwrap_ddg_redirect_passes_through_plain_urls():
    assert _unwrap_ddg_redirect("https://example.com/x") == "https://example.com/x"


def test_duckduckgo_backend_returns_empty_on_network_failure(monkeypatch):
    backend = DuckDuckGoBackend()

    def _boom(*_args, **_kwargs):
        raise OSError("network down")

    monkeypatch.setattr("urllib.request.urlopen", _boom)
    assert backend.search("anything") == []


def test_web_searcher_dedups_across_queries():
    hits_q1 = [
        SearchHit(url="https://a.example/1", title="A1", source="stub"),
        SearchHit(url="https://b.example/2", title="B2", source="stub"),
    ]
    hits_q2 = [
        SearchHit(url="https://b.example/2", title="B2-dup", source="stub"),
        SearchHit(url="https://c.example/3", title="C3", source="stub"),
    ]

    class _StubBackend:
        name = "stub"

        def __init__(self) -> None:
            self._answers = {"q1": hits_q1, "q2": hits_q2}

        def search(self, query: str, *, max_results: int = 8) -> list[SearchHit]:
            return self._answers.get(query, [])

    searcher = WebSearcher(backends=[_StubBackend()])
    merged = searcher.search_many(["q1", "q2"], max_per_query=5, max_total=10)
    urls = [h.url for h in merged]
    assert urls == [
        "https://a.example/1",
        "https://b.example/2",
        "https://c.example/3",
    ]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def test_render_report_markdown_has_all_sections():
    report = DeepResearchReport(
        topic="agent identity",
        slug="agent-identity",
        queries=["agent identity definition", "agent identity standards"],
        citations=[
            DeepCitation(
                url="https://x.example/post",
                title="Title X",
                fetched_at="2026-05-16T00:00:00Z",
                char_count=1234,
                snippet="A short snippet.",
            )
        ],
        summary="Summary text.",
        sections=[{"heading": "Definition", "body": "Body refers to [1]."}],
        open_questions=["What is the spec?"],
        backend_names=["duckduckgo"],
        fetched_count=1,
    )
    md = render_report_markdown(report)
    assert "# Deep Research: agent identity" in md
    assert "## Summary" in md and "Summary text." in md
    assert "## Definition" in md and "Body refers to [1]." in md
    assert "## Open Questions" in md and "What is the spec?" in md
    assert "## Search Queries Used" in md and "agent identity definition" in md
    assert "## Sources" in md
    assert "[Title X](https://x.example/post)" in md
    assert "1234 chars" in md
    assert "A short snippet." in md


# ---------------------------------------------------------------------------
# Builder end-to-end (mocked LLM + mocked search + mocked fetch)
# ---------------------------------------------------------------------------


def _make_builder(*, urls: list[str], synthesis: dict[str, Any], queries: list[str]):
    """Construct a DeepResearchBuilder wired entirely to stubs."""
    hits = [SearchHit(url=u, title=f"Title {i}", source="stub") for i, u in enumerate(urls)]
    fetch_results = {
        u: _StubFetchResult(
            canonical_url=u,
            title=f"Title {i}",
            fetched_at="2026-05-16T00:00:00Z",
            text=f"Body text for {u}. " * 30,
        )
        for i, u in enumerate(urls)
    }
    searcher = _RecordingSearcher(hits)
    tools = _StubPlatformTools(fetch_results)

    builder = DeepResearchBuilder(
        provider=object(),  # never called directly — generate_with_prompt is patched
        event_log=_NoopEventLog(),
        settings=object(),
        searcher=searcher,
        platform_tools=tools,
        max_queries=len(queries),
        max_urls=len(urls),
        max_per_query=5,
        per_doc_chars=2000,
    )
    return builder, searcher, tools


def test_research_end_to_end_with_mocks():
    urls = ["https://a.example/x", "https://b.example/y"]
    synthesis = {
        "summary": "Two-sentence summary [1][2].",
        "sections": [
            {"heading": "Definition", "body": "Identity means X [1]."},
            {"heading": "Standards", "body": "Standards Y exist [2]."},
        ],
        "open_questions": ["What about attestation?"],
    }
    queries = ["agent identity definition", "agent identity standards"]
    builder, searcher, tools = _make_builder(urls=urls, synthesis=synthesis, queries=queries)

    call_count = {"n": 0}

    def _fake_generate_with_prompt(*_args, prompt_id: str, **_kwargs):
        call_count["n"] += 1
        if prompt_id == "research.deep.queries":
            return _stub_runtime(json.dumps(queries))
        if prompt_id == "research.deep.synthesis":
            return _stub_runtime(json.dumps(synthesis))
        raise AssertionError(f"unexpected prompt_id {prompt_id}")

    with patch("brain.research.deep.generate_with_prompt", _fake_generate_with_prompt):
        report = builder.research("agent identity")

    assert call_count["n"] == 2
    assert report.queries == queries
    assert report.fetched_count == 2
    assert [c.url for c in report.citations] == urls
    assert report.summary == "Two-sentence summary [1][2]."
    assert [s["heading"] for s in report.sections] == ["Definition", "Standards"]
    assert report.open_questions == ["What about attestation?"]
    assert searcher.calls and searcher.calls[0][0] == queries
    assert tools.fetched == urls


def test_research_falls_back_when_query_expansion_fails():
    builder, searcher, tools = _make_builder(
        urls=["https://only.example/p"],
        synthesis={"summary": "s", "sections": [], "open_questions": []},
        queries=["placeholder"],  # only used to size max_queries via _make_builder
    )
    builder.max_queries = 3  # ensure the 3 fallback queries fit

    def _fake_generate_with_prompt(*_args, prompt_id: str, **_kwargs):
        if prompt_id == "research.deep.queries":
            return _stub_runtime("not json at all")
        return _stub_runtime(json.dumps({"summary": "s", "sections": [], "open_questions": []}))

    with patch("brain.research.deep.generate_with_prompt", _fake_generate_with_prompt):
        report = builder.research("agent identity")

    assert report.queries  # non-empty fallback
    assert "agent identity" in report.queries[0]


def test_research_handles_no_search_hits():
    builder = DeepResearchBuilder(
        provider=object(),
        event_log=_NoopEventLog(),
        settings=object(),
        searcher=_RecordingSearcher([]),
        platform_tools=_StubPlatformTools({}),
    )

    def _fake_generate_with_prompt(*_args, prompt_id: str, **_kwargs):
        if prompt_id == "research.deep.queries":
            return _stub_runtime('["q1", "q2"]')
        raise AssertionError("synthesis prompt should not run when no excerpts")

    with patch("brain.research.deep.generate_with_prompt", _fake_generate_with_prompt):
        report = builder.research("obscure topic")

    assert report.fetched_count == 0
    assert report.citations == []
    assert "No web evidence" in report.summary
    assert report.open_questions  # gap surfaced


def test_research_skips_failed_fetches_and_synthesises_on_remainder():
    urls = ["https://ok.example/a", "https://bad.example/b", "https://ok.example/c"]
    builder, searcher, tools = _make_builder(
        urls=urls,
        synthesis={
            "summary": "OK [1][2].",
            "sections": [{"heading": "X", "body": "x [1]"}],
            "open_questions": [],
        },
        queries=["q"],
    )
    tools.raise_for = {"https://bad.example/b"}

    def _fake_generate_with_prompt(*_args, prompt_id: str, **_kwargs):
        if prompt_id == "research.deep.queries":
            return _stub_runtime('["q"]')
        return _stub_runtime(
            json.dumps(
                {
                    "summary": "OK [1][2].",
                    "sections": [{"heading": "X", "body": "x [1]"}],
                    "open_questions": [],
                }
            )
        )

    with patch("brain.research.deep.generate_with_prompt", _fake_generate_with_prompt):
        report = builder.research("topic")

    assert report.fetched_count == 2
    assert [c.url for c in report.citations] == [
        "https://ok.example/a",
        "https://ok.example/c",
    ]


def test_save_report_writes_markdown_and_logs(tmp_path: Path):
    builder, _, _ = _make_builder(
        urls=["https://x.example/y"],
        synthesis={"summary": "s", "sections": [], "open_questions": []},
        queries=["q"],
    )

    def _fake_generate_with_prompt(*_args, prompt_id: str, **_kwargs):
        if prompt_id == "research.deep.queries":
            return _stub_runtime('["q"]')
        return _stub_runtime(json.dumps({"summary": "s", "sections": [], "open_questions": []}))

    with patch("brain.research.deep.generate_with_prompt", _fake_generate_with_prompt):
        report = builder.research("agent identity")
        path = builder.save_report(report, tmp_path)

    assert path.exists()
    assert path.suffix == ".md"
    text = path.read_text(encoding="utf-8")
    assert "# Deep Research: agent identity" in text
    assert "https://x.example/y" in text
    assert report.report_path == str(path)


def test_research_rejects_empty_topic():
    builder, _, _ = _make_builder(urls=[], synthesis={}, queries=[])
    with pytest.raises(ValueError):
        builder.research("   ")

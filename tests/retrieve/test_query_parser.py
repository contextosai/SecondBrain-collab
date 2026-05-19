"""Tests for query filter DSL parser."""

from datetime import datetime

from brain.retrieve.hybrid import SearchResult
from brain.retrieve.query_parser import (
    apply_filters,
    parse_query,
)


def _make_result(
    content: str = "test content",
    source_path: str = "vault/notes.md",
    heading: str | None = None,
    score: float = 0.5,
) -> SearchResult:
    return SearchResult(
        content=content,
        source_path=source_path,
        anchor=source_path,
        heading=heading,
        score=score,
        source_type="vector",
    )


class TestParseQuery:
    def test_plain_query(self):
        parsed = parse_query("what happened last sprint")
        assert parsed.text == "what happened last sprint"
        assert not parsed.has_filters

    def test_date_filter_after(self):
        parsed = parse_query('meetings dt>"2026-01-01"')
        assert parsed.text == "meetings"
        assert len(parsed.date_filters) == 1
        assert parsed.date_filters[0].after == datetime(2026, 1, 1)
        assert parsed.date_filters[0].before is None

    def test_date_filter_before(self):
        parsed = parse_query('dt<"2026-03-01" project updates')
        assert "project updates" in parsed.text
        assert len(parsed.date_filters) == 1
        assert parsed.date_filters[0].before == datetime(2026, 3, 1)

    def test_date_range(self):
        parsed = parse_query('dt>"2026-01-01" dt<"2026-06-01" reviews')
        assert parsed.text == "reviews"
        assert len(parsed.date_filters) == 2

    def test_relative_date(self):
        parsed = parse_query('dt>"last week" standup notes')
        assert parsed.text == "standup notes"
        assert len(parsed.date_filters) == 1
        assert parsed.date_filters[0].after is not None

    def test_file_filter(self):
        parsed = parse_query('file:"*.md" architecture')
        assert parsed.text == "architecture"
        assert len(parsed.file_filters) == 1
        assert parsed.file_filters[0].pattern == "*.md"

    def test_file_prefix_filter(self):
        parsed = parse_query('file:"meetings/" agenda')
        assert parsed.text == "agenda"
        assert parsed.file_filters[0].pattern == "meetings/"

    def test_tag_filter(self):
        parsed = parse_query("tag:travel recent trips")
        assert parsed.text == "recent trips"
        assert len(parsed.tag_filters) == 1
        assert parsed.tag_filters[0].tag == "travel"

    def test_exclude_term(self):
        parsed = parse_query('-"draft" published articles')
        assert parsed.text == "published articles"
        assert len(parsed.term_filters) == 1
        assert parsed.term_filters[0].term == "draft"
        assert parsed.term_filters[0].exclude is True

    def test_include_term(self):
        parsed = parse_query('+"kubernetes" deployments')
        assert parsed.text == "deployments"
        assert len(parsed.term_filters) == 1
        assert parsed.term_filters[0].term == "kubernetes"
        assert parsed.term_filters[0].exclude is False

    def test_combined_filters(self):
        parsed = parse_query('dt>"2026-01-01" file:"*.md" tag:work -"draft" important stuff')
        assert parsed.text == "important stuff"
        assert len(parsed.date_filters) == 1
        assert len(parsed.file_filters) == 1
        assert len(parsed.tag_filters) == 1
        assert len(parsed.term_filters) == 1


class TestApplyFilters:
    def test_no_filters_passthrough(self):
        parsed = parse_query("plain query")
        candidates = [_make_result(), _make_result(content="other")]
        result = apply_filters(parsed, candidates)
        assert len(result) == 2

    def test_file_glob_filter(self):
        parsed = parse_query('file:"*.md" test')
        candidates = [
            _make_result(source_path="vault/notes.md"),
            _make_result(source_path="vault/data.csv"),
        ]
        result = apply_filters(parsed, candidates)
        assert len(result) == 1
        assert result[0].source_path == "vault/notes.md"

    def test_file_prefix_filter(self):
        parsed = parse_query('file:"meetings/" test')
        candidates = [
            _make_result(source_path="vault/meetings/standup.md"),
            _make_result(source_path="vault/notes/personal.md"),
        ]
        result = apply_filters(parsed, candidates)
        assert len(result) == 1
        assert "meetings" in result[0].source_path

    def test_term_exclude_filter(self):
        parsed = parse_query('-"draft" test')
        candidates = [
            _make_result(content="This is a draft document"),
            _make_result(content="This is published content"),
        ]
        result = apply_filters(parsed, candidates)
        assert len(result) == 1
        assert "published" in result[0].content

    def test_term_include_filter(self):
        parsed = parse_query('+"kubernetes" test')
        candidates = [
            _make_result(content="kubernetes deployment guide"),
            _make_result(content="python web server"),
        ]
        result = apply_filters(parsed, candidates)
        assert len(result) == 1
        assert "kubernetes" in result[0].content

    def test_tag_filter(self):
        parsed = parse_query("tag:travel test")
        candidates = [
            _make_result(content="Travel plans for summer vacation"),
            _make_result(content="Quarterly business review"),
        ]
        result = apply_filters(parsed, candidates)
        assert len(result) == 1
        assert "travel" in result[0].content.lower()

    def test_date_filter_after(self):
        parsed = parse_query('dt>"2026-06-01" test')
        candidates = [
            _make_result(content="Meeting on 2026-07-15 about roadmap"),
            _make_result(content="Meeting on 2026-01-10 about planning"),
        ]
        result = apply_filters(parsed, candidates)
        assert len(result) == 1
        assert "2026-07-15" in result[0].content

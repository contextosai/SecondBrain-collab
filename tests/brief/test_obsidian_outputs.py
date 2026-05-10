"""Daily + weekly briefs must emit Obsidian-friendly markdown.

* No code-fence wrapper that breaks rendering.
* YAML frontmatter that the Properties view can read.
* Recognisable tag (`sb/brief/daily` or `sb/brief/weekly`).
* Weekly brief: knowledge-gap evidence rendered as wikilinks.
"""

from __future__ import annotations

from pathlib import Path

from brain.brief.render import render_week
from brain.cli.today_cmd import _write_today_brief


def test_daily_brief_emits_frontmatter_and_no_code_fence(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SB_VAULT_DIR", str(tmp_path / "vault"))
    (tmp_path / "vault").mkdir()
    from brain.config import reset_settings

    reset_settings()

    ctx = {
        "pending_actions": [{"id": "abc", "description": "x"}],
        "connections": [{"source_title": "A", "target_title": "B", "why": "link"}],
        "pattern": {"insights": ["something"], "sample_topics": []},
        "open_question": {"question": "What's blocking the migration?", "source": "open_loop"},
    }
    path_str = _write_today_brief("PENDING ACTIONS (1)\n  abc x", ctx=ctx)
    body = Path(path_str).read_text(encoding="utf-8")

    # Frontmatter present and well-formed.
    assert body.startswith("---\n")
    assert "type: brief\nbrief_type: daily" in body
    assert "tags: [sb/brief/daily]" in body
    assert "pending_actions: 1" in body
    assert "connections: 1" in body
    assert "pattern_clusters: 1" in body

    # Open question lifted to a callout block.
    assert "> **Open question:** What's blocking the migration?" in body

    # CRITICAL: no triple-backtick code-fence wrapping the brief body.
    assert "```" not in body, "brief must not be wrapped in a code fence"
    reset_settings()


def test_daily_brief_works_without_ctx(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SB_VAULT_DIR", str(tmp_path / "vault"))
    (tmp_path / "vault").mkdir()
    from brain.config import reset_settings

    reset_settings()

    path_str = _write_today_brief("body")
    body = Path(path_str).read_text(encoding="utf-8")
    assert body.startswith("---\n")
    assert "pending_actions: 0" in body
    assert "```" not in body
    reset_settings()


def test_weekly_brief_emits_frontmatter_and_evidence_wikilinks():
    md = render_week(
        {
            "window_days": 7,
            "emerging_thesis": {
                "thesis": "Test thesis.",
                "top_themes": ["alpha", "beta"],
                "event_count": 12,
            },
            "contradictions": [
                {
                    "description": "A vs B",
                    "severity": 0.7,
                    "memory_a": "m1",
                    "memory_b": "m2",
                }
            ],
            "knowledge_gaps": [
                {
                    "topic": "lakehouse",
                    "why": "no decision",
                    "evidence": ["vault/01_projects/data/migration.md:42"],
                }
            ],
        }
    )

    # Frontmatter
    assert md.startswith("---\n")
    assert "brief_type: weekly" in md
    assert "tags: [sb/brief/weekly]" in md
    assert "window_days: 7" in md
    assert "contradiction_count: 1" in md
    assert "knowledge_gap_count: 1" in md
    assert "event_count: 12" in md

    # Wikilink to the source line for the knowledge gap.
    assert "[[vault/01_projects/data/migration.md#L42|migration.md:42]]" in md

    # Memory IDs surfaced inline next to contradictions.
    assert "(memories: m1, m2)" in md

    # Body sections still present.
    assert "## Emerging thesis" in md
    assert "## Contradictions" in md
    assert "## Knowledge gaps" in md


def test_weekly_brief_handles_empty_evidence_gracefully():
    md = render_week({})
    assert "## Emerging thesis" in md
    assert "_(no thesis surfaced — corpus too small)_" in md
    assert "_No unresolved tensions tracked._" in md
    assert "_No gaps surfaced._" in md
    # Frontmatter still emitted so the file is queryable.
    assert md.startswith("---\n")
    assert "brief_type: weekly" in md

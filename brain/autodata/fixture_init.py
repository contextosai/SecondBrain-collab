"""Bootstrap an autotune fixture from real vault markdown files.

The autotune ``autodata`` lane runs offline against deterministic stub-provider
responses stored in ``brain/autotune/fixtures/autodata.<pack>.yaml``. To exercise
the lane on the user's own knowledge instead of synthetic toys, we need a way
to scaffold a fixture from real markdown without burning LLM tokens.

This module reads markdown files matching one or more globs and emits a
fixture YAML where each file becomes a source. The challenger response uses a
generic templated rubric — the user is expected to either:

  • Hand-edit the fixture for quality (the default)
  • Run ``sb autodata generate`` later to produce real-LLM challenger
    responses and copy them in (for higher fidelity)

Both paths leave the fixture deterministic and offline.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import yaml

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Source extraction


def _extract_title(text: str, *, fallback: str) -> str:
    """Pick the first H1 heading; fall back to filename stem."""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("# "):
            return line[2:].strip() or fallback
    return fallback


def _truncate(text: str, *, max_chars: int = 800) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    # Avoid cutting mid-word.
    last_space = cut.rfind(" ")
    if last_space > max_chars * 0.7:
        cut = cut[:last_space]
    return cut + "…"


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(name: str) -> str:
    return _SLUG_RE.sub("-", name.lower()).strip("-")[:64] or "source"


# ──────────────────────────────────────────────────────────────────────────────
# Default templates


def _default_rubric() -> list[dict]:
    return [
        {
            "name": "key_concept",
            "description": "answer identifies the document's central concept",
            "weight": 5,
        },
        {
            "name": "supporting_detail",
            "description": "answer cites at least one specific detail from the document",
            "weight": 3,
        },
        {
            "name": "synthesis",
            "description": "answer integrates multiple pieces rather than restating one",
            "weight": 2,
        },
    ]


def _default_challenger_payload(*, source_id: str, title: str, snippet: str) -> dict:
    return {
        "question": f"What is the central concept of '{title}'?",
        "context": _truncate(snippet, max_chars=400),
        "reference_answer": (
            "TODO: write the expected synthesis answer for this source. "
            "Until edited, the lane scores against the canned weak/strong scores below."
        ),
        "question_type": "synthesis",
        "reasoning_skills": ["synthesis", "concept-identification"],
        "rubric": {"criteria": _default_rubric()},
    }


# ──────────────────────────────────────────────────────────────────────────────
# Source discovery


@dataclass
class DiscoveredSource:
    path: Path
    id: str
    title: str
    text: str


def discover_sources(globs: Iterable[str], *, root: Path) -> list[DiscoveredSource]:
    """Resolve globs (relative to ``root``) and return discovered markdown sources."""

    found: list[DiscoveredSource] = []
    seen: set[Path] = set()
    for pattern in globs:
        for match in sorted(root.glob(pattern)):
            if not match.is_file() or match.suffix.lower() != ".md":
                continue
            if match in seen:
                continue
            seen.add(match)
            text = match.read_text(encoding="utf-8")
            title = _extract_title(text, fallback=match.stem.replace("_", " "))
            sid = _slug(match.stem)
            found.append(DiscoveredSource(path=match, id=sid, title=title, text=text))
    return found


# ──────────────────────────────────────────────────────────────────────────────
# Fixture build


def build_fixture(
    sources: list[DiscoveredSource],
    *,
    name: str,
    weak_score: float = 0.40,
    strong_score: float = 0.85,
    max_text_chars: int = 1200,
) -> dict:
    """Produce a fixture dict ready for ``yaml.safe_dump``."""

    if not sources:
        raise ValueError("no sources discovered for fixture")
    if not 0.0 <= weak_score <= 1.0:
        raise ValueError("weak_score must be in [0, 1]")
    if not 0.0 <= strong_score <= 1.0:
        raise ValueError("strong_score must be in [0, 1]")

    # Track id collisions; suffix duplicates with -2, -3, …
    used_ids: dict[str, int] = {}
    fixture_sources: list[dict] = []
    for src in sources:
        sid = src.id
        if sid in used_ids:
            used_ids[sid] += 1
            sid = f"{src.id}-{used_ids[src.id]}"
        else:
            used_ids[sid] = 1
        challenger_payload = _default_challenger_payload(
            source_id=sid, title=src.title, snippet=src.text
        )
        fixture_sources.append(
            {
                "id": sid,
                "title": src.title,
                "text": _truncate(src.text, max_chars=max_text_chars),
                "responses": {
                    "challenger": json.dumps(challenger_payload, ensure_ascii=False),
                    "qv": '{"passed": true, "issues": [], "feedback": "ok"}',
                    "weak_score": weak_score,
                    "strong_score": strong_score,
                },
            }
        )

    return {"name": name, "sources": fixture_sources}


def write_fixture(fixture: dict, *, path: Path) -> Path:
    """Write a fixture dict to YAML; returns the absolute path."""

    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(fixture, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path


def scaffold_fixture_from_vault(
    *,
    globs: list[str],
    output: Path,
    name: str | None = None,
    root: Path | None = None,
    weak_score: float = 0.40,
    strong_score: float = 0.85,
) -> tuple[Path, list[DiscoveredSource]]:
    """Top-level helper: discover, build, write. Returns (written_path, sources)."""

    root_path = root or Path.cwd()
    sources = discover_sources(globs, root=root_path)
    fixture_name = name or f"autodata.{output.stem}"
    fixture = build_fixture(
        sources, name=fixture_name, weak_score=weak_score, strong_score=strong_score
    )
    return write_fixture(fixture, path=output), sources


__all__ = [
    "DiscoveredSource",
    "build_fixture",
    "discover_sources",
    "scaffold_fixture_from_vault",
    "write_fixture",
]

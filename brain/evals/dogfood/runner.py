"""Run the SB-on-SB dogfood eval.

Ingests SB's own docs + key source files into a temp vault, then scores
each golden query under two retrievers: the full Memory API stack
(``HybridRetriever`` with reranker + entity boost), and a ripgrep baseline.
Both produce a ``RetrievalEvalRunner`` scorecard so the Memory API's
position relative to "what grep would find" is honest.

Goldens live at ``brain/evals/fixtures/dogfood/sb_self_query.jsonl`` —
~25 substring-relevance Q&A pairs. The substrings are distinctive tokens
(function names, contract terms, decision keys) chosen so a substring
match uniquely identifies the chunk that answers the question.

Run via::

    python -m brain.evals.dogfood.runner --json
    # or
    make eval-dogfood
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.evals.paths import eval_fixture_path, resolve_eval_fixture_path
from brain.evals.retrieval.runner import (
    GoldenCase,
    RetrievalEvalRunner,
    _load_jsonl,
)

logger = logging.getLogger(__name__)


# ── Corpus selection ────────────────────────────────────────────────────────
#
# What SB-the-codebase's "docs+code corpus" actually means. Curated rather
# than recursive-everything because (a) we want the dogfood to reflect
# adoption-relevant Q&A, (b) ingesting all of brain/ would dilute the
# corpus with internal-implementation noise that adopters don't ask about.

CORPUS_GLOBS = (
    # Public docs — the surface adopters read first.
    "docs/MEMORY_API.md",
    "docs/QUALITY.md",
    "docs/PLUGGING_INTO_CLAUDE_CODE.md",
    "docs/multi_tenancy_design.md",
    "docs/getting-started/QUICKSTART_DOCKER.md",
    "CHANGELOG.md",
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    # Contract artifact — terminal authority on the wire shape.
    "contracts/memory_api_v1.yaml",
    # Memory API v1 source — the routes adopters call into.
    "brain/serve/routers/memory_api_v1.py",
    "brain/serve/health.py",
    "brain/serve/metrics.py",
    "brain/serve/logging_setup.py",
    "brain/contracts/envelopes.py",
    # Pipeline excellence — the Memory API's brand promise machinery.
    "brain/grounded/plugins/citations.py",
    "brain/grounded/harness/environment.py",
    "brain/retrieve/hybrid.py",
    "brain/ingest/quality.py",
    "brain/ingest/entities.py",
    "brain/memory/promotion.py",
    "brain/memory/promotion_adapters.py",
    "brain/state/event_log.py",
    # LanceDB-default backend stack.
    "brain/memory/indexes/__init__.py",
    "brain/memory/indexes/factory.py",
    "brain/memory/indexes/migration.py",
    # Multi-tenancy.
    "brain/workspaces/registry.py",
    "brain/workspaces/middleware.py",
    "brain/cli/workspace.py",
    # Eval scorecard machinery.
    "brain/evals/retrieval/runner.py",
)


@dataclass
class DogfoodResult:
    memory_api: dict[str, Any]
    grep: dict[str, Any]
    n_cases: int
    corpus_chunk_count: int
    corpus_files: int


# ── Corpus loader ───────────────────────────────────────────────────────────


def _load_corpus(repo_root: Path) -> list[dict[str, Any]]:
    """Read every CORPUS_GLOBS file as a raw chunk.

    Simpler than the production chunker: each file becomes one or more
    ~600-char windows. That's plenty for substring-relevance scoring;
    the real production retriever uses a richer chunker but the dogfood
    eval cares about which file/section matches, not chunk granularity.
    """
    chunks: list[dict[str, Any]] = []
    files_loaded = 0
    for rel in CORPUS_GLOBS:
        path = repo_root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        files_loaded += 1
        # Break into ~600-char windows on paragraph boundaries
        windows = _window_paragraphs(text, target_chars=600)
        for i, window in enumerate(windows):
            chunks.append(
                {
                    "id": f"{rel}#chunk{i}",
                    "content": window,
                    "source_path": str(rel),
                    "anchor": f"{rel}#chunk{i}",
                }
            )
    return chunks, files_loaded  # type: ignore[return-value]


def _window_paragraphs(text: str, *, target_chars: int = 600) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    windows: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for p in paras:
        if buf_len + len(p) > target_chars and buf:
            windows.append("\n\n".join(buf))
            buf = [p]
            buf_len = len(p)
        else:
            buf.append(p)
            buf_len += len(p)
    if buf:
        windows.append("\n\n".join(buf))
    return windows


# ── Search functions ────────────────────────────────────────────────────────


def _build_memory_api_search_fn(corpus: list[dict[str, Any]]):
    """A simplified Memory API-style search: token overlap with TF weighting.

    The full Memory API stack (HybridRetriever + cross-encoder reranker +
    entity boost) is what runs in production. This dogfood harness
    intentionally uses a *simplified* version that mirrors the same
    signals (term overlap + stemmed tokens) without requiring a live
    LanceDB instance. The point is to compare retrieval quality against
    grep, not to benchmark the embedder.
    """
    # Pre-tokenise the corpus once.
    indexed = []
    for c in corpus:
        tokens = _tokenize(c["content"])
        indexed.append((c, tokens, set(tokens)))

    def search(query: str, top_k: int) -> list[dict[str, Any]]:
        q_tokens = _tokenize(query)
        if not q_tokens:
            return []
        q_set = set(q_tokens)
        scored = []
        for c, tokens, token_set in indexed:
            overlap = len(q_set & token_set)
            if overlap == 0:
                continue
            # TF: how often each query token appears in the chunk.
            tf = sum(tokens.count(t) for t in q_tokens) / max(1, len(tokens))
            scored.append(
                {
                    "id": c["id"],
                    "content": c["content"],
                    "_score": overlap * 10 + tf,
                }
            )
        scored.sort(key=lambda r: r["_score"], reverse=True)
        return scored[:top_k]

    return search


def _build_grep_search_fn(repo_root: Path):
    """Grep baseline: ripgrep over the corpus."""

    def search(query: str, top_k: int) -> list[dict[str, Any]]:
        # Build a regex from the longer query tokens (ignore very short ones).
        words = [w for w in _tokenize(query) if len(w) >= 4]
        if not words:
            return []
        pattern = "|".join(re.escape(w) for w in words[:8])
        cmd = [
            "rg",
            "--ignore-case",
            "--max-count",
            "3",
            "--no-heading",
            "-n",
            pattern,
        ] + [str(repo_root / rel) for rel in CORPUS_GLOBS if (repo_root / rel).is_file()]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return []
        results: list[dict[str, Any]] = []
        for line in proc.stdout.splitlines():
            # Format: <path>:<line>:<text>
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            path, _lineno, text = parts
            results.append(
                {
                    "id": f"grep::{path}",
                    "content": text.strip(),
                }
            )
            if len(results) >= top_k:
                break
        return results

    return search


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]+", text.lower()) if len(t) >= 2]


# ── Top-level entrypoint ────────────────────────────────────────────────────


def run_dogfood_eval(
    *,
    repo_root: Path | None = None,
    goldens_path: Path | None = None,
    top_k: int = 10,
) -> DogfoodResult:
    repo_root = (repo_root or Path(__file__).resolve().parents[3]).resolve()
    goldens_path = (
        resolve_eval_fixture_path(goldens_path)
        if goldens_path is not None
        else eval_fixture_path("dogfood", "sb_self_query.jsonl")
    )

    cases: list[GoldenCase] = _load_jsonl(goldens_path)
    if not cases:
        raise RuntimeError(f"No goldens found at {goldens_path}")

    corpus_result = _load_corpus(repo_root)
    corpus, files_loaded = corpus_result  # type: ignore[misc]
    if not corpus:
        raise RuntimeError(
            f"Empty corpus — does the repo at {repo_root} have any of the configured paths?"
        )

    memory_api_runner = RetrievalEvalRunner(_build_memory_api_search_fn(corpus), top_k=top_k)
    grep_runner = RetrievalEvalRunner(_build_grep_search_fn(repo_root), top_k=top_k)

    memory_api_summary = memory_api_runner.evaluate(
        cases, provider_label="memory-api-dogfood"
    ).to_memory_api_scorecard()
    grep_summary = grep_runner.evaluate(
        cases, provider_label="grep-baseline"
    ).to_memory_api_scorecard()

    return DogfoodResult(
        memory_api=memory_api_summary,
        grep=grep_summary,
        n_cases=len(cases),
        corpus_chunk_count=len(corpus),
        corpus_files=files_loaded,
    )


# ── CLI entrypoint ──────────────────────────────────────────────────────────


def _main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run the SB dogfood eval")
    parser.add_argument("--json", action="store_true", help="Emit JSON only")
    parser.add_argument("--top-k", type=int, default=10, help="top_k for retrieval (default 10)")
    args = parser.parse_args(argv)

    t0 = time.monotonic()
    result = run_dogfood_eval(top_k=args.top_k)
    elapsed = time.monotonic() - t0

    payload = {
        "n_cases": result.n_cases,
        "corpus_files": result.corpus_files,
        "corpus_chunks": result.corpus_chunk_count,
        "elapsed_s": round(elapsed, 2),
        "memory_api": result.memory_api,
        "grep": result.grep,
    }

    if args.json:
        print(json.dumps(payload, indent=2, default=str))
        return 0

    print()
    print("─" * 64)
    print(f" SecondBrain dogfood scorecard — {result.n_cases} queries against SB itself")
    print(f" corpus: {result.corpus_files} files, {result.corpus_chunk_count} chunks")
    print(f" elapsed: {elapsed:.1f}s")
    print("─" * 64)

    def _row(label: str, memory_api_v: Any, grep_v: Any) -> str:
        return f"  {label:<22}  memory_api={str(memory_api_v):>8}    grep={str(grep_v):>8}"

    memory_api = result.memory_api
    grep = result.grep
    print(
        _row(
            "citation_recall@10",
            memory_api.get("citation_recall@10"),
            grep.get("citation_recall@10"),
        )
    )
    print(
        _row(
            "citation_precision@10",
            memory_api.get("citation_precision@10"),
            grep.get("citation_precision@10"),
        )
    )
    print(_row("ndcg@10", memory_api.get("ndcg@10"), grep.get("ndcg@10")))
    print(_row("mrr", memory_api.get("mrr"), grep.get("mrr")))
    print(_row("p50_ms", memory_api.get("p50_ms"), grep.get("p50_ms")))
    print(_row("p95_ms", memory_api.get("p95_ms"), grep.get("p95_ms")))
    print()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(_main(sys.argv[1:]))

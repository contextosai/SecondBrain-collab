"""`sb embeddings` — list providers, benchmark, and migrate the index.

Subcommands
-----------
    sb embeddings list                  — show all known providers + active selection
    sb embeddings probe                 — encode a tiny sample with the active provider
    sb embeddings benchmark             — run retrieval evals against each available provider
    sb embeddings migrate --to <name>   — re-encode existing collections under a new provider
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from brain.evals.paths import repo_relative_eval_fixture_path, resolve_eval_fixture_path

console = Console()

_PROVIDERS = [
    ("voyage", "Voyage AI (voyage-3-large, MRL)", "VOYAGE_API_KEY"),
    ("openai", "OpenAI (text-embedding-3-large, MRL)", "OPENAI_API_KEY"),
    ("cohere", "Cohere (embed-v4.0, doc/query input_type)", "COHERE_API_KEY"),
    ("jina", "Jina (jina-embeddings-v3, task-aware, MRL)", "JINA_API_KEY"),
    ("bge-m3", "Local BGE-M3 (1024-dim, multilingual)", "(local)"),
    ("st", "sentence-transformers (config default)", "(local)"),
    ("ollama", "Ollama daemon (local-first)", "SB_OLLAMA_EMBED_MODEL"),
    ("hash", "Deterministic hash fallback", "(always available)"),
]


def register(app: typer.Typer) -> None:
    @app.command("list")
    def list_providers() -> None:
        """List all known embedding providers and the active selection."""
        active = (os.environ.get("SB_EMBED_PROVIDER") or "auto").strip().lower()
        table = Table(title="Embedding providers", show_lines=False)
        table.add_column("name")
        table.add_column("description")
        table.add_column("env / setup")
        table.add_column("available")
        for name, desc, env_key in _PROVIDERS:
            available = "yes"
            if env_key.startswith("(") or env_key == "(always available)":
                available = "yes"
            elif env_key in {"SB_OLLAMA_EMBED_MODEL"}:
                available = "yes" if os.environ.get(env_key) else "—"
            else:
                available = "yes" if os.environ.get(env_key) else "—"
            marker = "★ " if active == name else "  "
            table.add_row(marker + name, desc, env_key, available)
        console.print(table)
        console.print(f"\nActive selector: SB_EMBED_PROVIDER={active!r}")

    @app.command("probe")
    def probe(
        text: str = typer.Argument("hello world", help="Sample text to encode"),
    ) -> None:
        """Encode a sample with the active provider and print metadata."""
        from brain.providers.embedding_factory import build_embedding_backend

        backend = build_embedding_backend()
        vec = backend.encode([text])
        info = {
            "provider_class": type(backend).__name__,
            "mode": getattr(backend, "mode", "?"),
            "model_name": getattr(backend, "model_name", "?"),
            "dimension": len(vec[0]) if vec else 0,
            "max_batch": getattr(backend, "max_batch", "?"),
            "supports_matryoshka": getattr(backend, "supports_matryoshka", False),
        }
        console.print_json(data=info)

    @app.command("benchmark")
    def benchmark(
        goldens: Path = typer.Option(
            repo_relative_eval_fixture_path("retrieval", "seed_goldens.jsonl"),
            "--goldens",
            help="JSONL file with retrieval goldens",
        ),
        memory_fixture: Path | None = typer.Option(
            None,
            "--memory-fixture",
            help=(
                "Memory benchmark JSON/JSONL/directory. Converts LoCoMo, LongMemEval, "
                "BEAM, or synthetic cases into embedding retrieval goldens."
            ),
        ),
        memory_suite: str = typer.Option(
            "auto",
            "--memory-suite",
            help="Memory fixture suite: auto|synthetic|locomo|longmemeval|beam",
        ),
        max_cases: int | None = typer.Option(
            None,
            "--max-cases",
            min=1,
            help="Limit memory-fixture cases for large public benchmark tiers.",
        ),
        providers: str = typer.Option(
            "auto",
            "--providers",
            help="Comma-separated list of providers to compare, or 'auto' for all available",
        ),
        top_k: int = typer.Option(10, "--top-k"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Compare providers on retrieval or memory benchmark goldens.

        For each provider: builds an in-memory embedding index over either
        JSONL retrieval substrings or memory benchmark conversation turns,
        runs the goldens through it, and prints recall@5/10, nDCG@10, MRR,
        index latency, and p95 query latency.
        """
        from brain.evals.retrieval import RetrievalEvalRunner
        from brain.evals.retrieval.runner import _load_jsonl
        from brain.providers.embedding_factory import build_embedding_backend
        from brain.providers.embeddings.base import ProviderUnavailable

        benchmark_suite = "retrieval.jsonl"
        if memory_fixture is not None:
            cases, corpus_items, benchmark_suite = _memory_fixture_to_goldens(
                memory_fixture,
                suite=memory_suite,
                max_cases=max_cases,
            )
            benchmark_source = str(memory_fixture)
        else:
            goldens = resolve_eval_fixture_path(goldens)
            benchmark_source = str(goldens)
            cases = _load_jsonl(goldens)
            corpus_items = _jsonl_corpus_items(cases)
        if not cases:
            console.print(f"[red]No goldens found at {benchmark_source}[/red]")
            raise typer.Exit(1)
        if not corpus_items:
            console.print(f"[red]No corpus items could be built from {benchmark_source}[/red]")
            raise typer.Exit(1)

        names = (
            [p.strip() for p in providers.split(",") if p.strip()]
            if providers != "auto"
            else ["voyage", "openai", "cohere", "jina", "bge-m3", "st", "hash"]
        )

        rows: list[dict] = []
        for name in names:
            try:
                backend = build_embedding_backend(provider=name)
            except (ProviderUnavailable, ValueError) as exc:
                console.print(f"[dim]skip {name}: {exc}[/dim]")
                continue
            except Exception as exc:
                console.print(f"[yellow]skip {name}: {exc}[/yellow]")
                continue

            # Tiny in-memory index over the benchmark corpus itself. For
            # memory fixtures the corpus is every conversation turn; for
            # legacy JSONL goldens it stays the prior substring-based corpus.
            try:
                index_start = time.monotonic()
                doc_vecs = backend.encode(
                    [content for _, content in corpus_items],
                    input_type="document",
                )
                index_latency_ms = (time.monotonic() - index_start) * 1000.0
            except Exception as exc:
                console.print(f"[yellow]{name}: encode failed: {exc}[/yellow]")
                continue

            search_fn = _embedding_search_fn(backend, corpus_items, doc_vecs)

            runner = RetrievalEvalRunner(search_fn, top_k=top_k)
            res = runner.evaluate(cases, provider_label=name)
            summary = res.to_summary()
            summary.update(
                {
                    "benchmark_source": benchmark_source,
                    "benchmark_suite": benchmark_suite,
                    "corpus_items": len(corpus_items),
                    "index_latency_ms": round(index_latency_ms, 1),
                    "embedding_mode": str(getattr(backend, "mode", name)),
                    "embedding_model": str(getattr(backend, "model_name", "")),
                    "embedding_dimension": int(getattr(backend, "dimension", 0) or 0),
                }
            )
            rows.append(summary)

        if json_out:
            console.print_json(data=rows)
            return

        if not rows:
            console.print("[red]No providers were successfully benchmarked[/red]")
            raise typer.Exit(1)

        table = Table(
            title=(
                f"Embedding benchmark — {benchmark_suite}, "
                f"{len(cases)} cases, {len(corpus_items)} corpus items, top_k={top_k}"
            )
        )
        for col in (
            "provider",
            "recall@5",
            "recall@10",
            "ndcg@10",
            "mrr",
            "index_ms",
            "latency_ms_p50",
            "latency_ms_p95",
        ):
            table.add_column(col)
        for row in rows:
            table.add_row(
                str(row["provider"]),
                f"{row['recall@5']:.3f}",
                f"{row['recall@10']:.3f}",
                f"{row['ndcg@10']:.3f}",
                f"{row['mrr']:.3f}",
                f"{row['index_latency_ms']:.1f}",
                f"{row['latency_ms_p50']:.1f}",
                f"{row['latency_ms_p95']:.1f}",
            )
        console.print(table)

    @app.command("migrate")
    def migrate(
        to: str = typer.Option(
            ..., "--to", help="Target provider (voyage|openai|cohere|jina|bge-m3|st|ollama|hash)"
        ),
        confirm: bool = typer.Option(False, "--yes", help="Skip confirmation prompt"),
    ) -> None:
        """Re-encode all known collections under the target provider.

        Recreates the chunk + memory + source-evidence Chroma collections
        with the target provider's native dimension. Existing indexed
        documents are dropped — re-run ``sb context index`` and
        ``sb ingest`` after migration to repopulate.
        """
        from brain.providers.embedding_factory import build_embedding_backend

        os.environ["SB_EMBED_PROVIDER"] = to
        try:
            backend = build_embedding_backend(provider=to)
        except Exception as exc:
            console.print(f"[red]Cannot initialise provider {to!r}: {exc}[/red]")
            raise typer.Exit(1)

        sample = backend.encode(["dim probe"])
        new_dim = len(sample[0]) if sample else 0
        console.print(
            f"Target provider: [bold]{to}[/bold] ({type(backend).__name__}, dim={new_dim})"
        )

        if not confirm:
            ok = typer.confirm(
                "This will DROP and recreate the chunk, memory, and source-evidence "
                "Chroma collections. Continue?"
            )
            if not ok:
                raise typer.Exit(0)

        from brain.runtime.service_factory import get_vector_store

        store = get_vector_store()
        before = store.count()
        store.clear_all()
        console.print(f"chunk store: dropped {before} rows")

        # Memory + source-evidence indices recreate lazily on next access via
        # _ensure_collection_dim. To be explicit, also delete their collections.
        try:
            from brain.config import get_settings

            settings = get_settings()
            persist_dir = Path(settings.paths.state) / "chroma"
            try:
                import chromadb
                from chromadb.config import Settings as ChromaSettings

                client = chromadb.PersistentClient(
                    path=str(persist_dir), settings=ChromaSettings(anonymized_telemetry=False)
                )
                for col_name in ("secondbrain_memories", "secondbrain_source_evidence"):
                    try:
                        client.delete_collection(name=col_name)
                        console.print(f"dropped {col_name}")
                    except Exception:
                        pass
            except Exception:
                pass
        except Exception:
            pass

        console.print(
            "[green]Migration complete.[/green] "
            "Re-run [bold]sb context index[/bold] and [bold]sb ingest <path>[/bold] "
            "to repopulate."
        )


def _jsonl_corpus_items(cases: list[Any]) -> list[tuple[str, str]]:
    corpus: list[str] = []
    for case in cases:
        corpus.extend(case.relevant_substrings or [])
    corpus = list(dict.fromkeys(corpus)) or [case.query for case in cases]
    return [(content, content) for content in corpus]


def _memory_fixture_to_goldens(
    path: Path,
    *,
    suite: str,
    max_cases: int | None,
) -> tuple[list[Any], list[tuple[str, str]], str]:
    from brain.evals.memory import infer_memory_benchmark_suite, load_cases
    from brain.evals.retrieval import GoldenCase

    resolved_suite = suite.strip().lower()
    if resolved_suite == "auto":
        try:
            resolved_suite = infer_memory_benchmark_suite(path)
        except Exception:
            resolved_suite = "synthetic"

    memory_cases = load_cases(resolved_suite, path, max_cases=max_cases)
    corpus_by_id: dict[str, str] = {}
    goldens: list[GoldenCase] = []
    for case in memory_cases:
        for index, turn in enumerate(case.conversation_turns):
            turn_id = turn.turn_id or f"{case.case_id}_turn_{index}"
            content = turn.as_history_line()
            if turn_id in corpus_by_id and corpus_by_id[turn_id] != content:
                turn_id = f"{case.case_id}_{turn_id}"
            corpus_by_id[turn_id] = content

        supports = [support for support in case.gold_support_ids if support]
        substrings = list(dict.fromkeys([*case.gold_nuggets, *case.answers()]))
        if not supports and not substrings:
            continue
        goldens.append(
            GoldenCase(
                query=case.question,
                relevant_chunk_ids=supports,
                relevant_substrings=substrings,
                case_id=case.case_id,
            )
        )

    return goldens, list(corpus_by_id.items()), f"memory.{resolved_suite}"


def _embedding_search_fn(
    backend: Any,
    corpus_items: list[tuple[str, str]],
    doc_vecs: list[list[float]],
):
    normalized_docs = [_normalize(vec) for vec in doc_vecs]

    def search(query: str, k: int) -> list[dict[str, Any]]:
        qv = backend.encode([query], input_type="query")[0]
        qn = _normalize(qv)
        scored: list[tuple[float, str, str]] = []
        for (doc_id, content), vec in zip(corpus_items, normalized_docs):
            score = sum(a * b for a, b in zip(qn, vec))
            scored.append((score, doc_id, content))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {"id": doc_id, "content": content, "score": score}
            for score, doc_id, content in scored[:k]
        ]

    return search


def _normalize(vec: list[float]) -> list[float]:
    import math

    norm = math.sqrt(sum(value * value for value in vec))
    return [value / norm for value in vec] if norm else vec

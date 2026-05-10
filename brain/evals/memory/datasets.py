"""Explicit dataset download utilities for memory benchmarks."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


FetchBytes = Callable[[str], bytes]
VALID_MEMORY_BENCHMARK_SUITES = {"synthetic", "locomo", "longmemeval", "beam"}
MAX_SUITE_INFER_PAYLOAD_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class MemoryBenchmarkDatasetSpec:
    key: str
    suite: str
    variant: str
    description: str
    kind: str
    source_url: str
    default_relative_path: str
    license: str
    size_hint: str
    large: bool = False
    tree_url: str = ""
    tree_prefix: str = ""
    tree_suffixes: tuple[str, ...] = (".json", ".jsonl", ".txt")

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "suite": self.suite,
            "variant": self.variant,
            "description": self.description,
            "kind": self.kind,
            "source_url": self.source_url,
            "default_relative_path": self.default_relative_path,
            "license": self.license,
            "size_hint": self.size_hint,
            "large": self.large,
        }


@dataclass(frozen=True)
class MemoryBenchmarkDatasetDownload:
    key: str
    suite: str
    variant: str
    path: Path
    source_url: str
    files: tuple[Path, ...]
    bytes_written: int
    skipped: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "suite": self.suite,
            "variant": self.variant,
            "path": str(self.path),
            "source_url": self.source_url,
            "files": [str(path) for path in self.files],
            "bytes_written": self.bytes_written,
            "skipped": self.skipped,
        }


DATASET_SPECS: tuple[MemoryBenchmarkDatasetSpec, ...] = (
    MemoryBenchmarkDatasetSpec(
        key="locomo",
        suite="locomo",
        variant="locomo10",
        description="LoCoMo-10 text QA and event-summary benchmark JSON.",
        kind="file",
        source_url=(
            "https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json"
        ),
        default_relative_path="locomo/locomo10.json",
        license="repository license",
        size_hint="2.8 MB",
    ),
    MemoryBenchmarkDatasetSpec(
        key="longmemeval-s",
        suite="longmemeval",
        variant="s",
        description="LongMemEval_S cleaned JSON, roughly 115K-token histories.",
        kind="file",
        source_url=(
            "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/"
            "resolve/main/longmemeval_s_cleaned.json"
        ),
        default_relative_path="longmemeval/longmemeval_s_cleaned.json",
        license="MIT",
        size_hint="277 MB",
    ),
    MemoryBenchmarkDatasetSpec(
        key="longmemeval-oracle",
        suite="longmemeval",
        variant="oracle",
        description="LongMemEval oracle-retrieval JSON with evidence sessions only.",
        kind="file",
        source_url=(
            "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/"
            "resolve/main/longmemeval_oracle.json"
        ),
        default_relative_path="longmemeval/longmemeval_oracle.json",
        license="MIT",
        size_hint="15 MB",
    ),
    MemoryBenchmarkDatasetSpec(
        key="longmemeval-m",
        suite="longmemeval",
        variant="m",
        description="LongMemEval_M cleaned JSON with roughly 500 history sessions per case.",
        kind="file",
        source_url=(
            "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/"
            "resolve/main/longmemeval_m_cleaned.json"
        ),
        default_relative_path="longmemeval/longmemeval_m_cleaned.json",
        license="MIT",
        size_hint="2.74 GB",
        large=True,
    ),
    MemoryBenchmarkDatasetSpec(
        key="beam-100k",
        suite="beam",
        variant="100K",
        description="BEAM 100K-token chat JSON tree from the official repository.",
        kind="github_tree",
        source_url="https://github.com/mohammadtavakoli78/BEAM/tree/main/chats/100K",
        default_relative_path="beam/100K",
        license="MIT repository, CC-BY-SA-4.0 dataset card",
        size_hint="operator-sized",
        tree_url="https://api.github.com/repos/mohammadtavakoli78/BEAM/git/trees/main?recursive=1",
        tree_prefix="chats/100K/",
    ),
    MemoryBenchmarkDatasetSpec(
        key="beam-500k",
        suite="beam",
        variant="500K",
        description="BEAM 500K-token chat JSON tree from the official repository.",
        kind="github_tree",
        source_url="https://github.com/mohammadtavakoli78/BEAM/tree/main/chats/500K",
        default_relative_path="beam/500K",
        license="MIT repository, CC-BY-SA-4.0 dataset card",
        size_hint="operator-sized",
        large=True,
        tree_url="https://api.github.com/repos/mohammadtavakoli78/BEAM/git/trees/main?recursive=1",
        tree_prefix="chats/500K/",
    ),
    MemoryBenchmarkDatasetSpec(
        key="beam-1m",
        suite="beam",
        variant="1M",
        description="BEAM 1M-token chat JSON tree from the official repository.",
        kind="github_tree",
        source_url="https://github.com/mohammadtavakoli78/BEAM/tree/main/chats/1M",
        default_relative_path="beam/1M",
        license="MIT repository, CC-BY-SA-4.0 dataset card",
        size_hint="operator-sized",
        large=True,
        tree_url="https://api.github.com/repos/mohammadtavakoli78/BEAM/git/trees/main?recursive=1",
        tree_prefix="chats/1M/",
    ),
    MemoryBenchmarkDatasetSpec(
        key="beam-10m",
        suite="beam",
        variant="10M",
        description="BEAM 10M-token chat JSON tree from the official repository.",
        kind="github_tree",
        source_url="https://github.com/mohammadtavakoli78/BEAM/tree/main/chats/10M",
        default_relative_path="beam/10M",
        license="MIT repository, CC-BY-SA-4.0 dataset card",
        size_hint="operator-sized",
        large=True,
        tree_url="https://api.github.com/repos/mohammadtavakoli78/BEAM/git/trees/main?recursive=1",
        tree_prefix="chats/10M/",
    ),
)


def list_memory_benchmark_datasets(*, include_large: bool = True) -> list[dict[str, object]]:
    return [spec.as_dict() for spec in DATASET_SPECS if include_large or not spec.large]


def infer_memory_benchmark_suite(path: str | Path) -> str:
    """Infer a benchmark suite from a downloaded dataset path or fixture payload."""
    dataset_path = Path(path)
    for manifest_path in _manifest_candidates(dataset_path):
        suite = _suite_from_manifest(manifest_path)
        if suite:
            return suite
    suite = _suite_from_path(dataset_path)
    if suite:
        return suite
    suite = _suite_from_payload(dataset_path)
    if suite:
        return suite
    return "synthetic"


def resolve_memory_benchmark_dataset_specs(
    *,
    suite: str = "locomo",
    variant: str | None = None,
    include_large: bool = False,
) -> list[MemoryBenchmarkDatasetSpec]:
    normalized_suite = suite.strip().lower()
    normalized_variant = (variant or "").strip().lower()
    selected: list[MemoryBenchmarkDatasetSpec] = []
    for spec in DATASET_SPECS:
        if normalized_variant:
            if normalized_variant not in {
                spec.key.lower(),
                spec.variant.lower(),
                f"{spec.suite}-{spec.variant}".lower(),
            }:
                continue
        elif normalized_suite not in {"all", spec.suite.lower(), spec.key.lower()}:
            continue
        if spec.large and not include_large and not normalized_variant:
            continue
        selected.append(spec)
    if not selected:
        raise ValueError(f"No memory benchmark dataset matches suite={suite!r} variant={variant!r}")
    return selected


def download_memory_benchmark_datasets(
    *,
    suite: str = "locomo",
    out_dir: str | Path,
    variant: str | None = None,
    include_large: bool = False,
    force: bool = False,
    fetcher: FetchBytes | None = None,
) -> list[MemoryBenchmarkDatasetDownload]:
    fetch = fetcher or _fetch_url
    root = Path(out_dir)
    specs = resolve_memory_benchmark_dataset_specs(
        suite=suite,
        variant=variant,
        include_large=include_large,
    )
    return [_download_spec(spec, root, force=force, fetcher=fetch) for spec in specs]


def _download_spec(
    spec: MemoryBenchmarkDatasetSpec,
    root: Path,
    *,
    force: bool,
    fetcher: FetchBytes,
) -> MemoryBenchmarkDatasetDownload:
    if spec.kind == "file":
        return _download_file_spec(spec, root, force=force, fetcher=fetcher)
    if spec.kind == "github_tree":
        return _download_github_tree_spec(spec, root, force=force, fetcher=fetcher)
    raise ValueError(f"Unsupported dataset download kind: {spec.kind}")


def _download_file_spec(
    spec: MemoryBenchmarkDatasetSpec,
    root: Path,
    *,
    force: bool,
    fetcher: FetchBytes,
) -> MemoryBenchmarkDatasetDownload:
    target = _safe_join(root, spec.default_relative_path)
    if target.exists() and not force:
        return MemoryBenchmarkDatasetDownload(
            key=spec.key,
            suite=spec.suite,
            variant=spec.variant,
            path=target,
            source_url=spec.source_url,
            files=(target,),
            bytes_written=target.stat().st_size,
            skipped=True,
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    data = fetcher(spec.source_url)
    target.write_bytes(data)
    _write_manifest(target.parent, spec, [target])
    return MemoryBenchmarkDatasetDownload(
        key=spec.key,
        suite=spec.suite,
        variant=spec.variant,
        path=target,
        source_url=spec.source_url,
        files=(target,),
        bytes_written=len(data),
    )


def _download_github_tree_spec(
    spec: MemoryBenchmarkDatasetSpec,
    root: Path,
    *,
    force: bool,
    fetcher: FetchBytes,
) -> MemoryBenchmarkDatasetDownload:
    target_dir = _safe_join(root, spec.default_relative_path)
    target_dir.mkdir(parents=True, exist_ok=True)
    tree_payload = json.loads(fetcher(spec.tree_url).decode("utf-8"))
    entries = tree_payload.get("tree", [])
    if not isinstance(entries, list):
        raise ValueError(f"Unexpected GitHub tree response for {spec.key}")
    files: list[Path] = []
    bytes_written = 0
    skipped_all = True
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "blob":
            continue
        path = str(entry.get("path") or "")
        if not path.startswith(spec.tree_prefix):
            continue
        if not path.endswith(spec.tree_suffixes):
            continue
        relative = path.removeprefix(spec.tree_prefix)
        target = _safe_join(target_dir, relative)
        files.append(target)
        if target.exists() and not force:
            bytes_written += target.stat().st_size
            continue
        skipped_all = False
        target.parent.mkdir(parents=True, exist_ok=True)
        url = "https://raw.githubusercontent.com/mohammadtavakoli78/BEAM/main/" + quote(
            path,
            safe="/",
        )
        data = fetcher(url)
        target.write_bytes(data)
        bytes_written += len(data)
    if not files:
        raise ValueError(f"No downloadable files found for {spec.key}")
    _write_manifest(target_dir, spec, files)
    return MemoryBenchmarkDatasetDownload(
        key=spec.key,
        suite=spec.suite,
        variant=spec.variant,
        path=target_dir,
        source_url=spec.source_url,
        files=tuple(files),
        bytes_written=bytes_written,
        skipped=skipped_all,
    )


def _write_manifest(
    directory: Path,
    spec: MemoryBenchmarkDatasetSpec,
    files: list[Path],
) -> None:
    payload = {
        "dataset": spec.as_dict(),
        "files": [str(path.relative_to(directory)) for path in files if path.exists()],
    }
    (directory / "memory_benchmark_dataset_manifest.json").write_text(
        json.dumps(payload, indent=2),
        encoding="utf-8",
    )


def _safe_join(root: Path, relative: str) -> Path:
    target = root.joinpath(relative)
    resolved_root = root.resolve()
    resolved_target = target.resolve()
    if resolved_root != resolved_target and resolved_root not in resolved_target.parents:
        raise ValueError(f"Refusing to write outside output directory: {relative}")
    return target


def _manifest_candidates(path: Path) -> list[Path]:
    candidates: list[Path] = []
    if path.is_dir():
        candidates.append(path / "memory_benchmark_dataset_manifest.json")
    else:
        candidates.append(path.parent / "memory_benchmark_dataset_manifest.json")
    for parent in path.parents:
        candidates.append(parent / "memory_benchmark_dataset_manifest.json")
    return list(dict.fromkeys(candidates))


def _suite_from_manifest(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    dataset = payload.get("dataset")
    if isinstance(dataset, dict):
        return _normalized_suite(dataset.get("suite"))
    return _normalized_suite(payload.get("suite"))


def _suite_from_path(path: Path) -> str | None:
    parts = {part.lower() for part in path.parts}
    name = path.name.lower()
    if "locomo" in parts or "locomo" in name:
        return "locomo"
    if "longmemeval" in parts or "longmemeval" in name:
        return "longmemeval"
    if "beam" in parts:
        return "beam"
    if path.is_dir() and next(path.rglob("probing_questions.json"), None) is not None:
        return "beam"
    return None


def _suite_from_payload(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > MAX_SUITE_INFER_PAYLOAD_BYTES:
            return None
    except OSError:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if isinstance(payload, dict):
        suite = _normalized_suite(payload.get("suite"))
        if suite:
            return suite
        if "haystack_sessions" in payload or "question_type" in payload:
            return "longmemeval"
        if "qa" in payload and ("conversation" in payload or "sample_id" in payload):
            return "locomo"
    if isinstance(payload, list) and payload:
        first = payload[0]
        if isinstance(first, dict):
            if "qa" in first and ("conversation" in first or "sample_id" in first):
                return "locomo"
            if "haystack_sessions" in first or "question_type" in first:
                return "longmemeval"
    return None


def _normalized_suite(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized.startswith("memory."):
        normalized = normalized.split(".", 1)[1]
    if normalized in VALID_MEMORY_BENCHMARK_SUITES:
        return normalized
    return None


def _fetch_url(url: str) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "SecondBrain-memory-benchmark/0.3"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()

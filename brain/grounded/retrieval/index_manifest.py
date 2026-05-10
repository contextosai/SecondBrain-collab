"""Corpus index manifest — tracks which corpora are available for grounded reasoning."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class CorpusManifest(BaseModel):
    corpus_id: str
    description: str = ""
    source_dir: str = ""
    chunk_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class IndexManifest(BaseModel):
    corpora: dict[str, CorpusManifest] = Field(default_factory=dict)

    def register(self, corpus: CorpusManifest) -> None:
        self.corpora[corpus.corpus_id] = corpus

    def get(self, corpus_id: str) -> CorpusManifest | None:
        return self.corpora.get(corpus_id)

    def list_ids(self) -> list[str]:
        return sorted(self.corpora.keys())


def build_default_manifest(vault_dir: Path | None = None) -> IndexManifest:
    """Build a manifest with the default 'vault' corpus."""
    from brain.config import get_vault_dir

    vault = vault_dir or get_vault_dir()
    manifest = IndexManifest()
    manifest.register(
        CorpusManifest(
            corpus_id="default",
            description="SecondBrain vault (local markdown knowledge)",
            source_dir=str(vault),
        )
    )
    return manifest

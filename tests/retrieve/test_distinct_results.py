"""Two notes that open the same way are still two notes.

``search`` used to treat results as duplicates when their first 100 characters
matched, without looking at the source file. Recurring meetings start with the
same attendee line, so every week but one vanished from the results.
"""

from __future__ import annotations

from brain.retrieve.hybrid import HybridRetriever

OPENING = (
    "## Decisions\n\nPresent: Alice, Ben, Cara, Dev, Esha, Farid. Chair: Alice. "
    "Notes: Ben. Room: main room and video call.\n\n"
)
WEEKS = {
    "vault/2026-05-04-weekly.md": "- We decided to ship the mobile build",
    "vault/2026-05-11-weekly.md": "- We decided to roll back the billing change",
    "vault/2026-05-18-weekly.md": "- We decided to hire a second designer",
}


class _VectorStore:
    def search(self, query, top_k=5, where=None):
        return [
            {
                "id": path,
                "content": OPENING + decision,
                "score": 0.9 - 0.1 * position,
                "metadata": {
                    "source_path": path,
                    "anchor": path,
                    "heading": "Decisions",
                    "doc_title": "Weekly",
                },
            }
            for position, (path, decision) in enumerate(WEEKS.items())
        ][:top_k]


def _retriever(tmp_path, **kwargs) -> HybridRetriever:
    return HybridRetriever(
        _VectorStore(),
        vault_path=tmp_path / "no-vault",
        enable_reranker_by_default=False,
        **kwargs,
    )


def test_recurring_notes_with_the_same_opening_all_survive(tmp_path):
    assert len(OPENING) > 100, "the shared opening must be longer than the old comparison"
    results = _retriever(tmp_path).search("what was decided in the weekly?", top_k=5)
    assert {r.source_path for r in results} == set(WEEKS)


def test_a_passage_found_by_several_phrasings_is_listed_once(tmp_path):
    retriever = _retriever(tmp_path, query_expansion_enabled=True, query_expansion_max_variants=3)
    results = retriever.search("what was decided in the weekly planning meeting?", top_k=5)
    assert len(results) == len(WEEKS)


def test_document_title_is_carried_from_the_index(tmp_path):
    results = _retriever(tmp_path).vector_search("weekly", top_k=1)
    assert results[0].doc_title == "Weekly"

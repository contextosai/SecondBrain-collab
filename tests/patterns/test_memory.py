"""Tests for brain.patterns.memory — ConversationMemory."""

from __future__ import annotations

import time


from brain.patterns.memory import ConversationMemory, MemoryEntry


# ---------------------------------------------------------------------------
# MemoryEntry
# ---------------------------------------------------------------------------


class TestMemoryEntry:
    def test_to_text_format(self):
        entry = MemoryEntry(task="What is RAG?", answer="RAG is retrieval-augmented generation.")
        text = entry.to_text()
        assert "What is RAG?" in text
        assert "RAG is retrieval-augmented generation." in text

    def test_default_timestamp_is_recent(self):
        before = time.time()
        entry = MemoryEntry(task="q", answer="a")
        after = time.time()
        assert before <= entry.timestamp <= after

    def test_metadata_default_empty(self):
        entry = MemoryEntry(task="q", answer="a")
        assert entry.metadata == {}


# ---------------------------------------------------------------------------
# ConversationMemory — in-memory
# ---------------------------------------------------------------------------


class TestConversationMemoryInMemory:
    def test_add_returns_entry(self):
        mem = ConversationMemory()
        entry = mem.add("What is RAG?", "Retrieval-augmented generation.")
        assert isinstance(entry, MemoryEntry)
        assert entry.task == "What is RAG?"

    def test_len_tracks_entries(self):
        mem = ConversationMemory()
        assert len(mem) == 0
        mem.add("q1", "a1")
        assert len(mem) == 1
        mem.add("q2", "a2")
        assert len(mem) == 2

    def test_recent_returns_all(self):
        mem = ConversationMemory()
        mem.add("q1", "a1")
        mem.add("q2", "a2")
        entries = mem.recent()
        assert len(entries) == 2

    def test_recent_n_limits(self):
        mem = ConversationMemory()
        for i in range(5):
            mem.add(f"q{i}", f"a{i}")
        entries = mem.recent(n=3)
        assert len(entries) == 3
        assert entries[-1].task == "q4"  # newest last

    def test_max_recent_evicts_oldest(self):
        mem = ConversationMemory(max_recent=3)
        for i in range(5):
            mem.add(f"q{i}", f"a{i}")
        assert len(mem) == 3
        tasks = [e.task for e in mem.recent()]
        assert "q0" not in tasks
        assert "q4" in tasks

    def test_clear_removes_entries(self):
        mem = ConversationMemory()
        mem.add("q", "a")
        mem.clear()
        assert len(mem) == 0

    def test_metadata_stored(self):
        mem = ConversationMemory()
        mem.add("q", "a", metadata={"pattern": "react", "provider": "anthropic"})
        entry = mem.recent()[0]
        assert entry.metadata["pattern"] == "react"

    def test_repr(self):
        mem = ConversationMemory()
        mem.add("q", "a")
        r = repr(mem)
        assert "ConversationMemory" in r
        assert "1" in r


# ---------------------------------------------------------------------------
# ConversationMemory — search
# ---------------------------------------------------------------------------


class TestConversationMemorySearch:
    def test_search_returns_matching_chunk(self):
        mem = ConversationMemory()
        mem.add("What is OAuth2?", "OAuth2 is an authorization framework.")
        mem.add("What is RAG?", "Retrieval-augmented generation.")
        results = mem.search("OAuth2")
        assert len(results) >= 1
        assert "OAuth2" in results[0]

    def test_search_ranks_by_relevance(self):
        mem = ConversationMemory()
        mem.add("OAuth2 protocol details", "OAuth2 uses tokens and scopes.")
        mem.add("Unrelated topic about food", "Pizza is delicious.")
        results = mem.search("OAuth2 tokens")
        assert "OAuth2" in results[0]

    def test_search_returns_empty_on_no_match(self):
        mem = ConversationMemory()
        mem.add("What is Python?", "A programming language.")
        results = mem.search("zzz_no_match_xyz")
        assert results == []

    def test_search_empty_memory_returns_empty(self):
        mem = ConversationMemory()
        assert mem.search("anything") == []

    def test_search_top_k_limits(self):
        mem = ConversationMemory()
        for i in range(10):
            mem.add(f"Python question {i}", f"Python answer {i}")
        results = mem.search("Python", top_k=3)
        assert len(results) <= 3

    def test_search_case_insensitive(self):
        mem = ConversationMemory()
        mem.add("What is OAUTH2?", "An auth framework.")
        lower = mem.search("oauth2")
        upper = mem.search("OAUTH2")
        assert len(lower) == len(upper)

    def test_search_returns_to_text_format(self):
        mem = ConversationMemory()
        mem.add("Define RAG", "Retrieval-augmented generation")
        results = mem.search("RAG")
        assert results[0].startswith("Q:")


# ---------------------------------------------------------------------------
# ConversationMemory — as_retriever
# ---------------------------------------------------------------------------


class TestConversationMemoryAsRetriever:
    def test_as_retriever_returns_callable(self):
        mem = ConversationMemory()
        r = mem.as_retriever()
        assert callable(r)

    def test_as_retriever_memory_hits(self):
        mem = ConversationMemory()
        mem.add("OAuth2 protocol", "Uses tokens and scopes")
        retriever = mem.as_retriever()
        results = retriever("OAuth2", top_k=3)
        assert len(results) >= 1
        assert "OAuth2" in results[0]

    def test_as_retriever_combines_base_and_memory(self):
        mem = ConversationMemory()
        mem.add("Secret memory fact", "This came from memory")

        corpus = ["Corpus chunk about OAuth2"]

        def base(_query, k=3):
            return corpus[:k]

        retriever = mem.as_retriever(base_retriever=base, memory_weight=1)
        results = retriever("Secret memory", top_k=3)
        # Memory hit should be first
        assert "memory" in results[0].lower()
        # Base should also appear
        assert any("Corpus" in r for r in results)

    def test_as_retriever_base_error_silently_ignored(self):
        mem = ConversationMemory()
        mem.add("q", "a")

        def bad_base(q, k):
            raise RuntimeError("network failure")

        retriever = mem.as_retriever(base_retriever=bad_base)
        # Should not raise; just returns memory hits
        results = retriever("q", top_k=3)
        assert isinstance(results, list)

    def test_as_retriever_top_k_respected(self):
        mem = ConversationMemory()
        for i in range(10):
            mem.add(f"topic {i}", f"answer {i}")
        retriever = mem.as_retriever()
        results = retriever("topic", top_k=2)
        assert len(results) <= 2

    def test_as_retriever_empty_memory_uses_base(self):
        mem = ConversationMemory()
        corpus = ["base result 1", "base result 2"]

        def base(_query, k=3):
            return corpus[:k]

        retriever = mem.as_retriever(base_retriever=base)
        results = retriever("anything", top_k=2)
        assert results == corpus[:2]


# ---------------------------------------------------------------------------
# ConversationMemory — SQLite persistence
# ---------------------------------------------------------------------------


class TestConversationMemorySQLite:
    def test_persist_and_reload(self, tmp_path):
        db = tmp_path / "mem.db"
        mem1 = ConversationMemory(db_path=db)
        mem1.add("What is RAG?", "Retrieval-augmented generation.")
        mem1.add("What is HITL?", "Human-in-the-loop.")

        mem2 = ConversationMemory(db_path=db)
        assert len(mem2) == 2
        tasks = [e.task for e in mem2.recent()]
        assert "What is RAG?" in tasks
        assert "What is HITL?" in tasks

    def test_metadata_persisted(self, tmp_path):
        db = tmp_path / "mem.db"
        mem1 = ConversationMemory(db_path=db)
        mem1.add("q", "a", metadata={"provider": "anthropic"})

        mem2 = ConversationMemory(db_path=db)
        entry = mem2.recent()[0]
        assert entry.metadata.get("provider") == "anthropic"

    def test_max_recent_applied_on_load(self, tmp_path):
        db = tmp_path / "mem.db"
        mem1 = ConversationMemory(db_path=db, max_recent=100)
        for i in range(10):
            mem1.add(f"q{i}", f"a{i}")

        mem2 = ConversationMemory(db_path=db, max_recent=3)
        assert len(mem2) <= 3

    def test_db_created_in_parent_dir(self, tmp_path):
        db = tmp_path / "subdir" / "mem.db"
        ConversationMemory(db_path=db)
        assert db.exists()

    def test_search_works_after_reload(self, tmp_path):
        db = tmp_path / "mem.db"
        mem1 = ConversationMemory(db_path=db)
        mem1.add("OAuth2 tokens", "Bearer tokens used in authorization.")

        mem2 = ConversationMemory(db_path=db)
        results = mem2.search("OAuth2")
        assert len(results) >= 1

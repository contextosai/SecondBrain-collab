-- Migration 009: Long-term memory situation index
-- Situation-aware memory (ContextOS "AI agent memory is broken"): a memory carries
-- the facets under which it is valid (purpose / domain / risk_class / operating_window).
-- Retrieval builds the current situation and ranks situated memories by how well they
-- match (see brain/memory/models.situation_match and the retriever situation term).
-- Empty/NULL = unsituated → neutral match → ranks exactly as before this migration.

ALTER TABLE long_term_memories ADD COLUMN situation_index_json TEXT;

"""Two-tier LLM response cache.

Tier 1 — Exact cache
    Key: SHA256(model + canonical messages JSON)
    Backend: SQLite table ``response_cache``
    TTL: configurable, default 24 h

Tier 2 — Semantic cache
    Key: embedding of the last user message
    Backend: ChromaDB collection ``response_cache_semantic``
    Threshold: cosine similarity >= 0.85 (configurable)
    TTL: configurable, default 1 h

Skip conditions (cache bypass):
    - Message history longer than ``max_history`` turns (default 4)
    - Any tools present (tool-calling responses are non-deterministic / side-effectful)
    - ``force_refresh=True`` caller flag
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS response_cache (
    cache_key   TEXT PRIMARY KEY,
    model       TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at  REAL NOT NULL,
    ttl_s       REAL NOT NULL,
    hit_count   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_rc_created ON response_cache(created_at);
"""

_DEFAULT_EXACT_TTL_S: float = 86_400.0  # 24 h
_DEFAULT_SEMANTIC_TTL_S: float = 3_600.0  # 1 h
_DEFAULT_SIMILARITY_THRESHOLD: float = 0.85
_DEFAULT_MAX_HISTORY: int = 4


@dataclass
class CachedResult:
    """A response returned from cache."""

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cache_tier: str = "exact"  # "exact" | "semantic"
    similarity: float = 1.0  # 1.0 for exact hits
    cached_at: float = field(default_factory=time.time)


class ResponseCache:
    """Two-tier LLM response cache.

    Usage::

        cache = ResponseCache(db_path=Path("~/.secondbrain/response_cache.db"))
        hit = cache.get(model="claude-sonnet-4-6", messages=messages, tools=[])
        if hit:
            return hit.text
        # ... call LLM ...
        cache.put(model=model, messages=messages, tools=[], result_text=text,
                  input_tokens=n, output_tokens=m, cost_usd=c)
    """

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        exact_ttl_s: float = _DEFAULT_EXACT_TTL_S,
        semantic_ttl_s: float = _DEFAULT_SEMANTIC_TTL_S,
        similarity_threshold: float = _DEFAULT_SIMILARITY_THRESHOLD,
        max_history: int = _DEFAULT_MAX_HISTORY,
        semantic_enabled: bool = True,
        chroma_persist_dir: Path | None = None,
    ) -> None:
        if db_path is None:
            db_path = Path.home() / ".secondbrain" / "response_cache.db"
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._exact_ttl_s = exact_ttl_s
        self._semantic_ttl_s = semantic_ttl_s
        self._threshold = similarity_threshold
        self._max_history = max_history
        self._semantic_enabled = semantic_enabled
        self._chroma_dir = chroma_persist_dir or (self._db_path.parent / "response_cache_chroma")
        self._conn: sqlite3.Connection | None = None
        self._chroma_collection: Any = None
        self._embedding_fn: Any = None
        self._init_db()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        force_refresh: bool = False,
    ) -> CachedResult | None:
        """Return a cached result or None if not found / bypassed."""
        if force_refresh or not self._should_cache(messages, tools):
            return None

        # Tier 1: exact
        key = self._cache_key(model, messages)
        row = self._exact_get(key)
        if row:
            return row

        # Tier 2: semantic
        if self._semantic_enabled:
            return self._semantic_get(model, messages)

        return None

    def put(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        result_text: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        """Store a result in both tiers (if caching applies)."""
        if not self._should_cache(messages, tools) or not result_text.strip():
            return

        key = self._cache_key(model, messages)
        self._exact_put(
            key,
            model=model,
            result_text=result_text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
        )

        if self._semantic_enabled:
            self._semantic_put(
                key=key,
                model=model,
                messages=messages,
                result_text=result_text,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost_usd,
            )

    def status(self) -> dict[str, Any]:
        """Return cache statistics."""
        conn = self._get_conn()
        now = time.time()
        total = conn.execute("SELECT COUNT(*) FROM response_cache").fetchone()[0]
        alive = conn.execute(
            "SELECT COUNT(*) FROM response_cache WHERE created_at + ttl_s > ?", (now,)
        ).fetchone()[0]
        hits = conn.execute("SELECT COALESCE(SUM(hit_count),0) FROM response_cache").fetchone()[0]
        oldest_row = conn.execute(
            "SELECT MIN(created_at) FROM response_cache WHERE created_at + ttl_s > ?", (now,)
        ).fetchone()[0]
        return {
            "db_path": str(self._db_path),
            "exact_entries_total": total,
            "exact_entries_alive": alive,
            "exact_total_hits": hits,
            "exact_ttl_h": self._exact_ttl_s / 3600,
            "semantic_enabled": self._semantic_enabled,
            "semantic_ttl_h": self._semantic_ttl_s / 3600,
            "similarity_threshold": self._threshold,
            "oldest_alive_ts": oldest_row,
        }

    def clear(self, *, expired_only: bool = False) -> int:
        """Delete cache entries. Returns number of rows removed."""
        conn = self._get_conn()
        if expired_only:
            cur = conn.execute(
                "DELETE FROM response_cache WHERE created_at + ttl_s <= ?", (time.time(),)
            )
        else:
            cur = conn.execute("DELETE FROM response_cache")
        conn.commit()
        deleted = cur.rowcount

        # Best-effort clear Chroma collection
        if not expired_only:
            try:
                col = self._get_chroma_collection()
                if col is not None:
                    ids = col.get(include=[])["ids"]
                    if ids:
                        col.delete(ids=ids)
            except Exception:
                pass

        return deleted

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _should_cache(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> bool:
        if tools:
            return False  # tool-call responses are non-deterministic
        user_turns = sum(1 for m in messages if m.get("role") == "user")
        if user_turns > self._max_history:
            return False
        return True

    @staticmethod
    def _cache_key(model: str, messages: list[dict[str, Any]]) -> str:
        canonical = json.dumps({"model": model, "messages": messages}, sort_keys=True)
        return hashlib.sha256(canonical.encode()).hexdigest()

    @staticmethod
    def _last_user_text(messages: list[dict[str, Any]]) -> str:
        for msg in reversed(messages):
            if msg.get("role") == "user":
                return str(msg.get("content", "")).strip()
        return ""

    # ------------------------------------------------------------------
    # SQLite (exact tier)
    # ------------------------------------------------------------------

    def _init_db(self) -> None:
        conn = self._get_conn()
        conn.executescript(_SCHEMA)
        conn.commit()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        return self._conn

    def _exact_get(self, key: str) -> CachedResult | None:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT result_json, created_at, ttl_s FROM response_cache WHERE cache_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        result_json, created_at, ttl_s = row
        if time.time() > created_at + ttl_s:
            return None  # expired
        conn.execute(
            "UPDATE response_cache SET hit_count = hit_count + 1 WHERE cache_key = ?", (key,)
        )
        conn.commit()
        try:
            data = json.loads(result_json)
            return CachedResult(
                text=data.get("text", ""),
                input_tokens=data.get("input_tokens", 0),
                output_tokens=data.get("output_tokens", 0),
                cost_usd=data.get("cost_usd", 0.0),
                cache_tier="exact",
                similarity=1.0,
                cached_at=created_at,
            )
        except Exception:
            return None

    def _exact_put(
        self,
        key: str,
        *,
        model: str,
        result_text: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
    ) -> None:
        conn = self._get_conn()
        result_json = json.dumps(
            {
                "text": result_text,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": cost_usd,
            }
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO response_cache
                (cache_key, model, result_json, created_at, ttl_s, hit_count)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (key, model, result_json, time.time(), self._exact_ttl_s),
        )
        conn.commit()

    # ------------------------------------------------------------------
    # Chroma (semantic tier)
    # ------------------------------------------------------------------

    def _get_chroma_collection(self) -> Any:
        if self._chroma_collection is not None:
            return self._chroma_collection
        try:
            import chromadb

            client = chromadb.PersistentClient(path=str(self._chroma_dir))
            self._chroma_collection = client.get_or_create_collection(
                "response_cache_semantic",
                metadata={"hnsw:space": "cosine"},
            )
            return self._chroma_collection
        except Exception as exc:
            logger.debug("semantic cache: Chroma unavailable: %s", exc)
            return None

    def _get_embedding(self, text: str) -> list[float] | None:
        if self._embedding_fn is None:
            try:
                from brain.providers.embedding_factory import build_embedding_backend

                self._embedding_fn = build_embedding_backend()
            except Exception as exc:
                logger.debug("semantic cache: embedding backend unavailable: %s", exc)
                return None
        try:
            return self._embedding_fn.embed([text])[0]
        except Exception as exc:
            logger.debug("semantic cache: embed failed: %s", exc)
            return None

    def _semantic_get(self, model: str, messages: list[dict[str, Any]]) -> CachedResult | None:
        query = self._last_user_text(messages)
        if not query:
            return None
        col = self._get_chroma_collection()
        if col is None:
            return None
        embedding = self._get_embedding(query)
        if embedding is None:
            return None
        try:
            results = col.query(
                query_embeddings=[embedding],
                n_results=1,
                include=["metadatas", "distances"],
            )
        except Exception as exc:
            logger.debug("semantic cache: query failed: %s", exc)
            return None

        distances = (results.get("distances") or [[]])[0]
        metadatas = (results.get("metadatas") or [[]])[0]
        if not distances or not metadatas:
            return None

        # Chroma cosine returns distance (0=identical); convert to similarity
        distance = float(distances[0])
        similarity = 1.0 - distance
        if similarity < self._threshold:
            return None

        meta = metadatas[0]
        created_at = float(meta.get("created_at", 0))
        if time.time() > created_at + self._semantic_ttl_s:
            return None

        # Verify the referenced exact entry still exists
        exact_key = meta.get("exact_key", "")
        if exact_key:
            hit = self._exact_get(exact_key)
            if hit:
                hit.cache_tier = "semantic"
                hit.similarity = similarity
                return hit
        return None

    def _semantic_put(
        self,
        *,
        key: str,
        model: str,
        messages: list[dict[str, Any]],
        result_text: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
    ) -> None:
        query = self._last_user_text(messages)
        if not query:
            return
        col = self._get_chroma_collection()
        if col is None:
            return
        embedding = self._get_embedding(query)
        if embedding is None:
            return
        try:
            col.upsert(
                ids=[key],
                embeddings=[embedding],
                metadatas=[
                    {
                        "exact_key": key,
                        "model": model,
                        "created_at": time.time(),
                        "cost_usd": cost_usd,
                    }
                ],
            )
        except Exception as exc:
            logger.debug("semantic cache: upsert failed: %s", exc)

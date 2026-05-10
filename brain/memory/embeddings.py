"""Shared embedding backend for memory retrieval and deduplication."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import threading

# Keep embedding/model initialization quiet by default.
if os.environ.get("SB_VERBOSE_EMBEDDINGS", "").lower() not in {"1", "true", "yes"}:
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BAR", "1")
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    return max(-1.0, min(1.0, dot))


class MemoryEmbeddingBackend:
    """Model embeddings with deterministic hash fallback."""

    def __init__(
        self,
        *,
        model_name: str = "all-MiniLM-L6-v2",
        fallback_model_names: list[str] | None = None,
        hash_dim: int = 256,
    ):
        self._model_name = model_name
        self._fallback_model_names = fallback_model_names or []
        self._hash_dim = max(32, int(hash_dim))
        self._model = None
        self._model_failed = False
        self._model_lock = threading.Lock()
        self.mode = "hash"

    @property
    def model_name(self) -> str:
        return self._model_name

    @staticmethod
    def _allow_model_download() -> bool:
        return os.environ.get("SB_ALLOW_EMBEDDING_DOWNLOAD", "").lower() in {
            "1",
            "true",
            "yes",
            "on",
        }

    def _load_model(self):
        from sentence_transformers import SentenceTransformer

        if self._model is not None:
            return self._model

        with self._model_lock:
            if self._model is not None:
                return self._model

            if os.environ.get("SB_VERBOSE_EMBEDDINGS", "").lower() not in {"1", "true", "yes"}:
                logging.getLogger("huggingface_hub.utils._http").setLevel(logging.ERROR)
                logging.getLogger("transformers").setLevel(logging.ERROR)
                logging.getLogger("sentence_transformers").setLevel(logging.ERROR)

            names = [self._model_name, *self._fallback_model_names]
            last_error: Exception | None = None
            # Default to local-only model resolution so local-first runtime
            # surfaces degrade quickly instead of hanging on a network fetch.
            model_kwargs = {} if self._allow_model_download() else {"local_files_only": True}
            for name in names:
                try:
                    self._model = SentenceTransformer(name, **model_kwargs)
                    self._model_name = name
                    self.mode = "model"
                    return self._model
                except Exception as exc:  # pragma: no cover - env/model dependent
                    last_error = exc
                    continue

            if last_error is not None:
                raise last_error
            raise RuntimeError("Failed to initialize embedding model")

    @classmethod
    def hash_embedding(cls, text: str, *, dim: int = 256) -> list[float]:
        vec = [0.0] * dim
        for feature, weight in cls._hash_features(text):
            digest = hashlib.sha256(feature.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:2], "big") % dim
            sign = 1.0 if digest[2] % 2 == 0 else -1.0
            vec[idx] += sign * weight
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            return [v / norm for v in vec]
        return vec

    @staticmethod
    def _hash_features(text: str) -> list[tuple[str, float]]:
        tokens = re.findall(r"[a-z0-9_]{2,}", text.lower())
        features: list[tuple[str, float]] = []
        for token in tokens:
            features.append((f"tok:{token}", 1.0))
            stem = MemoryEmbeddingBackend._fallback_stem(token)
            if stem != token:
                features.append((f"stem:{stem}", 0.65))
            if len(token) >= 5:
                for ngram in MemoryEmbeddingBackend._char_ngrams(token, width=4, limit=10):
                    features.append((f"c4:{ngram}", 0.28))
                for ngram in MemoryEmbeddingBackend._char_ngrams(token, width=5, limit=8):
                    features.append((f"c5:{ngram}", 0.22))

        for idx in range(len(tokens) - 1):
            features.append((f"bi:{tokens[idx]} {tokens[idx + 1]}", 0.75))
        for idx in range(len(tokens) - 2):
            features.append((f"tri:{tokens[idx]} {tokens[idx + 1]} {tokens[idx + 2]}", 0.5))
        return features

    @staticmethod
    def _char_ngrams(token: str, *, width: int, limit: int) -> list[str]:
        if len(token) < width:
            return []
        return [token[idx : idx + width] for idx in range(0, min(len(token) - width + 1, limit))]

    @staticmethod
    def _fallback_stem(token: str) -> str:
        suffixes = ("ments", "ment", "ations", "ation", "ions", "ing", "ed", "es", "s")
        for suffix in suffixes:
            if token.endswith(suffix) and len(token) > len(suffix) + 3:
                return token[: -len(suffix)]
        return token

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if not self._model_failed:
            try:
                model = self._load_model()
                vectors = model.encode(texts, show_progress_bar=False)
                self.mode = "model"
                if hasattr(vectors, "tolist"):
                    return vectors.tolist()
                return [list(row) for row in vectors]
            except Exception:  # pragma: no cover - env/model dependent
                self._model_failed = True

        self.mode = "hash"
        return [self.hash_embedding(text, dim=self._hash_dim) for text in texts]

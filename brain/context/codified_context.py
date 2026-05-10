"""Codified-context retrieval and specialist routing helpers."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from brain.retrieve import HybridRetriever

from .models import AgentSuggestion, ContextHit, SubsystemMatch, SubsystemSpec
from .registry_loader import load_subsystems

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{3,}")


class CodifiedContextService:
    """Provides subsystem discovery, matching, and agent suggestion APIs."""

    def __init__(
        self,
        *,
        registry_path: Path,
        retriever: HybridRetriever | None = None,
        workspace_root: Path | None = None,
    ):
        self.registry_path = Path(registry_path)
        self.retriever = retriever
        self.workspace_root = (workspace_root or Path.cwd()).resolve()
        self._subsystems: tuple[SubsystemSpec, ...] = load_subsystems(self.registry_path)

    def list_subsystems(self) -> list[SubsystemSpec]:
        return list(self._subsystems)

    def get_files_for_subsystem(self, subsystem_id: str) -> list[str]:
        subsystem = self._get_subsystem(subsystem_id)
        if subsystem is None:
            return []
        paths: set[str] = set()
        for pattern in subsystem.file_globs:
            for match in self.workspace_root.glob(pattern):
                if match.is_file():
                    paths.add(match.resolve().relative_to(self.workspace_root).as_posix())
        return sorted(paths)

    def search_context_documents(self, query: str, top_k: int = 5) -> list[ContextHit]:
        if self.retriever is None:
            return []
        results = self.retriever.search(query, top_k=max(1, int(top_k)))
        return [
            ContextHit(
                path=r.source_path,
                anchor=r.anchor,
                text=r.content,
                score=float(r.score),
                source_type=r.source_type,
            )
            for r in results
        ]

    def find_relevant_context(self, task: str, top_k: int = 3) -> list[SubsystemMatch]:
        tokens = self._tokens(task)
        hits = self.search_context_documents(task, top_k=max(int(top_k) * 2, 6))
        hit_paths = [self._normalize_path(h.path) for h in hits]

        matches: list[SubsystemMatch] = []
        for subsystem in self._subsystems:
            keyword_matches = self._keyword_matches(tokens, subsystem)
            file_matches = self._file_matches(hit_paths, subsystem)
            score = 0.0
            if keyword_matches:
                score += float(len(keyword_matches)) * 2.0
            if file_matches:
                score += float(len(file_matches)) * 1.5
            if subsystem.spec_docs and (keyword_matches or file_matches):
                score += 0.15

            if score <= 0.0:
                continue

            matches.append(
                SubsystemMatch(
                    subsystem_id=subsystem.id,
                    score=round(score, 4),
                    matched_keywords=sorted(keyword_matches),
                    matched_files=sorted(file_matches),
                    suggested_agent=(
                        subsystem.preferred_agent_profiles[0]
                        if subsystem.preferred_agent_profiles
                        else None
                    ),
                )
            )

        matches.sort(key=lambda m: (-m.score, m.subsystem_id))
        return matches[: max(1, int(top_k))]

    def suggest_agent(self, task: str, top_k: int = 1) -> AgentSuggestion:
        matches = self.find_relevant_context(task, top_k=max(1, int(top_k)))
        if matches:
            chosen = matches[0]
            profile = chosen.suggested_agent or "planner"
            confidence = min(0.99, round(chosen.score / (chosen.score + 3.0), 4))
            reason = f"Matched subsystem '{chosen.subsystem_id}' via keywords/files"
            return AgentSuggestion(
                agent_profile=profile,
                subsystem_id=chosen.subsystem_id,
                confidence=confidence,
                reason=reason,
            )

        return AgentSuggestion(
            agent_profile="planner",
            subsystem_id=None,
            confidence=0.25,
            reason="No codified subsystem match; fallback to planner profile",
        )

    def _get_subsystem(self, subsystem_id: str) -> SubsystemSpec | None:
        needle = subsystem_id.strip().lower()
        for subsystem in self._subsystems:
            if subsystem.id.lower() == needle:
                return subsystem
        return None

    @staticmethod
    def _tokens(text: str) -> set[str]:
        return {m.group(0).lower() for m in _TOKEN_RE.finditer(text or "")}

    @staticmethod
    def _normalize_path(path: str) -> str:
        return path.replace("\\", "/")

    def _keyword_matches(self, tokens: set[str], subsystem: SubsystemSpec) -> set[str]:
        matches: set[str] = set()
        for keyword in subsystem.keywords:
            lower = keyword.lower()
            parts = self._tokens(lower)
            if not parts:
                continue
            if parts.issubset(tokens) or any(part in tokens for part in parts):
                matches.add(keyword)
        return matches

    def _file_matches(self, hit_paths: list[str], subsystem: SubsystemSpec) -> set[str]:
        matches: set[str] = set()
        for path in hit_paths:
            for pattern in subsystem.file_globs:
                if fnmatch.fnmatch(path, pattern):
                    matches.add(path)
        return matches

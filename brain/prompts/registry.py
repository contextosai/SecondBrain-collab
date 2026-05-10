"""PromptRegistryV2 — versioned, fingerprinted prompt registry.

Extends PromptStore without breaking it.  Unknown IDs fall back to
PromptStore.resolve().

Storage: ``~/.config/secondbrain/_registry.json`` (user config dir, not vault).

Usage::

    from brain.prompts.registry import PromptRegistryV2

    reg = PromptRegistryV2.default()
    reg.register("agentic.planner.system", "v1", "You are a planner...", tags=["agentic"])
    fp = reg.fingerprint("agentic.planner.system")
    print(fp.sha256)

    diff = reg.diff("agentic.planner.system", "v1", "v2")
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .store import PromptStore, PromptTemplate

logger = logging.getLogger(__name__)

_DEFAULT_REGISTRY_PATH = Path.home() / ".config" / "secondbrain" / "_registry.json"


# ---------------------------------------------------------------------------
# Data contracts
# ---------------------------------------------------------------------------


class PromptVersion(BaseModel):
    """One version of a registered prompt."""

    version: str
    sha256: str
    text: str
    tags: list[str] = Field(default_factory=list)
    registered_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class PromptFingerprint(BaseModel):
    """Stable identity for a prompt at its latest version."""

    prompt_id: str
    version: str
    sha256: str
    last_changed: datetime


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class PromptRegistryV2:
    """Versioned, fingerprinted prompt registry.

    Falls back to ``PromptStore`` for IDs that have not been explicitly
    registered.  The registry is persisted as a JSON sidecar so it survives
    process restarts.
    """

    def __init__(
        self,
        registry_path: Path | None = None,
        store: PromptStore | None = None,
    ) -> None:
        self._path = Path(registry_path or _DEFAULT_REGISTRY_PATH)
        self._store = store or PromptStore()
        self._data: dict[str, list[dict[str, Any]]] = {}  # id → [version dicts]
        self._loaded = False

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def default(cls, store: PromptStore | None = None) -> "PromptRegistryV2":
        """Create the default registry backed by ~/.config/secondbrain/_registry.json."""
        return cls(store=store)

    @classmethod
    def from_settings(cls, settings: Any) -> "PromptRegistryV2":
        """Create from runtime settings (uses store.overrides_dir if available)."""
        store = PromptStore.from_settings(settings)
        prompts_dir = getattr(getattr(settings, "paths", None), "prompts_dir", None)
        if prompts_dir is not None:
            registry_path = Path(prompts_dir).expanduser() / "_registry.json"
        else:
            registry_path = _DEFAULT_REGISTRY_PATH
        return cls(registry_path=registry_path, store=store)

    # ------------------------------------------------------------------
    # Write API
    # ------------------------------------------------------------------

    def register(
        self,
        prompt_id: str,
        version: str,
        text: str,
        tags: list[str] | None = None,
    ) -> PromptFingerprint:
        """Register or update a prompt version.

        If the same text is registered again under the same version, returns
        the existing fingerprint unchanged (idempotent).
        """
        self._ensure_loaded()
        sha = _sha256(text)
        versions = self._data.setdefault(prompt_id, [])

        # Check idempotency
        for v in versions:
            if v["version"] == version:
                if v["sha256"] == sha:
                    return self._to_fingerprint(prompt_id, v)
                # Text changed for same version label → replace
                v["text"] = text
                v["sha256"] = sha
                v["tags"] = tags or v.get("tags", [])
                v["registered_at"] = datetime.now(timezone.utc).isoformat()
                self._save()
                return self._to_fingerprint(prompt_id, v)

        entry: dict[str, Any] = {
            "version": version,
            "sha256": sha,
            "text": text,
            "tags": tags or [],
            "registered_at": datetime.now(timezone.utc).isoformat(),
        }
        versions.append(entry)
        self._save()
        return self._to_fingerprint(prompt_id, entry)

    # ------------------------------------------------------------------
    # Read API
    # ------------------------------------------------------------------

    def get(self, prompt_id: str, version: str = "latest") -> PromptTemplate:
        """Resolve a prompt by id + version.

        Falls back to PromptStore for unknown IDs.
        """
        self._ensure_loaded()
        versions = self._data.get(prompt_id)

        if versions:
            entry = self._resolve_version(versions, version)
            if entry is not None:
                return PromptTemplate(
                    prompt_id=prompt_id,
                    version=entry["version"],
                    text=entry["text"],
                    source=f"registry:{self._path}",
                    tags=frozenset(entry.get("tags", [])),
                )

        # Fall back to PromptStore
        return self._store.resolve(prompt_id)

    def fingerprint(self, prompt_id: str) -> PromptFingerprint:
        """Return fingerprint for the latest version of a prompt."""
        self._ensure_loaded()
        versions = self._data.get(prompt_id)
        if not versions:
            # Try to derive from PromptStore
            try:
                tmpl = self._store.resolve(prompt_id)
                sha = _sha256(tmpl.text)
                return PromptFingerprint(
                    prompt_id=prompt_id,
                    version=tmpl.version,
                    sha256=sha,
                    last_changed=datetime.now(timezone.utc),
                )
            except KeyError:
                raise KeyError(f"Prompt not registered: {prompt_id!r}")
        latest = versions[-1]
        return self._to_fingerprint(prompt_id, latest)

    def list_prompts(self) -> list[PromptFingerprint]:
        """Return fingerprints for all registered prompts (latest version each)."""
        self._ensure_loaded()
        result = []
        for prompt_id, versions in self._data.items():
            if versions:
                result.append(self._to_fingerprint(prompt_id, versions[-1]))
        result.sort(key=lambda fp: fp.prompt_id)
        return result

    def diff(self, prompt_id: str, v1: str, v2: str) -> str:
        """Return a unified diff between two versions of a prompt."""
        self._ensure_loaded()
        versions = self._data.get(prompt_id, [])
        e1 = self._resolve_version(versions, v1)
        e2 = self._resolve_version(versions, v2)
        if e1 is None:
            raise KeyError(f"Version {v1!r} not found for prompt {prompt_id!r}")
        if e2 is None:
            raise KeyError(f"Version {v2!r} not found for prompt {prompt_id!r}")
        lines1 = e1["text"].splitlines(keepends=True)
        lines2 = e2["text"].splitlines(keepends=True)
        return "".join(
            difflib.unified_diff(
                lines1, lines2, fromfile=f"{prompt_id}@{v1}", tofile=f"{prompt_id}@{v2}"
            )
        )

    def list_versions(self, prompt_id: str) -> list[str]:
        """Return all version labels for a prompt in registration order."""
        self._ensure_loaded()
        return [v["version"] for v in self._data.get(prompt_id, [])]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            self._data = raw if isinstance(raw, dict) else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("PromptRegistryV2: could not load %s: %s", self._path, exc)
            self._data = {}

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("PromptRegistryV2: could not save to %s: %s", self._path, exc)

    @staticmethod
    def _resolve_version(versions: list[dict], version: str) -> dict | None:
        if version == "latest":
            return versions[-1] if versions else None
        for v in versions:
            if v["version"] == version:
                return v
        return None

    @staticmethod
    def _to_fingerprint(prompt_id: str, entry: dict) -> PromptFingerprint:
        try:
            last_changed = datetime.fromisoformat(entry["registered_at"])
        except (KeyError, ValueError):
            last_changed = datetime.now(timezone.utc)
        return PromptFingerprint(
            prompt_id=prompt_id,
            version=entry["version"],
            sha256=entry["sha256"],
            last_changed=last_changed,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

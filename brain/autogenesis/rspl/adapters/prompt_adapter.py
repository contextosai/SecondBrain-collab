"""Prompt adapter — wraps :class:`brain.prompts.PromptStore` as an RSPL type.

Strategy
--------
``PromptStore`` already loads YAML prompt specs from disk and supports
multi-version lookups. Our adapter does **not** rewrite that store; it just
projects each prompt into an RSPL :class:`ResourceRecord` and routes SEPL's
``set_variables`` writes into a new version record. The original YAML files
on disk remain the source of truth for defaults; AGP's SQLite lineage
captures every *override* proposed by the evolution loop, so we never lose
history even when the on-disk prompts are regenerated.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from ..entity import EntityType, ResourceEntity, ResourceRecord
from ..manager import ContextManager
from ..version import VersionManager

log = logging.getLogger(__name__)


class PromptResourcePhi:
    """Callable adapter: ``phi(variables) → rendered prompt string``.

    Lets SEPL evaluate a prompt by running it with a concrete variable set.
    """

    def __init__(self, store: Any, prompt_id: str) -> None:
        self._store = store
        self._prompt_id = prompt_id

    def __call__(self, variables: dict[str, Any] | None = None, *, version: str | None = None):
        return self._store.render(self._prompt_id, variables or {}, version=version)


class PromptAdapter(ContextManager):
    """Bind PromptStore entries into RSPL."""

    type = EntityType.PROMPT

    def __init__(
        self,
        version_manager: VersionManager,
        *,
        store_factory: Callable[[], Any] | None = None,
    ) -> None:
        super().__init__(version_manager)
        self._store_factory = store_factory or _default_prompt_store
        self._store: Any | None = None
        self._seeded: bool = False

    # ------------------------------------------------------------------
    # Seeding from PromptStore
    # ------------------------------------------------------------------

    def _ensure_store(self) -> Any:
        if self._store is None:
            self._store = self._store_factory()
        return self._store

    def _seed_once(self) -> None:
        """Import every prompt-store entry as an RSPL record (first run only)."""
        if self._seeded:
            return
        self._seeded = True
        store = self._ensure_store()
        try:
            templates = store.load_all()
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("agp prompt adapter: store.load_all() failed: %s", exc)
            return

        for template in templates:
            prompt_id = getattr(template, "prompt_id", None)
            if not prompt_id:
                continue
            existing = self._vm.latest(self.type, prompt_id)
            if existing is not None:
                continue
            entity = ResourceEntity(
                type=EntityType.PROMPT,
                name=prompt_id,
                description=getattr(template, "description", "") or "",
                trainable=True,
                metadata={
                    "kind": getattr(template, "kind", ""),
                    "status": getattr(template, "status", ""),
                    "tags": sorted(getattr(template, "tags", []) or []),
                },
            )
            record = ResourceRecord(
                entity=entity,
                version=str(getattr(template, "version", "v1.0.0")) or "v1.0.0",
                impl_descriptor=f"prompt_store:{prompt_id}",
                init_params={"engine": getattr(template, "engine", "minimal")},
                exported_schemas={
                    "text": getattr(template, "text", None) or "",
                    "messages": [
                        {"role": m.role, "content": m.content}
                        for m in getattr(template, "messages", []) or []
                    ],
                    "variables": [
                        {
                            "name": v.name,
                            "type": v.type,
                            "required": v.required,
                            "default": v.default,
                        }
                        for v in getattr(template, "variables", []) or []
                    ],
                },
            )
            self._vm.commit(record)

    # ------------------------------------------------------------------
    # ContextManager overrides
    # ------------------------------------------------------------------

    def list(self) -> list[str]:  # noqa: A003
        self._seed_once()
        return super().list()

    def _materialise(self, record: ResourceRecord) -> Any:
        store = self._ensure_store()
        return PromptResourcePhi(store, record.name)

    def _extract_variables(self, record: ResourceRecord) -> dict[str, Any]:
        """SEPL-facing variable surface: the editable prompt text + message list."""
        schemas = record.exported_schemas
        return {
            "text": schemas.get("text", ""),
            "messages": list(schemas.get("messages", []) or []),
        }

    def _apply_variables(
        self,
        current: ResourceRecord,
        variables: dict[str, Any],
    ) -> ResourceRecord:
        merged_schemas = dict(current.exported_schemas)
        if "text" in variables:
            merged_schemas["text"] = str(variables["text"])
        if "messages" in variables:
            merged_schemas["messages"] = list(variables["messages"] or [])
        return ResourceRecord(
            entity=current.entity,
            version=current.version,
            impl_descriptor=current.impl_descriptor,
            init_params=dict(current.init_params),
            exported_schemas=merged_schemas,
            parent_version=current.version,
            tags=[*current.tags, "sepl_variable_update"],
        )


# ----------------------------------------------------------------------
# Factory
# ----------------------------------------------------------------------


def _default_prompt_store() -> Any:
    """Build the default PromptStore lazily; swallow import errors for tests."""
    try:
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        return PromptStore.from_settings(settings)
    except Exception as exc:  # pragma: no cover - fallback for tests
        log.debug("agp prompt adapter: using no-op PromptStore (%s)", exc)

        class _NullStore:
            def load_all(self):  # noqa: D401
                return []

            def render(self, *_args, **_kwargs):
                return ""

        return _NullStore()


__all__ = ["PromptAdapter", "PromptResourcePhi"]

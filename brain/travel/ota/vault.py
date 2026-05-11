"""Local-first isolated vault interface for travel preferences and profile metadata."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TravelProfileVault:
    """File-backed isolated storage for stable travel profile data.

    This is intentionally isolated from conversation logs. The implementation is
    local-first and can be upgraded to encrypted-at-rest without changing callers.
    """

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir) / "travel_vault"
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def save_preferences(self, user_id: str, preferences: dict[str, Any], *, consent: bool) -> bool:
        if not consent:
            return False
        payload = self._read_json(self._path(user_id, "preferences"))
        payload.update(preferences)
        payload["_updated_at"] = _utc_now()
        self._write_json(self._path(user_id, "preferences"), payload)
        return True

    def load_preferences(self, user_id: str) -> dict[str, Any]:
        payload = self._read_json(self._path(user_id, "preferences"))
        payload.pop("_updated_at", None)
        return payload

    def save_travelers(
        self, user_id: str, travelers: list[dict[str, Any]], *, consent: bool
    ) -> bool:
        if not consent:
            return False
        self._write_json(
            self._path(user_id, "travelers"),
            {"travelers": travelers, "_updated_at": _utc_now()},
        )
        return True

    def save_document_metadata(
        self, user_id: str, metadata: dict[str, Any], *, consent: bool
    ) -> bool:
        if not consent:
            return False
        payload = self._read_json(self._path(user_id, "documents"))
        payload.update(metadata)
        payload["_updated_at"] = _utc_now()
        self._write_json(self._path(user_id, "documents"), payload)
        return True

    def save_loyalty(self, user_id: str, loyalty: dict[str, Any], *, consent: bool) -> bool:
        if not consent:
            return False
        payload = self._read_json(self._path(user_id, "loyalty"))
        payload.update(loyalty)
        payload["_updated_at"] = _utc_now()
        self._write_json(self._path(user_id, "loyalty"), payload)
        return True

    def _path(self, user_id: str, scope: str) -> Path:
        safe_user = "".join(ch for ch in user_id if ch.isalnum() or ch in {"_", "-"}) or "default"
        return self.base_dir / f"{safe_user}_{scope}.json"

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    @staticmethod
    def _write_json(path: Path, payload: dict[str, Any]) -> None:
        path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")

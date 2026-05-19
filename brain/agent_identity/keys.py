"""Local key material for SecondBrain agent identity claims."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from brain.agent_identity.claim import LocalIdentityIssuer

DEFAULT_IDENTITY_KEY_FILE = "agent_identity_signing_key.json"
DEFAULT_LOCAL_ISSUER = "secondbrain.local"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class LocalIdentityKeyMaterial(BaseModel):
    """Persisted local HMAC key material for short-lived identity claims."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    key_id: str
    secret: str
    issuer: str = DEFAULT_LOCAL_ISSUER
    created_at: str
    rotated_from_key_id: str = ""

    @field_validator("key_id", "secret", "issuer", "created_at")
    @classmethod
    def _require_nonempty(cls, value: str) -> str:
        if not value:
            raise ValueError("Key material field cannot be empty.")
        return value


@dataclass
class LocalIdentityKeyStore:
    """Create, load, and rotate local identity-signing key material."""

    state_dir: Path
    file_name: str = DEFAULT_IDENTITY_KEY_FILE
    issuer: str = DEFAULT_LOCAL_ISSUER

    def __post_init__(self) -> None:
        self.state_dir = Path(self.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    @property
    def key_path(self) -> Path:
        return self.state_dir / self.file_name

    def load(self) -> LocalIdentityKeyMaterial | None:
        """Load existing key material, returning None for missing or invalid files."""

        payload = self._load_payload()
        if payload is None:
            return None
        try:
            material = LocalIdentityKeyMaterial.model_validate(payload)
        except (ValueError, TypeError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None
        self._restrict_key_permissions()
        return material

    def load_or_create(self) -> LocalIdentityKeyMaterial:
        """Load existing key material, or create a new local key."""

        material = self.load()
        if material is not None:
            return material
        material = self._new_material()
        self._write_material(material)
        return material

    def rotate(self) -> LocalIdentityKeyMaterial:
        """Replace the local key while keeping previous keys trusted."""

        payload = self._load_payload() or {}
        previous = self.load()
        trusted_keys = self._trusted_entries_from_payload(payload)
        if previous is not None:
            trusted_keys = self._prepend_trusted_previous(previous, trusted_keys)
        material = self._new_material(
            rotated_from_key_id=previous.key_id if previous is not None else ""
        )
        self._write_material(material, trusted_keys=trusted_keys)
        return material

    def identity_issuer(self) -> LocalIdentityIssuer:
        """Return a LocalIdentityIssuer backed by persisted key material."""

        material = self.load_or_create()
        trusted_secrets = {trusted.key_id: trusted.secret for trusted in self.trusted_materials()}
        return LocalIdentityIssuer(
            issuer=material.issuer,
            key_id=material.key_id,
            secret=material.secret,
            trusted_secrets=trusted_secrets,
        )

    def trusted_materials(self) -> tuple[LocalIdentityKeyMaterial, ...]:
        """Return trusted previous keys accepted for claim verification."""

        payload = self._load_payload()
        if payload is None:
            return ()
        trusted: list[LocalIdentityKeyMaterial] = []
        seen: set[str] = set()
        active_key_id = str(payload.get("key_id", "")).strip()
        for entry in self._trusted_entries_from_payload(payload):
            try:
                material = LocalIdentityKeyMaterial.model_validate(entry)
            except (
                ValueError,
                TypeError,
            ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
            if material.key_id == active_key_id or material.key_id in seen:
                continue
            trusted.append(material)
            seen.add(material.key_id)
        return tuple(trusted)

    def _new_material(self, *, rotated_from_key_id: str = "") -> LocalIdentityKeyMaterial:
        return LocalIdentityKeyMaterial(
            key_id=f"kid_{secrets.token_hex(8)}",
            secret=secrets.token_urlsafe(48),
            issuer=self.issuer,
            created_at=_utc_now_iso(),
            rotated_from_key_id=rotated_from_key_id,
        )

    def _write_material(
        self,
        material: LocalIdentityKeyMaterial,
        *,
        trusted_keys: list[dict[str, Any]] | None = None,
    ) -> None:
        payload = material.model_dump(mode="json")
        payload["trusted_keys"] = list(trusted_keys or [])
        self._write_payload(payload)

    def _write_payload(self, payload: dict[str, Any]) -> None:
        serialized = json.dumps(
            payload,
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        with os.fdopen(os.open(self.key_path, flags, 0o600), "w", encoding="utf-8") as fh:
            fh.write(f"{serialized}\n")
        self._restrict_key_permissions()

    def _restrict_key_permissions(self) -> None:
        try:
            self.key_path.chmod(0o600)
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass

    def _load_payload(self) -> dict[str, Any] | None:
        if not self.key_path.exists():
            return None
        try:
            payload = json.loads(self.key_path.read_text(encoding="utf-8"))
        except (
            OSError,
            json.JSONDecodeError,
        ):  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None
        if not isinstance(payload, dict):
            return None
        return payload

    @staticmethod
    def _trusted_entries_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for entry in payload.get("trusted_keys", []):
            if not isinstance(entry, dict):
                continue
            key_id = str(entry.get("key_id", "")).strip()
            secret = str(entry.get("secret", "")).strip()
            issuer = str(entry.get("issuer", "")).strip()
            created_at = str(entry.get("created_at", "")).strip()
            if key_id and secret and issuer and created_at:
                entries.append(dict(entry))
        return entries

    @staticmethod
    def _prepend_trusted_previous(
        previous: LocalIdentityKeyMaterial,
        trusted_keys: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        seen = {str(entry.get("key_id", "")).strip() for entry in trusted_keys}
        if previous.key_id in seen:
            return trusted_keys
        previous_payload = previous.model_dump(mode="json")
        previous_payload["retired_at"] = _utc_now_iso()
        return [previous_payload, *trusted_keys]


def local_identity_issuer(state_dir: Path | str) -> LocalIdentityIssuer:
    """Return a persisted local identity issuer for a state directory."""

    return LocalIdentityKeyStore(Path(state_dir)).identity_issuer()

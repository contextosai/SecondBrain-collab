"""Per-machine identity record.

Each install of SecondBrain gets a stable identity stored at
``<state_dir>/identity/host.json``. This pins:

- ``machine_id``  — random ULID-like token, generated once per install
- ``hostname``    — the host name at first-write time (purely advisory)
- ``label``       — operator-friendly label (defaults to hostname)
- ``created_at``  — first-write ISO timestamp
- ``schema_version``

Why a stable id rather than just ``socket.gethostname()``?

- Hostnames change (laptops are renamed, VMs are reimaged); the id
  shouldn't.
- Two machines may legitimately share a hostname behind NAT.
- Multi-machine coordination (heartbeat fleet, audit logs, event
  correlation) needs a stable per-install identifier.

The hostname is still preserved as a *display* field so logs and CLI
output remain readable.

This module is intentionally tiny. It writes once, then becomes a pure
reader. Tests can override the path with ``identity_path()``.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from brain.utils.atomic_write import atomic_write_json

SCHEMA_VERSION = 1
_FILENAME = "host.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_machine_id() -> str:
    # 16 bytes of randomness, hex-encoded → 32 chars. Safe across hosts
    # without a coordination service.
    return secrets.token_hex(16)


def identity_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "identity"


def identity_path(state_dir: Path) -> Path:
    return identity_dir(state_dir) / _FILENAME


@dataclass(slots=True)
class HostIdentity:
    machine_id: str
    hostname: str
    label: str
    created_at: str
    schema_version: int = SCHEMA_VERSION
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "HostIdentity":
        return cls(
            machine_id=str(data.get("machine_id") or _new_machine_id()),
            hostname=str(data.get("hostname") or socket.gethostname()),
            label=str(data.get("label") or data.get("hostname") or socket.gethostname()),
            created_at=str(data.get("created_at") or _now_iso()),
            schema_version=int(data.get("schema_version", SCHEMA_VERSION)),
            extra=dict(data.get("extra") or {}),
        )


def ensure_identity(
    state_dir: Path,
    *,
    label_override: Optional[str] = None,
) -> HostIdentity:
    """Read the identity, or create one if it doesn't exist yet.

    Idempotent: subsequent calls return the same record. The optional
    ``label_override`` is only applied when the file is created — to
    rename later, use ``rename_identity()``.
    """
    path = identity_path(state_dir)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return HostIdentity.from_dict(data)
        except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            # Corrupted — fall through and recreate.
            pass
    hostname = socket.gethostname() or "unknown"
    identity = HostIdentity(
        machine_id=_new_machine_id(),
        hostname=hostname,
        label=label_override or hostname,
        created_at=_now_iso(),
    )
    atomic_write_json(path, identity.to_dict(), mode=0o600)
    return identity


def read_identity(state_dir: Path) -> Optional[HostIdentity]:
    """Read the identity if present, without creating one."""
    path = identity_path(state_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    return HostIdentity.from_dict(data)


def rename_identity(state_dir: Path, label: str) -> HostIdentity:
    """Update the human-readable label, preserving ``machine_id``."""
    identity = ensure_identity(state_dir)
    identity.label = str(label).strip() or identity.label
    atomic_write_json(identity_path(state_dir), identity.to_dict(), mode=0o600)
    return identity


def env_machine_id_override() -> Optional[str]:
    """Allow ``SB_MACHINE_ID`` to pin the id in tests / ephemeral envs."""
    value = os.environ.get("SB_MACHINE_ID")
    return value.strip() if value and value.strip() else None


__all__ = [
    "SCHEMA_VERSION",
    "HostIdentity",
    "identity_dir",
    "identity_path",
    "ensure_identity",
    "read_identity",
    "rename_identity",
    "env_machine_id_override",
]

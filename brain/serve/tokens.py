"""Local serve bearer-token lifecycle helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .services import init_settings, utc_now


AUTH_FILE_NAME = "serve_auth.json"
GENERATED_AUTH_TOKEN_BYTES = 32
MIN_MANAGED_AUTH_TOKEN_LENGTH = 32
INVALID_PERSISTED_AUTH_TOKENS = frozenset(
    {
        # Temporary preview builds used this fixed value. Never keep it as the
        # daemon bearer token once auth persistence is active.
        "trust-preview",
    }
)
WEAK_AUTH_TOKENS = frozenset({*INVALID_PERSISTED_AUTH_TOKENS, "changeme-please"})


@dataclass(frozen=True)
class ServeTokenInspection:
    """Non-secret inspection view for the local serve auth token."""

    path: Path
    file_exists: bool
    file_token_present: bool
    file_token_usable: bool
    file_token_fingerprint: str | None
    updated_at: str | None
    file_mode: str | None
    file_mode_secure: bool | None
    env_token_present: bool
    env_token_fingerprint: str | None
    active_source: str
    active_fingerprint: str | None
    env_overrides_file: bool
    issues: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "file_exists": self.file_exists,
            "file_token_present": self.file_token_present,
            "file_token_usable": self.file_token_usable,
            "file_token_fingerprint": self.file_token_fingerprint,
            "updated_at": self.updated_at,
            "file_mode": self.file_mode,
            "file_mode_secure": self.file_mode_secure,
            "env_token_present": self.env_token_present,
            "env_token_fingerprint": self.env_token_fingerprint,
            "active_source": self.active_source,
            "active_fingerprint": self.active_fingerprint,
            "env_overrides_file": self.env_overrides_file,
            "issues": list(self.issues),
        }


def generate_auth_token() -> str:
    """Generate a high-entropy local serve bearer token."""
    return secrets.token_urlsafe(GENERATED_AUTH_TOKEN_BYTES)


def normalize_auth_token_value(value: str | None) -> str:
    """Normalize copied token values, bearer headers, and auth-file snippets."""
    token = str(value or "").strip()
    if not token:
        return ""
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    try:
        parsed = json.loads(token)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, str):
        return parsed.strip()
    if isinstance(parsed, dict):
        return str(parsed.get("token", "")).strip()
    match = re.search(r'"token"\s*:\s*"((?:\\.|[^"\\])*)"', token)
    if match:
        try:
            return str(json.loads(f'"{match.group(1)}"')).strip()
        except json.JSONDecodeError:
            return match.group(1).strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1].strip()
    return token


def auth_token_path() -> Path:
    """Return the local auth token path under the configured state directory."""
    settings = init_settings()
    return settings.paths.state_dir / AUTH_FILE_NAME


def token_fingerprint(token: str) -> str | None:
    """Return a short non-secret fingerprint for status and audit output."""
    normalized = normalize_auth_token_value(token)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def is_weak_auth_token(token: str) -> bool:
    """Return True for known placeholder or insufficient managed tokens."""
    normalized = normalize_auth_token_value(token)
    return normalized in WEAK_AUTH_TOKENS or len(normalized) < MIN_MANAGED_AUTH_TOKEN_LENGTH


def validate_managed_auth_token(token: str) -> str:
    """Normalize and validate a token supplied to the management CLI."""
    normalized = normalize_auth_token_value(token)
    if not normalized:
        raise ValueError("Serve token cannot be empty.")
    if is_weak_auth_token(normalized):
        raise ValueError(
            f"Serve token must be at least {MIN_MANAGED_AUTH_TOKEN_LENGTH} characters "
            "and cannot be a known placeholder."
        )
    return normalized


def load_persisted_auth_token(path: Path | None = None) -> tuple[str, dict[str, Any], Path]:
    """Load the persisted token without creating or rotating it."""
    token_path = path or auth_token_path()
    if not token_path.exists():
        return "", {}, token_path
    try:
        payload = json.loads(token_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return "", {}, token_path
    if not isinstance(payload, dict):
        return "", {}, token_path
    return normalize_auth_token_value(str(payload.get("token", ""))), payload, token_path


def persisted_auth_token_usable(token: str) -> bool:
    """Return True when a persisted token can be reused by the daemon."""
    return bool(token) and token not in INVALID_PERSISTED_AUTH_TOKENS


def write_local_auth_token(token: str, path: Path | None = None) -> Path:
    """Persist a local serve token with owner-only file permissions."""
    normalized = normalize_auth_token_value(token)
    if not normalized:
        raise ValueError("Serve token cannot be empty.")
    token_path = path or auth_token_path()
    token_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"token": normalized, "updated_at": utc_now()}
    tmp_path = token_path.with_name(f".{token_path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, indent=2)
            handle.write("\n")
        os.replace(str(tmp_path), str(token_path))
        token_path.chmod(0o600)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    return token_path


def ensure_local_auth_token(*, explicit_token: str | None = None) -> tuple[str, Path]:
    """Return local daemon auth token and persist it under state_dir."""
    path = auth_token_path()
    explicit = normalize_auth_token_value(explicit_token or "")
    env_token = normalize_auth_token_value(os.environ.get("SB_SERVE_TOKEN", ""))
    if explicit:
        token = explicit
    elif env_token:
        token = env_token
    else:
        token, _, _ = load_persisted_auth_token(path)
        if not persisted_auth_token_usable(token):
            token = generate_auth_token()
    write_local_auth_token(token, path)
    return token, path


def init_managed_auth_token(*, explicit_token: str | None = None) -> tuple[str, Path, str]:
    """Create or reuse a token for explicit token-management workflows."""
    path = auth_token_path()
    if explicit_token is not None:
        token = validate_managed_auth_token(explicit_token)
        write_local_auth_token(token, path)
        return token, path, "explicit"

    env_token = normalize_auth_token_value(os.environ.get("SB_SERVE_TOKEN", ""))
    if env_token:
        token = validate_managed_auth_token(env_token)
        write_local_auth_token(token, path)
        return token, path, "env"

    token, _, _ = load_persisted_auth_token(path)
    if persisted_auth_token_usable(token) and not is_weak_auth_token(token):
        write_local_auth_token(token, path)
        return token, path, "file"

    token = generate_auth_token()
    write_local_auth_token(token, path)
    return token, path, "generated"


def rotate_managed_auth_token(*, explicit_token: str | None = None) -> tuple[str, Path]:
    """Generate or set a new managed local serve token."""
    token = (
        validate_managed_auth_token(explicit_token)
        if explicit_token is not None
        else generate_auth_token()
    )
    path = write_local_auth_token(token)
    return token, path


def inspect_local_auth_token(path: Path | None = None) -> ServeTokenInspection:
    """Inspect token state without revealing or creating a token."""
    token_path = path or auth_token_path()
    file_token, payload, _ = load_persisted_auth_token(token_path)
    env_token = normalize_auth_token_value(os.environ.get("SB_SERVE_TOKEN", ""))
    file_exists = token_path.exists()
    mode: int | None = None
    if file_exists:
        mode = token_path.stat().st_mode & 0o777

    issues: list[str] = []
    file_usable = persisted_auth_token_usable(file_token)
    file_mode_secure = None if mode is None else mode == 0o600
    if file_exists and file_mode_secure is False:
        issues.append("auth file permissions should be 0600")
    if file_exists and not file_token:
        issues.append("auth file exists but does not contain a token")
    if file_token and not file_usable:
        issues.append("auth file token is a retired placeholder and should be rotated")
    if file_token and is_weak_auth_token(file_token):
        issues.append("auth file token is weak; rotate it")
    if env_token and is_weak_auth_token(env_token):
        issues.append("SB_SERVE_TOKEN is weak; export a newly generated token")

    active_source = "none"
    active_fingerprint = None
    if env_token:
        active_source = "env"
        active_fingerprint = token_fingerprint(env_token)
    elif file_usable:
        active_source = "file"
        active_fingerprint = token_fingerprint(file_token)

    return ServeTokenInspection(
        path=token_path,
        file_exists=file_exists,
        file_token_present=bool(file_token),
        file_token_usable=file_usable,
        file_token_fingerprint=token_fingerprint(file_token) if file_token else None,
        updated_at=str(payload.get("updated_at") or "") if payload else None,
        file_mode=(f"{mode:04o}" if mode is not None else None),
        file_mode_secure=file_mode_secure,
        env_token_present=bool(env_token),
        env_token_fingerprint=token_fingerprint(env_token) if env_token else None,
        active_source=active_source,
        active_fingerprint=active_fingerprint,
        env_overrides_file=bool(env_token and file_token),
        issues=issues,
    )


def active_auth_token(*, create: bool = False) -> tuple[str, Path, str]:
    """Return the active token for scripts, optionally creating one."""
    env_token = normalize_auth_token_value(os.environ.get("SB_SERVE_TOKEN", ""))
    if env_token:
        if not create or not is_weak_auth_token(env_token):
            return env_token, auth_token_path(), "env"
    token, _, path = load_persisted_auth_token()
    if persisted_auth_token_usable(token) and (not create or not is_weak_auth_token(token)):
        return token, path, "file"
    if not create:
        return "", path, "none"
    token = generate_auth_token()
    path = write_local_auth_token(token, path)
    return token, path, "generated"

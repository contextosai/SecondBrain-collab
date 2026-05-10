"""Shared helpers for per-automation invoke tokens and GitHub webhook signatures."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def hash_automation_invoke_token(plain: str) -> str:
    """Return hex-encoded SHA-256 of the plaintext token."""
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def verify_automation_invoke_token(plain: str, sha256_hex: str | None) -> bool:
    if not sha256_hex or not plain:
        return False
    try:
        expected = bytes.fromhex(sha256_hex)
    except ValueError:
        return False
    digest = hashlib.sha256(plain.encode("utf-8")).digest()
    return hmac.compare_digest(digest, expected)


def generate_automation_invoke_token() -> tuple[str, str]:
    """Return (plaintext, sha256_hex) for storage."""
    plain = secrets.token_urlsafe(32)
    return plain, hash_automation_invoke_token(plain)


def verify_github_webhook_signature(*, body: bytes, signature_header: str, secret: str) -> bool:
    """Verify GitHub `X-Hub-Signature-256` (format: \"sha256=<hex>\")."""
    if not secret or not signature_header or not body:
        return False
    prefix = "sha256="
    sig = signature_header.strip()
    if not sig.startswith(prefix):
        return False
    try:
        expected = bytes.fromhex(sig[len(prefix) :].strip())
    except ValueError:
        return False
    mac = hmac.new(secret.encode("utf-8"), msg=body, digestmod=hashlib.sha256).digest()
    return hmac.compare_digest(mac, expected)

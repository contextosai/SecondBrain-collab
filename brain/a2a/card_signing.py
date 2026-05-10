"""Agent-card signing and verification for the local A2A gateway."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _b64url_bytes(payload: bytes) -> str:
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _b64url_json(payload: dict[str, Any]) -> str:
    return _b64url_bytes(
        json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    )


@dataclass(frozen=True)
class A2ACardVerificationResult:
    ok: bool
    key_id: str | None = None
    error: str | None = None


@dataclass
class A2AAgentCardSigner:
    state_dir: Path
    file_name: str = "a2a_card_signing_key.json"

    def __post_init__(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)

    @property
    def key_path(self) -> Path:
        return self.state_dir / self.file_name

    def _restrict_key_permissions(self) -> None:
        try:
            self.key_path.chmod(0o600)
        except OSError:
            pass

    def _load_or_create_key(self) -> tuple[str, str]:
        if self.key_path.exists():
            try:
                payload = json.loads(self.key_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                payload = {}
            key_id = str(payload.get("key_id", "")).strip()
            secret = str(payload.get("secret", "")).strip()
            if key_id and secret:
                self._restrict_key_permissions()
                return key_id, secret

        key_id = f"kid_{secrets.token_hex(8)}"
        secret = secrets.token_urlsafe(48)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        with os.fdopen(os.open(self.key_path, flags, 0o600), "w", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "key_id": key_id,
                        "secret": secret,
                        "created_at": _utc_now_iso(),
                    },
                    ensure_ascii=True,
                    indent=2,
                )
                + "\n"
            )
        self._restrict_key_permissions()
        return key_id, secret

    @staticmethod
    def _canonical_payload(card: dict[str, Any]) -> bytes:
        payload = json.loads(json.dumps(card, ensure_ascii=True))
        payload.pop("signatures", None)
        return json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

    @staticmethod
    def _signature_value(secret: str, card: dict[str, Any]) -> str:
        digest = hmac.new(
            secret.encode("utf-8"),
            A2AAgentCardSigner._canonical_payload(card),
            hashlib.sha256,
        ).digest()
        return _b64url_bytes(digest)

    @staticmethod
    def _jws_signature_value(secret: str, protected: str, card: dict[str, Any]) -> str:
        payload = _b64url_bytes(A2AAgentCardSigner._canonical_payload(card))
        signing_input = f"{protected}.{payload}".encode("utf-8")
        digest = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        return _b64url_bytes(digest)

    def sign_card(self, card: dict[str, Any]) -> dict[str, Any]:
        key_id, secret = self._load_or_create_key()
        signed = json.loads(json.dumps(card, ensure_ascii=True))
        protected = _b64url_json({"alg": "HS256", "kid": key_id})
        signed["signatures"] = [
            {
                "protected": protected,
                "signature": self._jws_signature_value(secret, protected, signed),
                "header": {"issuedAt": _utc_now_iso()},
            }
        ]
        return signed

    def verify_card(self, card: dict[str, Any]) -> A2ACardVerificationResult:
        key_id, secret = self._load_or_create_key()
        signatures = card.get("signatures")
        if not isinstance(signatures, list) or not signatures:
            return A2ACardVerificationResult(ok=False, error="Missing signatures.")
        for signature in signatures:
            if not isinstance(signature, dict):
                continue
            protected = str(signature.get("protected") or "")
            if protected:
                try:
                    protected_payload = json.loads(
                        base64.urlsafe_b64decode(protected + "=" * (-len(protected) % 4))
                    )
                except (ValueError, json.JSONDecodeError):
                    continue
                if str(protected_payload.get("kid", "")) != key_id:
                    continue
                actual = str(signature.get("signature", ""))
                if not actual:
                    return A2ACardVerificationResult(
                        ok=False, key_id=key_id, error="Missing signature value."
                    )
                expected = self._jws_signature_value(secret, protected, card)
                if hmac.compare_digest(actual, expected):
                    return A2ACardVerificationResult(ok=True, key_id=key_id)
                return A2ACardVerificationResult(
                    ok=False,
                    key_id=key_id,
                    error="Signature mismatch.",
                )
            if str(signature.get("kid", "")) != key_id:
                continue
            actual = str(signature.get("sig", ""))
            if not actual:
                return A2ACardVerificationResult(
                    ok=False, key_id=key_id, error="Missing signature value."
                )
            expected = self._signature_value(secret, card)
            if hmac.compare_digest(actual, expected):
                return A2ACardVerificationResult(ok=True, key_id=key_id)
            return A2ACardVerificationResult(
                ok=False,
                key_id=key_id,
                error="Signature mismatch.",
            )
        return A2ACardVerificationResult(ok=False, key_id=key_id, error="Unknown key id.")

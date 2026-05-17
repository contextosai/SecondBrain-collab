"""A2A agent-card signing key rotation tests."""

from __future__ import annotations

import base64
import json
from typing import Any

from brain.a2a import A2AAgentCardSigner


def _card(name: str = "Signing Agent") -> dict[str, Any]:
    return {
        "protocolVersion": "0.3.0",
        "name": name,
        "description": "Local signing test agent",
        "url": "internal://a2a/signing",
        "capabilities": {"streaming": True},
        "skills": [],
    }


def _signature_key_id(signed_card: dict[str, Any]) -> str:
    signature = signed_card["signatures"][0]
    protected = signature["protected"]
    padded = str(protected) + "=" * (-len(str(protected)) % 4)

    payload = json.loads(base64.urlsafe_b64decode(padded))
    return str(payload["kid"])


def test_a2a_card_rotation_trusts_previous_key(test_env) -> None:
    signer = A2AAgentCardSigner(state_dir=test_env["state"])
    old_signed = signer.sign_card(_card())
    old_key_id = _signature_key_id(old_signed)

    new_key_id = signer.rotate_key()
    new_signed = signer.sign_card(_card("Rotated Signing Agent"))

    assert new_key_id != old_key_id
    assert _signature_key_id(new_signed) == new_key_id
    assert signer.verify_card(old_signed).ok is True
    assert signer.verify_card(old_signed).key_id == old_key_id
    assert signer.verify_card(new_signed).ok is True
    assert signer.verify_card(new_signed).key_id == new_key_id

    payload = json.loads(signer.key_path.read_text(encoding="utf-8"))
    assert payload["key_id"] == new_key_id
    assert payload["trusted_keys"][0]["key_id"] == old_key_id
    assert payload["trusted_keys"][0]["retired_at"].endswith("Z")


def test_a2a_card_rotation_preserves_single_key_file_compatibility(test_env) -> None:
    signer = A2AAgentCardSigner(state_dir=test_env["state"])
    signer.key_path.write_text(
        json.dumps(
            {
                "key_id": "kid_legacy",
                "secret": "legacy-secret",
                "created_at": "2026-05-17T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    legacy_signed = signer.sign_card(_card("Legacy Signing Agent"))
    new_key_id = signer.rotate_key()

    assert new_key_id != "kid_legacy"
    assert signer.verify_card(legacy_signed).ok is True
    assert signer.verify_card(legacy_signed).key_id == "kid_legacy"

    payload = json.loads(signer.key_path.read_text(encoding="utf-8"))
    assert payload["key_id"] == new_key_id
    assert payload["trusted_keys"][0]["key_id"] == "kid_legacy"
    assert payload["trusted_keys"][0]["secret"] == "legacy-secret"


def test_a2a_card_verify_rejects_keys_not_in_trust_store(test_env) -> None:
    first = A2AAgentCardSigner(state_dir=test_env["state"] / "first")
    second = A2AAgentCardSigner(state_dir=test_env["state"] / "second")

    signed_by_second = second.sign_card(_card("Untrusted Signing Agent"))

    verified = first.verify_card(signed_by_second)

    assert verified.ok is False
    assert verified.error == "Unknown key id."

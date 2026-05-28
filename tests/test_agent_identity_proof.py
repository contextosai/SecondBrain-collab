"""Unit tests for :mod:`brain.agent_identity.proof`.

These tests pin down the *security-critical* contract of the proof
layer: signatures must verify, tampering must be detected, expired
claims must be rejected, replays must be blocked, and unknown signing
keys must not be silently accepted.

We use real Ed25519 keys (cheap) so these are honest end-to-end checks
rather than mocked-out shape tests.
"""

from __future__ import annotations

import base64
import json
import uuid
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

import pytest

from brain.agent_identity import (
    AgentBillOfMaterials,
    ExpiredClaim,
    IdentityClaim,
    IdentitySigner,
    IdentityVerifier,
    InvalidSignature,
    JwtEnvelope,
    JwtHeader,
    ReplayedJti,
    SessionSource,
    SignedIdentityClaim,
    UnknownKid,
    decode_jwt,
    encode_jwt,
    generate_keypair,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_claim(*, subject: str = "agent:sb/test@1.0.0", run_id: str = "run_x") -> IdentityClaim:
    now = datetime.now(timezone.utc)
    return IdentityClaim(
        issuer="secondbrain.local",
        subject=subject,
        run_id=run_id,
        not_before=now.isoformat().replace("+00:00", "Z"),
        expires_at=(now + timedelta(seconds=300)).isoformat().replace("+00:00", "Z"),
    )


def _make_abom() -> AgentBillOfMaterials:
    return AgentBillOfMaterials(
        agent_version="1.2.3",
        agent_harness_id="sb-kernel-runtime/22",
        running_location="local",
        session_source=SessionSource.CLI,
    )


# ---------------------------------------------------------------------------
# Key generation
# ---------------------------------------------------------------------------


def test_generate_keypair_returns_32_byte_raw_keys():
    """Ed25519 raw keys are exactly 32 bytes each."""

    private, public = generate_keypair()
    assert isinstance(private, bytes)
    assert isinstance(public, bytes)
    assert len(private) == 32
    assert len(public) == 32


def test_generate_keypair_is_random():
    """Two consecutive keypairs differ — generator isn't deterministic."""

    p1, _ = generate_keypair()
    p2, _ = generate_keypair()
    assert p1 != p2


# ---------------------------------------------------------------------------
# Sign / verify roundtrip
# ---------------------------------------------------------------------------


def test_sign_then_verify_roundtrip():
    """A freshly signed claim verifies with the matching public key."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    verifier = IdentityVerifier(public_keys={"k1": public})
    out = verifier.verify(signed.envelope)
    assert out.claim.subject == "agent:sb/test@1.0.0"
    assert out.abom.agent_version == "1.2.3"
    assert out.kid == "k1"
    assert out.jti == signed.jti


def test_signed_identity_claim_is_frozen():
    """The signed claim value type is frozen — no in-place mutation."""

    private, _ = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)
    with pytest.raises(FrozenInstanceError):
        signed.jti = "other"  # type: ignore[misc]


def test_signed_identity_claim_to_dict_roundtrips_payload_fields():
    """to_dict surfaces the load-bearing envelope + replay metadata."""

    private, _ = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="kabc")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)
    data = signed.to_dict()
    assert data["encoded"] == signed.envelope.encoded
    assert data["kid"] == "kabc"
    assert data["iat"] == signed.issued_at
    assert data["exp"] == signed.expires_at
    assert data["jti"] == signed.jti


# ---------------------------------------------------------------------------
# Tampering
# ---------------------------------------------------------------------------


def test_tampered_payload_raises_invalid_signature():
    """Mutating the payload segment of the JWS makes verification fail."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    h, p, s = signed.envelope.encoded.split(".")
    # Decode payload, mutate a field, re-encode (signature now stale).
    payload = json.loads(_b64url_decode(p).decode())
    payload["claim"]["sub"] = "agent:sb/attacker@1.0.0"
    tampered_payload = _b64url_encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    )
    tampered = JwtEnvelope(
        header=signed.envelope.header,
        payload=payload,
        signature=signed.envelope.signature,
        encoded=f"{h}.{tampered_payload}.{s}",
    )

    verifier = IdentityVerifier(public_keys={"k1": public})
    with pytest.raises(InvalidSignature):
        verifier.verify(tampered)


def test_tampered_signature_raises_invalid_signature():
    """Mutating the signature segment makes verification fail."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    h, p, s = signed.envelope.encoded.split(".")
    # Flip the last byte of the signature.
    sig_bytes = bytearray(_b64url_decode(s))
    sig_bytes[-1] ^= 0xFF
    tampered_sig = _b64url_encode(bytes(sig_bytes))
    tampered = JwtEnvelope(
        header=signed.envelope.header,
        payload=signed.envelope.payload,
        signature=bytes(sig_bytes),
        encoded=f"{h}.{p}.{tampered_sig}",
    )

    verifier = IdentityVerifier(public_keys={"k1": public})
    with pytest.raises(InvalidSignature):
        verifier.verify(tampered)


def test_malformed_envelope_raises_invalid_signature():
    """An envelope that isn't 3 dot-separated segments is rejected outright."""

    private, public = generate_keypair()
    bad = JwtEnvelope(
        header=JwtHeader(kid="k1"),
        payload={},
        signature=b"",
        encoded="not.a.valid.jws",
    )
    verifier = IdentityVerifier(public_keys={"k1": public})
    with pytest.raises(InvalidSignature):
        verifier.verify(bad)


# ---------------------------------------------------------------------------
# Expiry
# ---------------------------------------------------------------------------


def test_expired_claim_raises_expired_claim():
    """A claim whose ``exp`` is in the past is rejected."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    # Sign with t=0 baseline so exp is also in 1970.
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=60, now=0.0)

    verifier = IdentityVerifier(public_keys={"k1": public})
    with pytest.raises(ExpiredClaim):
        verifier.verify(signed.envelope)


def test_zero_ttl_rejected_at_sign_time():
    """The signer refuses to mint a claim with non-positive ttl."""

    private, _ = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    with pytest.raises(ValueError):
        signer.sign(_make_claim(), _make_abom(), ttl_s=0)


# ---------------------------------------------------------------------------
# Replay protection
# ---------------------------------------------------------------------------


def test_replayed_jti_raises_replayed_jti():
    """The same envelope can be verified once; the second attempt is rejected."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    verifier = IdentityVerifier(public_keys={"k1": public})
    verifier.verify(signed.envelope)
    with pytest.raises(ReplayedJti):
        verifier.verify(signed.envelope)


def test_distinct_jtis_across_many_signings():
    """jti is a uuid4 — 1000 signings yield 1000 unique values (statistical)."""

    private, _ = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    seen: set[str] = set()
    for _ in range(1000):
        signed = signer.sign(_make_claim(), _make_abom(), ttl_s=60)
        seen.add(signed.jti)
    assert len(seen) == 1000


def test_failed_verify_does_not_burn_jti():
    """A claim rejected for being expired must not pollute the replay cache."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=60, now=0.0)
    verifier = IdentityVerifier(public_keys={"k1": public})
    with pytest.raises(ExpiredClaim):
        verifier.verify(signed.envelope)
    # The jti was never marked seen because the claim was rejected on
    # expiry — we can't observe replay-rejection on it.
    assert not verifier.has_seen_jti(signed.jti)


def test_prune_expired_jtis_drops_only_stale_entries():
    """Manual housekeeping removes expired jtis and leaves live ones."""

    private, public = generate_keypair()
    verifier = IdentityVerifier(public_keys={"k1": public})
    verifier.mark_jti_seen("old", expires_at=10)
    verifier.mark_jti_seen("new", expires_at=int(1e12))
    removed = verifier.prune_expired_jtis(now=int(1e6))
    assert removed == 1
    assert not verifier.has_seen_jti("old")
    assert verifier.has_seen_jti("new")


def test_replay_cache_is_bounded():
    """The cache evicts the oldest entry when it exceeds its hard limit."""

    from brain.agent_identity.proof import _REPLAY_CACHE_HARD_LIMIT  # type: ignore[attr-defined]

    _, public = generate_keypair()
    verifier = IdentityVerifier(public_keys={"k1": public})
    for i in range(_REPLAY_CACHE_HARD_LIMIT + 50):
        verifier.mark_jti_seen(f"jti_{i}", expires_at=int(1e12))
    # Cache size is bounded.
    assert len(verifier._seen_jtis) == _REPLAY_CACHE_HARD_LIMIT  # type: ignore[attr-defined]
    # The very first entries were evicted (FIFO/LRU).
    assert not verifier.has_seen_jti("jti_0")
    # The most recent entries are still in.
    assert verifier.has_seen_jti(f"jti_{_REPLAY_CACHE_HARD_LIMIT + 40}")


# ---------------------------------------------------------------------------
# Unknown / empty keyset
# ---------------------------------------------------------------------------


def test_unknown_kid_raises_unknown_kid():
    """An envelope signed with a kid the verifier doesn't know about is rejected."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="signing_kid")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    verifier = IdentityVerifier(public_keys={"other_kid": public})
    with pytest.raises(UnknownKid):
        verifier.verify(signed.envelope)


def test_empty_verifier_keyset_raises():
    """A verifier with no public keys cannot accept any envelope."""

    private, _ = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    verifier = IdentityVerifier(public_keys={})
    with pytest.raises(UnknownKid):
        verifier.verify(signed.envelope)


def test_verifier_rejects_envelope_with_kid_header_mismatch():
    """Tampering with the wrapper envelope's header.kid is caught."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    # Construct a JwtEnvelope whose top-level header.kid disagrees with
    # the encoded JWS header.
    desynced = JwtEnvelope(
        header=JwtHeader(kid="lies"),
        payload=signed.envelope.payload,
        signature=signed.envelope.signature,
        encoded=signed.envelope.encoded,
    )
    verifier = IdentityVerifier(public_keys={"k1": public, "lies": public})
    with pytest.raises(InvalidSignature):
        verifier.verify(desynced)


# ---------------------------------------------------------------------------
# Low-level encode/decode helpers
# ---------------------------------------------------------------------------


def test_encode_decode_jwt_roundtrips_with_real_signer():
    """encode_jwt + decode_jwt roundtrip when fed a real Ed25519 signer."""

    private, public = generate_keypair()
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )

    priv_obj = Ed25519PrivateKey.from_private_bytes(private)
    pub_obj = Ed25519PublicKey.from_public_bytes(public)

    payload = {"hello": "world", "n": 42}
    encoded = encode_jwt(
        JwtHeader(kid="k1"),
        payload,
        lambda data: priv_obj.sign(data),
    )

    def _verify(sig: bytes, msg: bytes, kid: str | None) -> bool:
        from cryptography.exceptions import InvalidSignature as _IS

        try:
            pub_obj.verify(sig, msg)
        except _IS:
            return False
        return True

    header, decoded_payload, _sig = decode_jwt(encoded, _verify, {"k1"})
    assert header.kid == "k1"
    assert decoded_payload == payload


# ---------------------------------------------------------------------------
# Constructor input validation
# ---------------------------------------------------------------------------


def test_signer_rejects_wrong_length_private_key():
    """A 31- or 33-byte input is not a valid Ed25519 private key."""

    with pytest.raises(ValueError):
        IdentitySigner(private_key=b"\x00" * 31, kid="k1")
    with pytest.raises(ValueError):
        IdentitySigner(private_key=b"\x00" * 33, kid="k1")


def test_verifier_rejects_wrong_length_public_key():
    """A 33-byte public key is rejected at verifier construction."""

    with pytest.raises(ValueError):
        IdentityVerifier(public_keys={"k1": b"\x00" * 33})


def test_verifier_rejects_non_positive_replay_window():
    """A non-positive replay window is a misconfiguration."""

    _, public = generate_keypair()
    with pytest.raises(ValueError):
        IdentityVerifier(public_keys={"k1": public}, replay_window_s=0)


# ---------------------------------------------------------------------------
# SignedIdentityClaim shape
# ---------------------------------------------------------------------------


def test_signed_identity_claim_carries_envelope_fields():
    """Top-level fields mirror the envelope payload for cheap inspection."""

    private, _ = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="kxyz")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    # Envelope's payload carries the same iat/exp/jti the top level exposes.
    assert signed.envelope.payload["iat"] == signed.issued_at
    assert signed.envelope.payload["exp"] == signed.expires_at
    assert signed.envelope.payload["jti"] == signed.jti
    # And the encoded JWS reconstructs back to the same values.
    parts = signed.envelope.encoded.split(".")
    assert len(parts) == 3


def test_single_key_verifier_accepts_envelope_without_kid_header():
    """When the verifier holds exactly one key, a kid-less envelope works."""

    private, public = generate_keypair()
    signer = IdentitySigner(private_key=private, kid=None)
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)
    assert signed.kid is None

    verifier = IdentityVerifier(public_keys={"only_key": public})
    out = verifier.verify(signed.envelope)
    assert out.kid is None


# ---------------------------------------------------------------------------
# Multiple keys + jti uniqueness across signers
# ---------------------------------------------------------------------------


def test_verifier_picks_right_key_among_many():
    """With multiple kids the verifier picks the matching public key."""

    priv_a, pub_a = generate_keypair()
    priv_b, pub_b = generate_keypair()
    signer = IdentitySigner(private_key=priv_b, kid="kb")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    verifier = IdentityVerifier(public_keys={"ka": pub_a, "kb": pub_b})
    out = verifier.verify(signed.envelope)
    assert out.kid == "kb"


# ---------------------------------------------------------------------------
# Helpers used above (kept here so the test file is self-contained)
# ---------------------------------------------------------------------------


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    pad = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + pad)


# Sanity: catch a silly mistake where uuid4 isn't actually called.
def test_jti_is_a_uuid_hex():
    private, _ = generate_keypair()
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=60)
    # Parses as a uuid4 hex (32 hex chars, no dashes).
    assert len(signed.jti) == 32
    uuid.UUID(hex=signed.jti)


def test_account_id_plan_type_runtime_id_survive_round_trip():
    """IdentityClaim's tenancy/run-correlation fields (account_id,
    plan_type, agent_runtime_id) must round-trip through the JWS envelope
    verbatim."""

    private, public = generate_keypair()
    now = datetime.now(timezone.utc)
    claim = IdentityClaim(
        issuer="secondbrain.local",
        subject="agent:sb/test@1.0.0",
        run_id="run_x",
        not_before=now.isoformat().replace("+00:00", "Z"),
        expires_at=(now + timedelta(seconds=300)).isoformat().replace("+00:00", "Z"),
        account_id="org_42",
        plan_type="enterprise",
        agent_runtime_id="rt_abc123",
    )
    signer = IdentitySigner(private_key=private, kid="k1")
    signed = signer.sign(claim, _make_abom(), ttl_s=600)
    verifier = IdentityVerifier(public_keys={"k1": public})
    out = verifier.verify(signed.envelope)
    assert out.claim.account_id == "org_42"
    assert out.claim.plan_type == "enterprise"
    assert out.claim.agent_runtime_id == "rt_abc123"


def test_signed_identity_claim_is_module_re_export():
    """The public surface includes the value type so callers don't reach in."""

    # If this import fails, the package __init__ forgot the export.
    assert SignedIdentityClaim is not None


# ---------------------------------------------------------------------------
# keys.py — Ed25519 keypair persistence (Wave 3A helpers)
# ---------------------------------------------------------------------------


def test_write_and_load_keyset_roundtrip(tmp_path):
    """Persist a few keypairs; load_keyset_from_dir returns the public side."""

    from brain.agent_identity import (
        generate_ed25519_keypair,
        load_keyset_from_dir,
        write_keypair,
    )

    pairs = {kid: generate_ed25519_keypair() for kid in ("ka", "kb", "kc")}
    for kid, (priv, pub) in pairs.items():
        write_keypair(tmp_path, kid=kid, private=priv, public=pub)

    loaded = load_keyset_from_dir(tmp_path)
    assert set(loaded) == {"ka", "kb", "kc"}
    for kid, (_priv, pub) in pairs.items():
        assert loaded[kid] == pub


def test_write_keypair_sets_restrictive_private_mode(tmp_path):
    """Private key file is 0o600. Public file is world-readable (0o644)."""

    import stat

    from brain.agent_identity import generate_ed25519_keypair, write_keypair

    priv, pub = generate_ed25519_keypair()
    write_keypair(tmp_path, kid="kp", private=priv, public=pub)

    priv_path = tmp_path / "kp.priv.key"
    pub_path = tmp_path / "kp.pub.key"
    assert stat.S_IMODE(priv_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(pub_path.stat().st_mode) == 0o644


def test_write_keypair_rejects_path_traversal(tmp_path):
    """A kid with '/' or '..' must be rejected (defence against directory escape)."""

    from brain.agent_identity import generate_ed25519_keypair, write_keypair

    priv, pub = generate_ed25519_keypair()
    with pytest.raises(ValueError):
        write_keypair(tmp_path, kid="../escape", private=priv, public=pub)
    with pytest.raises(ValueError):
        write_keypair(tmp_path, kid="nested/path", private=priv, public=pub)
    with pytest.raises(ValueError):
        write_keypair(tmp_path, kid="", private=priv, public=pub)


def test_write_keypair_rejects_wrong_length_keys(tmp_path):
    """A 31-byte input is not a valid Ed25519 raw key."""

    from brain.agent_identity import write_keypair

    with pytest.raises(ValueError):
        write_keypair(tmp_path, kid="k1", private=b"\x00" * 31, public=b"\x00" * 32)
    with pytest.raises(ValueError):
        write_keypair(tmp_path, kid="k1", private=b"\x00" * 32, public=b"\x00" * 33)


def test_load_keyset_from_missing_dir_returns_empty_dict(tmp_path):
    """A nonexistent directory is treated as 'no keys' — not an error."""

    from brain.agent_identity import load_keyset_from_dir

    loaded = load_keyset_from_dir(tmp_path / "does_not_exist")
    assert loaded == {}


def test_load_keyset_skips_malformed_public_key_files(tmp_path):
    """A .pub.key file whose size isn't 32 bytes is silently skipped."""

    from brain.agent_identity import (
        generate_ed25519_keypair,
        load_keyset_from_dir,
        write_keypair,
    )

    priv, pub = generate_ed25519_keypair()
    write_keypair(tmp_path, kid="good", private=priv, public=pub)
    # Plant a malformed file.
    (tmp_path / "bad.pub.key").write_bytes(b"too short")

    loaded = load_keyset_from_dir(tmp_path)
    assert set(loaded) == {"good"}


def test_full_persist_then_verify_roundtrip(tmp_path):
    """End-to-end: write keypair → sign → verify against the loaded keyset."""

    from brain.agent_identity import (
        generate_ed25519_keypair,
        load_keyset_from_dir,
        write_keypair,
    )

    priv, pub = generate_ed25519_keypair()
    write_keypair(tmp_path, kid="prod", private=priv, public=pub)
    signer = IdentitySigner(private_key=priv, kid="prod")
    signed = signer.sign(_make_claim(), _make_abom(), ttl_s=600)

    verifier = IdentityVerifier(public_keys=load_keyset_from_dir(tmp_path))
    out = verifier.verify(signed.envelope)
    assert out.kid == "prod"

"""Ed25519 signed identity claims with replay protection.

This module is the **cryptographic proof** half of the SecondBrain agent
identity story. The :class:`brain.agent_identity.claim.IdentityClaim` answers
*who* (subject, principals, scopes); the
:class:`brain.agent_identity.abom.AgentBillOfMaterials` answers *what build,
where, how invoked*; this module wraps both into a compact JWS (RFC 7515)
that can be detached from the producer, validated by any holder of the
matching public key, and rejected on replay.

Why Ed25519:

* Deterministic (no per-signature nonce → no nonce-reuse footguns).
* 32-byte keys, 64-byte signatures — small, fast.
* `cryptography` ships it in `hazmat.primitives.asymmetric.ed25519`; no
  extra dependency.

Why a compact JWS and not JWE: we're proving authenticity, not protecting
secrets. The claim itself is already audit-safe (no API tokens, no PII
beyond what the principal chain declares).
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature as _CryptoInvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from brain.agent_identity.abom import AgentBillOfMaterials
from brain.agent_identity.claim import IdentityClaim

__all__ = [
    "ExpiredClaim",
    "IdentitySigner",
    "IdentityVerifier",
    "InvalidSignature",
    "JwtEnvelope",
    "JwtHeader",
    "ReplayedJti",
    "SignedIdentityClaim",
    "UnknownKid",
    "decode_jwt",
    "encode_jwt",
    "generate_keypair",
]


# ---------------------------------------------------------------------------
# Errors — distinct types so callers can react precisely. All inherit
# from ValueError for the "bad input" feel; verify() raises one of these.
# ---------------------------------------------------------------------------


class InvalidSignature(ValueError):
    """Signature did not verify against the named public key."""


class ExpiredClaim(ValueError):
    """Claim's ``expires_at`` is in the past (or before ``issued_at``)."""


class ReplayedJti(ValueError):
    """A claim with this ``jti`` was already accepted inside the replay window."""


class UnknownKid(ValueError):
    """Envelope's ``kid`` is not present in the verifier's keyset."""


# ---------------------------------------------------------------------------
# JWS envelope value types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class JwtHeader:
    """JWS header. Only EdDSA / JWT is supported here — anything else is a bug."""

    alg: Literal["EdDSA"] = "EdDSA"
    typ: Literal["JWT"] = "JWT"
    kid: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"alg": self.alg, "typ": self.typ}
        if self.kid is not None:
            data["kid"] = self.kid
        return data


@dataclass(frozen=True)
class JwtEnvelope:
    """Compact JWS: ``<b64url(header)>.<b64url(payload)>.<b64url(sig)>``.

    ``encoded`` is the canonical wire format. Cached on the instance so
    repeated network sends don't re-serialise. ``signature`` is the raw
    64-byte Ed25519 signature (not base64); the encoded form holds the
    base64url version.
    """

    header: JwtHeader
    payload: dict[str, Any]
    signature: bytes
    encoded: str


@dataclass(frozen=True)
class SignedIdentityClaim:
    """A :class:`IdentityClaim` + :class:`AgentBillOfMaterials` + JWS envelope.

    Replay-protection metadata (``issued_at``, ``expires_at``, ``jti``) is
    surfaced at the top level so a verifier can decide acceptance without
    re-parsing the payload. ``kid`` identifies which public key signed it.
    """

    claim: IdentityClaim
    abom: AgentBillOfMaterials
    issued_at: int  # unix seconds
    expires_at: int  # unix seconds
    jti: str  # uuid4 — replay-protection key
    kid: str | None
    envelope: JwtEnvelope

    def to_dict(self) -> dict[str, Any]:
        """Wire-safe dict form.

        The envelope's ``encoded`` string is the load-bearing field: it is
        all a verifier needs to re-derive every other field plus the
        cryptographic signature. The other top-level fields are surfaced
        for cheap inspection (e.g. a SQLite WHERE clause on ``jti``)
        without re-parsing the JWS.
        """

        return {
            "encoded": self.envelope.encoded,
            "kid": self.kid,
            "iat": self.issued_at,
            "exp": self.expires_at,
            "jti": self.jti,
            "claim": self.claim.model_dump(mode="json", by_alias=True),
            "abom": self.abom.to_dict(),
        }


# ---------------------------------------------------------------------------
# base64url helpers (RFC 7515 §2 — no padding)
# ---------------------------------------------------------------------------


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    pad = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + pad)


def _canonical_json(payload: Mapping[str, Any]) -> bytes:
    """Deterministic JSON for signing — sort keys, no whitespace."""

    return json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


# ---------------------------------------------------------------------------
# Key material — raw 32-byte Ed25519 private + public keys.
# ---------------------------------------------------------------------------


def generate_keypair() -> tuple[bytes, bytes]:
    """Return ``(private_raw, public_raw)`` — both 32 bytes.

    Raw bytes (not PEM) keep callers free to pick their own storage
    encoding. See :func:`brain.agent_identity.keys.write_keypair` for the
    canonical on-disk shape.
    """

    private = Ed25519PrivateKey.generate()
    private_raw = private.private_bytes(
        encoding=Encoding.Raw,
        format=PrivateFormat.Raw,
        encryption_algorithm=NoEncryption(),
    )
    public_raw = private.public_key().public_bytes(
        encoding=Encoding.Raw,
        format=PublicFormat.Raw,
    )
    return private_raw, public_raw


def _load_private(private_raw: bytes) -> Ed25519PrivateKey:
    if len(private_raw) != 32:
        raise ValueError(f"Ed25519 private key must be 32 raw bytes, got {len(private_raw)}.")
    return Ed25519PrivateKey.from_private_bytes(private_raw)


def _load_public(public_raw: bytes) -> Ed25519PublicKey:
    if len(public_raw) != 32:
        raise ValueError(f"Ed25519 public key must be 32 raw bytes, got {len(public_raw)}.")
    return Ed25519PublicKey.from_public_bytes(public_raw)


# ---------------------------------------------------------------------------
# Low-level encode/decode helpers — kept public for callers that want to
# build/inspect envelopes without the full Signer/Verifier flow (tests,
# debug tooling, third-party verifiers).
# ---------------------------------------------------------------------------


def encode_jwt(
    header: JwtHeader,
    payload: Mapping[str, Any],
    signer_fn: Callable[[bytes], bytes],
) -> str:
    """Compose a compact JWS. ``signer_fn`` returns the raw signature."""

    header_b64 = _b64url_encode(_canonical_json(header.to_dict()))
    payload_b64 = _b64url_encode(_canonical_json(payload))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    signature = signer_fn(signing_input)
    sig_b64 = _b64url_encode(signature)
    return f"{header_b64}.{payload_b64}.{sig_b64}"


def decode_jwt(
    encoded: str,
    verifier_fn: Callable[[bytes, bytes, str | None], bool],
    known_kids: set[str],
) -> tuple[JwtHeader, dict[str, Any], bytes]:
    """Parse a compact JWS, verify the signature, return its parts.

    ``verifier_fn(signature, signing_input, kid)`` returns True if the
    signature is valid. The caller supplies ``known_kids`` so an
    unknown-kid envelope can be rejected before any crypto is touched
    (cheap path) and after parsing succeeds (defence in depth).
    """

    parts = encoded.split(".")
    if len(parts) != 3:
        raise InvalidSignature("Malformed JWS — expected 3 segments.")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header_dict = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        signature = _b64url_decode(sig_b64)
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvalidSignature(f"Malformed JWS — base64/JSON decode failed: {exc}") from exc
    if header_dict.get("alg") != "EdDSA" or header_dict.get("typ") != "JWT":
        raise InvalidSignature("Unsupported header — only EdDSA/JWT accepted.")
    kid = header_dict.get("kid")
    if kid is not None and kid not in known_kids:
        raise UnknownKid(f"Unknown kid: {kid!r}")
    header = JwtHeader(alg="EdDSA", typ="JWT", kid=kid)
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    if not verifier_fn(signature, signing_input, kid):
        raise InvalidSignature("Signature did not verify.")
    return header, payload, signature


# ---------------------------------------------------------------------------
# Signer / Verifier — the everyday APIs callers should reach for.
# ---------------------------------------------------------------------------


class IdentitySigner:
    """Sign :class:`IdentityClaim` + :class:`AgentBillOfMaterials` with Ed25519.

    One signer wraps one private key. ``kid`` (key id) is embedded in
    the JWS header so verifiers with multiple trusted keys can pick the
    right one. Pass ``kid=None`` only for single-key deployments.
    """

    def __init__(self, *, private_key: bytes, kid: str | None = None) -> None:
        self._private = _load_private(private_key)
        self.kid = kid

    def sign(
        self,
        claim: IdentityClaim,
        abom: AgentBillOfMaterials,
        *,
        ttl_s: int = 3600,
        now: float | None = None,
    ) -> SignedIdentityClaim:
        """Produce a signed claim with ``ttl_s`` seconds of validity."""

        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive.")
        issued_at = int(now if now is not None else time.time())
        expires_at = issued_at + int(ttl_s)
        jti = uuid.uuid4().hex

        payload: dict[str, Any] = {
            "claim": claim.model_dump(mode="json", by_alias=True),
            "abom": abom.to_dict(),
            "iat": issued_at,
            "exp": expires_at,
            "jti": jti,
        }
        header = JwtHeader(alg="EdDSA", typ="JWT", kid=self.kid)
        encoded = encode_jwt(header, payload, self._sign_bytes)
        signature = _b64url_decode(encoded.split(".")[2])
        envelope = JwtEnvelope(
            header=header,
            payload=payload,
            signature=signature,
            encoded=encoded,
        )
        return SignedIdentityClaim(
            claim=claim,
            abom=abom,
            issued_at=issued_at,
            expires_at=expires_at,
            jti=jti,
            kid=self.kid,
            envelope=envelope,
        )

    def _sign_bytes(self, data: bytes) -> bytes:
        return self._private.sign(data)


@dataclass
class _JtiRecord:
    """One row in the replay cache. ``expires_at`` is the claim's exp."""

    expires_at: int


# Bound the replay cache so a long-running verifier doesn't grow without
# limit even if pruning never gets a chance to fire on its own cadence.
_REPLAY_CACHE_HARD_LIMIT = 10_000


class IdentityVerifier:
    """Verify :class:`SignedIdentityClaim` envelopes against known public keys.

    Holds a small LRU-style cache of recently-seen ``jti`` values so
    replays inside ``replay_window_s`` are rejected. The cache is
    bounded at :data:`_REPLAY_CACHE_HARD_LIMIT`; on overflow the oldest
    entry is evicted (an attacker with a fresh ``jti`` per try can't
    push old entries out faster than they expire on their own).
    """

    def __init__(
        self,
        *,
        public_keys: dict[str, bytes],
        replay_window_s: int = 600,
    ) -> None:
        if replay_window_s <= 0:
            raise ValueError("replay_window_s must be positive.")
        # Validate now so a malformed key blows up at construction, not
        # the first verify call (defensive).
        self._keys: dict[str, Ed25519PublicKey] = {
            kid: _load_public(raw) for kid, raw in public_keys.items()
        }
        self._replay_window_s = replay_window_s
        self._seen_jtis: OrderedDict[str, _JtiRecord] = OrderedDict()

    # ----- replay-cache surface ---------------------------------------

    def has_seen_jti(self, jti: str) -> bool:
        return jti in self._seen_jtis

    def mark_jti_seen(self, jti: str, *, expires_at: int) -> None:
        # Move-to-end keeps LRU order even on overwrite.
        self._seen_jtis[jti] = _JtiRecord(expires_at=expires_at)
        self._seen_jtis.move_to_end(jti)
        if len(self._seen_jtis) > _REPLAY_CACHE_HARD_LIMIT:
            self._seen_jtis.popitem(last=False)

    def prune_expired_jtis(self, *, now: float | None = None) -> int:
        """Drop entries whose ``expires_at`` has passed. Returns count removed."""

        cutoff = int(now if now is not None else time.time())
        stale = [jti for jti, rec in self._seen_jtis.items() if rec.expires_at <= cutoff]
        for jti in stale:
            self._seen_jtis.pop(jti, None)
        return len(stale)

    # ----- main verify path -------------------------------------------

    def verify(
        self,
        envelope: JwtEnvelope,
        *,
        now: float | None = None,
    ) -> SignedIdentityClaim:
        """Verify ``envelope`` and return the rehydrated signed claim.

        Raises:
            UnknownKid: envelope's ``kid`` not in this verifier's keyset
                (also raised when the verifier has no keys at all).
            InvalidSignature: signature did not verify, or the envelope
                is structurally malformed.
            ExpiredClaim: ``expires_at`` has passed.
            ReplayedJti: ``jti`` already accepted inside the replay window.
        """

        if not self._keys:
            raise UnknownKid("Verifier has no public keys configured.")

        # decode_jwt handles structural validation + signature check.
        # We feed it _verify_bytes which looks up the right key by kid.
        known_kids = set(self._keys.keys())
        try:
            header, payload, _signature = decode_jwt(
                envelope.encoded,
                self._verify_bytes,
                known_kids,
            )
        except UnknownKid:
            raise
        except InvalidSignature:
            raise

        # Cross-check decoded header against the envelope the caller
        # claimed. Mismatch indicates a tampered/desynced envelope and
        # is treated as InvalidSignature for the caller (they don't
        # need to differentiate).
        if header.kid != envelope.header.kid:
            raise InvalidSignature("Envelope header kid disagrees with encoded header.")

        try:
            claim = IdentityClaim.model_validate(payload["claim"])
            abom = AgentBillOfMaterials.from_dict(payload["abom"])
            issued_at = int(payload["iat"])
            expires_at = int(payload["exp"])
            jti = str(payload["jti"])
        except (KeyError, ValueError, TypeError) as exc:
            raise InvalidSignature(f"Payload missing/invalid field: {exc}") from exc

        observed_now = int(now if now is not None else time.time())
        if expires_at <= issued_at:
            raise ExpiredClaim("Claim expires_at is at or before issued_at.")
        if observed_now >= expires_at:
            raise ExpiredClaim(f"Claim expired at {expires_at}, now {observed_now}.")

        # Replay protection: a jti seen inside the window is rejected.
        # We prune as we go so the cache stays small even when nobody
        # calls prune_expired_jtis explicitly.
        self.prune_expired_jtis(now=observed_now)
        if self.has_seen_jti(jti):
            raise ReplayedJti(f"jti {jti!r} already accepted within replay window.")
        # Mark seen *after* all other checks succeed — a rejected claim
        # shouldn't burn a jti slot.
        self.mark_jti_seen(jti, expires_at=expires_at)

        return SignedIdentityClaim(
            claim=claim,
            abom=abom,
            issued_at=issued_at,
            expires_at=expires_at,
            jti=jti,
            kid=header.kid,
            envelope=envelope,
        )

    def _verify_bytes(
        self,
        signature: bytes,
        signing_input: bytes,
        kid: str | None,
    ) -> bool:
        # When kid is None the verifier must hold exactly one key
        # (single-key deployment). Multiple keys + no kid is ambiguous.
        if kid is None:
            if len(self._keys) != 1:
                return False
            public = next(iter(self._keys.values()))
        else:
            public = self._keys.get(kid)
            if public is None:
                return False
        try:
            public.verify(signature, signing_input)
        except _CryptoInvalidSignature:
            return False
        return True

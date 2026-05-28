"""Signed, short-lived identity claims for SecondBrain agent runs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from brain.agent_identity.principal import (
    Principal,
    agent_principal,
    extend_principal_chain,
    principal_chain_from_dicts,
    principal_from,
)
from brain.agent_identity.scopes import Scope, narrow_scopes, normalize_scopes
from brain.agent_identity.urn import AgentURN, parse_agent_urn

CLAIM_VERSION = "sbid/1"
DEFAULT_AUDIENCE = "secondbrain.local"
DEFAULT_CLAIM_TTL_S = 300
SIGNATURE_ALGORITHM = "hmac-sha256"


class ClaimVerificationResult(BaseModel):
    """Structured claim verification outcome."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    error: str = ""
    claim_hash: str = ""
    expired: bool = False
    not_yet_valid: bool = False


class IdentityClaim(BaseModel):
    """Verifiable identity statement for a single agent run."""

    model_config = ConfigDict(
        frozen=True,
        populate_by_name=True,
        str_strip_whitespace=True,
        use_enum_values=True,
    )

    version: Literal["sbid/1"] = Field(default=CLAIM_VERSION, alias="ver")
    issuer: str = Field(alias="iss")
    subject: str = Field(alias="sub")
    audience: str = Field(default=DEFAULT_AUDIENCE, alias="aud")
    run_id: str
    session_id: str = ""
    principal_chain: tuple[Principal, ...] = Field(default_factory=tuple)
    scopes: tuple[str, ...] = Field(default_factory=tuple)
    not_before: str = Field(alias="nbf")
    expires_at: str = Field(alias="exp")
    provider: str = ""
    model: str = ""
    permission_mode: str = ""
    approval_mode: str = ""
    policy_profile: str = ""
    delegation_depth: int = Field(default=0, ge=0)
    parent_claim_hash: str = ""
    key_id: str = Field(default="", alias="kid")
    # Tenancy + run-correlation fields. All default to None so legacy
    # callers (HMAC issuer, older vault entries) keep working.
    account_id: str | None = Field(default=None)
    plan_type: str | None = Field(default=None)
    agent_runtime_id: str | None = Field(default=None)
    claim_hash: str = ""
    signature: str = Field(default="", alias="sig")

    @field_validator("issuer", "subject", "audience", "run_id", "not_before", "expires_at")
    @classmethod
    def _require_nonempty(cls, value: str) -> str:
        if not value:
            raise ValueError("Identity claim field cannot be empty.")
        return value

    @field_validator("subject")
    @classmethod
    def _validate_subject_urn(cls, value: str) -> str:
        return str(parse_agent_urn(value))

    @field_validator("principal_chain", mode="before")
    @classmethod
    def _normalize_principal_chain(cls, value: Any) -> tuple[Principal, ...]:
        if value is None:
            return ()
        return principal_chain_from_dicts(value)

    @field_validator("scopes", mode="before")
    @classmethod
    def _normalize_scope_values(cls, value: Any) -> tuple[str, ...]:
        return normalize_scopes(value)

    @model_validator(mode="after")
    def _validate_time_window(self) -> "IdentityClaim":
        if self.expires_at_datetime() <= self.not_before_datetime():
            raise ValueError("Identity claim expiry must be after not-before time.")
        return self

    def not_before_datetime(self) -> datetime:
        return _datetime_from_iso(self.not_before)

    def expires_at_datetime(self) -> datetime:
        return _datetime_from_iso(self.expires_at)

    def unsigned_payload(self, *, include_claim_hash: bool = False) -> dict[str, Any]:
        """Return canonical JSON-ready payload excluding the signature."""

        payload = self.model_dump(mode="json", by_alias=True)
        payload.pop("sig", None)
        if not include_claim_hash:
            payload.pop("claim_hash", None)
        return payload

    def canonical_bytes(self, *, include_claim_hash: bool = False) -> bytes:
        """Return deterministic bytes for hashing or signing."""

        return _canonical_json(self.unsigned_payload(include_claim_hash=include_claim_hash))

    def recompute_hash(self) -> str:
        """Compute the claim hash over the unsigned payload without claim_hash."""

        digest = hashlib.sha256(self.canonical_bytes(include_claim_hash=False)).hexdigest()
        return f"sha256:{digest}"

    def signature_for(self, secret: str | bytes) -> str:
        """Return the HMAC signature for this claim's signing payload."""

        return _sign(secret, self.canonical_bytes(include_claim_hash=True))

    def with_integrity(self, *, key_id: str, secret: str | bytes) -> "IdentityClaim":
        """Return a copy with key id, claim hash, and signature populated."""

        if not key_id.strip():
            raise ValueError("key_id is required.")
        prepared = self.model_copy(
            update={"key_id": key_id.strip(), "claim_hash": "", "signature": ""}
        )
        claim_hash = prepared.recompute_hash()
        hashed = prepared.model_copy(update={"claim_hash": claim_hash})
        return hashed.model_copy(update={"signature": hashed.signature_for(secret)})

    def verify(
        self,
        secret: str | bytes,
        *,
        now: datetime | None = None,
        leeway_s: int = 0,
    ) -> ClaimVerificationResult:
        """Verify claim hash, signature, and validity window."""

        if not self.key_id:
            return ClaimVerificationResult(ok=False, error="missing key id")
        if not self.claim_hash:
            return ClaimVerificationResult(ok=False, error="missing claim hash")
        if not self.signature:
            return ClaimVerificationResult(ok=False, error="missing signature")

        expected_hash = self.recompute_hash()
        if not hmac.compare_digest(expected_hash, self.claim_hash):
            return ClaimVerificationResult(
                ok=False,
                error="claim hash mismatch",
                claim_hash=expected_hash,
            )

        expected_signature = self.signature_for(secret)
        if not hmac.compare_digest(expected_signature, self.signature):
            return ClaimVerificationResult(
                ok=False,
                error="signature mismatch",
                claim_hash=expected_hash,
            )

        observed_now = _coerce_datetime(now or datetime.now(timezone.utc))
        leeway = timedelta(seconds=max(0, leeway_s))
        if observed_now + leeway < self.not_before_datetime():
            return ClaimVerificationResult(
                ok=False,
                error="claim is not yet valid",
                claim_hash=expected_hash,
                not_yet_valid=True,
            )
        if observed_now - leeway >= self.expires_at_datetime():
            return ClaimVerificationResult(
                ok=False,
                error="claim is expired",
                claim_hash=expected_hash,
                expired=True,
            )
        return ClaimVerificationResult(ok=True, claim_hash=expected_hash)


class LocalIdentityIssuer:
    """Minimal local HMAC issuer for offline SecondBrain agent claims."""

    def __init__(
        self,
        *,
        issuer: str,
        key_id: str,
        secret: str | bytes,
        trusted_secrets: Mapping[str, str | bytes] | None = None,
    ) -> None:
        if not issuer.strip():
            raise ValueError("issuer is required.")
        if not key_id.strip():
            raise ValueError("key_id is required.")
        if not _secret_bytes(secret):
            raise ValueError("secret is required.")
        self.issuer = issuer.strip()
        self.key_id = key_id.strip()
        self._secret = secret
        self._trusted_secrets = {
            str(trusted_key_id).strip(): trusted_secret
            for trusted_key_id, trusted_secret in (trusted_secrets or {}).items()
            if str(trusted_key_id).strip() and _secret_bytes(trusted_secret)
        }

    @classmethod
    def from_secret(
        cls,
        secret: str | bytes,
        *,
        issuer: str = "secondbrain.local",
        key_id: str = "local",
    ) -> "LocalIdentityIssuer":
        return cls(issuer=issuer, key_id=key_id, secret=secret)

    def mint(
        self,
        *,
        subject: str | AgentURN,
        run_id: str,
        principal_chain: Iterable[Principal | Mapping[str, Any]] = (),
        scopes: Iterable[Scope | str] = (),
        session_id: str = "",
        audience: str = DEFAULT_AUDIENCE,
        ttl_s: int = DEFAULT_CLAIM_TTL_S,
        now: datetime | None = None,
        expires_at: datetime | None = None,
        provider: str = "",
        model: str = "",
        permission_mode: str = "",
        approval_mode: str = "",
        policy_profile: str = "",
        delegation_depth: int = 0,
        parent_claim_hash: str = "",
    ) -> IdentityClaim:
        """Mint a signed claim for one run."""

        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive.")
        observed_now = _coerce_datetime(now or datetime.now(timezone.utc))
        expiry = (
            _coerce_datetime(expires_at) if expires_at else observed_now + timedelta(seconds=ttl_s)
        )
        claim = IdentityClaim(
            issuer=self.issuer,
            subject=str(parse_agent_urn(subject)),
            audience=audience,
            run_id=run_id,
            session_id=session_id,
            principal_chain=principal_chain,
            scopes=scopes,
            not_before=_datetime_to_iso(observed_now),
            expires_at=_datetime_to_iso(expiry),
            provider=provider,
            model=model,
            permission_mode=permission_mode,
            approval_mode=approval_mode,
            policy_profile=policy_profile,
            delegation_depth=delegation_depth,
            parent_claim_hash=parent_claim_hash,
        )
        return claim.with_integrity(key_id=self.key_id, secret=self._secret)

    def mint_child(
        self,
        parent_claim: IdentityClaim,
        *,
        subject: str | AgentURN,
        run_id: str,
        requested_scopes: Iterable[Scope | str],
        ceiling_scopes: Iterable[Scope | str] | None = None,
        principal: Principal | Mapping[str, Any] | None = None,
        session_id: str = "",
        audience: str = "",
        ttl_s: int = DEFAULT_CLAIM_TTL_S,
        now: datetime | None = None,
        max_chain_depth: int = 8,
        provider: str = "",
        model: str = "",
        permission_mode: str = "",
        approval_mode: str = "",
        policy_profile: str = "",
    ) -> IdentityClaim:
        """Mint a delegated child claim that cannot exceed its parent."""

        parent_check = self.verify(parent_claim, now=now)
        if not parent_check.ok:
            raise ValueError(f"Cannot mint child claim from invalid parent: {parent_check.error}")

        observed_now = _coerce_datetime(now or datetime.now(timezone.utc))
        parent_expiry = parent_claim.expires_at_datetime()
        child_expiry = min(observed_now + timedelta(seconds=ttl_s), parent_expiry)
        if child_expiry <= observed_now:
            raise ValueError("Parent claim has no remaining validity window.")

        parent_principal = (
            principal_from(principal) if principal else agent_principal(parent_claim.subject)
        )
        chain = extend_principal_chain(
            parent_claim.principal_chain,
            parent_principal,
            max_depth=max_chain_depth,
        )
        scopes = narrow_scopes(parent_claim.scopes, requested_scopes, ceiling_scopes)
        return self.mint(
            subject=subject,
            run_id=run_id,
            principal_chain=chain,
            scopes=scopes,
            session_id=session_id or parent_claim.session_id,
            audience=audience or parent_claim.audience,
            now=observed_now,
            expires_at=child_expiry,
            provider=provider or parent_claim.provider,
            model=model,
            permission_mode=permission_mode or parent_claim.permission_mode,
            approval_mode=approval_mode or parent_claim.approval_mode,
            policy_profile=policy_profile or parent_claim.policy_profile,
            delegation_depth=parent_claim.delegation_depth + 1,
            parent_claim_hash=parent_claim.claim_hash,
        )

    def verify(
        self,
        claim: IdentityClaim,
        *,
        now: datetime | None = None,
        leeway_s: int = 0,
    ) -> ClaimVerificationResult:
        """Verify a claim minted with this issuer's current local key."""

        if claim.issuer != self.issuer:
            return ClaimVerificationResult(ok=False, error="issuer mismatch")
        if claim.key_id == self.key_id:
            secret = self._secret
        else:
            secret = self._trusted_secrets.get(claim.key_id)
        if secret is None:
            return ClaimVerificationResult(ok=False, error="key id mismatch")
        return claim.verify(secret, now=now, leeway_s=leeway_s)


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _sign(secret: str | bytes, payload: bytes) -> str:
    digest = hmac.new(_secret_bytes(secret), payload, hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"{SIGNATURE_ALGORITHM}:{encoded}"


def _secret_bytes(secret: str | bytes) -> bytes:
    if isinstance(secret, bytes):
        return secret
    return secret.encode("utf-8")


def _datetime_to_iso(value: datetime) -> str:
    return _coerce_datetime(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def _datetime_from_iso(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    return _coerce_datetime(datetime.fromisoformat(text))


def _coerce_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)

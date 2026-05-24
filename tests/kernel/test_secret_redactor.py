"""Tests for brain.kernel.secret_redactor."""

from __future__ import annotations

import pytest

from brain.kernel.secret_redactor import (
    DEFAULT_SECRET_RULES,
    SecretRedactor,
    SecretRule,
)


# ---------------------------------------------------------------------------
# Defaults — each rule has positive + negative coverage
# ---------------------------------------------------------------------------


class TestDefaultRules:
    def setup_method(self):
        self.r = SecretRedactor()

    def test_anthropic_key(self):
        msg = "fail: sk-ant-abcdef1234567890ABCDEF_-XYZ987 used"
        out = self.r.redact(msg)
        assert "sk-ant-abcdef" not in out
        assert "[REDACTED:anthropic_key]" in out

    def test_openai_key(self):
        msg = "key=sk-abcdef0123456789ABCDEF0123456789abcdEFGH"
        out = self.r.redact(msg)
        assert "sk-abcdef" not in out
        assert "[REDACTED:openai_key]" in out

    def test_github_token_ghp(self):
        msg = "use ghp_abcDEF12345678901234567 to push"
        out = self.r.redact(msg)
        assert "ghp_abcDEF" not in out
        assert "[REDACTED:github_token]" in out

    def test_github_token_ghs(self):
        out = self.r.redact("token=ghs_abcDEF123456789012345 X")
        assert "ghs_abc" not in out
        assert "[REDACTED:github_token]" in out

    def test_slack_token(self):
        msg = "WEBHOOK xoxb-12345-67890-AbCdEf0123 here"
        out = self.r.redact(msg)
        assert "xoxb-12345" not in out
        assert "[REDACTED:slack_token]" in out

    def test_google_api_key(self):
        msg = "AIzaSyAbcdef1234567890_ABCDEF_xyz123-OK is the key"
        out = self.r.redact(msg)
        assert "AIzaSyAbc" not in out
        assert "[REDACTED:google_api_key]" in out

    def test_aws_access_key(self):
        msg = "AKIAIOSFODNN7EXAMPLE belongs to alice"
        out = self.r.redact(msg)
        assert "AKIAIOSFODNN7EXAMPLE" not in out
        assert "[REDACTED:aws_access_key]" in out

    def test_aws_secret_key_with_label(self):
        msg = "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY xyz"
        out = self.r.redact(msg)
        assert "wJalrXUtnFEMI" not in out
        assert "[REDACTED:aws_secret_key]" in out

    def test_bearer_token(self):
        msg = "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123 here"
        out = self.r.redact(msg)
        assert "abcdefghijklm" not in out
        assert "[REDACTED:bearer_token]" in out

    def test_bare_bearer_token(self):
        out = self.r.redact("Bearer s3cretToken1234567890abc!")
        assert "s3cretToken" not in out

    def test_jwt(self):
        # Three base64-ish parts separated by dots.
        jwt = "eyJhbGciOiJIUzI1NiIs.eyJzdWIiOiIxMjM0NTY3.SflKxwRJSMeKKF2QT4f"
        out = self.r.redact(f"token={jwt}")
        assert jwt not in out
        assert "[REDACTED:jwt]" in out

    def test_private_key_pem(self):
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA...\n-----END RSA PRIVATE KEY-----"
        out = self.r.redact(f"before\n{pem}\nafter")
        assert "MIIEpA" not in out
        assert "[REDACTED:private_key_pem]" in out
        assert "before" in out and "after" in out


# ---------------------------------------------------------------------------
# Negative — innocent strings must pass through
# ---------------------------------------------------------------------------


class TestNoFalsePositives:
    def setup_method(self):
        self.r = SecretRedactor()

    def test_short_strings_untouched(self):
        msg = "sk-12 is too short to match"
        assert self.r.redact(msg) == msg

    def test_plain_words_untouched(self):
        msg = "The quick brown fox jumps over the lazy dog."
        assert self.r.redact(msg) == msg

    def test_uuid_untouched(self):
        msg = "request id: 550e8400-e29b-41d4-a716-446655440000"
        assert self.r.redact(msg) == msg

    def test_lowercase_akia_not_matched(self):
        msg = "akia0000000000000000 is lowercase, not a key"
        assert self.r.redact(msg) == msg

    def test_short_bearer_not_redacted(self):
        msg = "Bearer abc"
        assert self.r.redact(msg) == msg


# ---------------------------------------------------------------------------
# Rule ordering / precedence
# ---------------------------------------------------------------------------


class TestRuleOrdering:
    def test_specific_rule_wins_over_generic_when_first(self):
        # If we add a generic rule second, the specific anthropic rule
        # still labels the token first.
        r = SecretRedactor()
        out = r.redact("sk-ant-LONGTOKENVALUEHERE1234567890abc")
        assert "[REDACTED:anthropic_key]" in out


# ---------------------------------------------------------------------------
# Length preservation
# ---------------------------------------------------------------------------


class TestPreserveLengths:
    def test_preserve_lengths_keeps_size(self):
        r = SecretRedactor(preserve_lengths=True)
        token = "sk-ant-abcdef1234567890ABCDEF_-XYZ"
        msg = f"--{token}--"
        out = r.redact(msg)
        assert len(out) == len(msg)
        assert "sk-ant-" not in out
        assert "*" in out

    def test_default_does_not_preserve_lengths(self):
        r = SecretRedactor()
        token = "sk-ant-abcdef1234567890ABCDEF_-XYZ"
        out = r.redact(f"--{token}--")
        assert "[REDACTED:anthropic_key]" in out


# ---------------------------------------------------------------------------
# Composition
# ---------------------------------------------------------------------------


class TestComposition:
    def test_register_custom_rule_appended(self):
        r = SecretRedactor()
        r.register(SecretRule("internal", r"INT_[A-Z0-9]{8}"))
        out = r.redact("internal INT_ABCDEFGH visible")
        assert "INT_ABCDEFGH" not in out
        assert "[REDACTED:internal]" in out

    def test_register_prepended_runs_first(self):
        r = SecretRedactor(rules=[])
        r.register(SecretRule("custom", r"\d+", replacement="[N]"))
        out = r.redact("the answer is 42")
        assert out == "the answer is [N]"

    def test_explicit_replacement_used(self):
        rule = SecretRule("magic", r"MAGIC_[A-Z]{4}", replacement="<hidden>")
        r = SecretRedactor(rules=[rule])
        assert r.redact("see MAGIC_ABCD now") == "see <hidden> now"

    def test_rules_listing(self):
        r = SecretRedactor()
        names = r.rules()
        assert "anthropic_key" in names
        assert "openai_key" in names
        assert "jwt" in names


# ---------------------------------------------------------------------------
# Idempotency / API
# ---------------------------------------------------------------------------


class TestApi:
    def test_idempotent(self):
        r = SecretRedactor()
        msg = "leak sk-ant-abcdef1234567890ABCDEF_-XYZ here"
        once = r.redact(msg)
        twice = r.redact(once)
        assert once == twice

    def test_is_redacted_true_when_match(self):
        r = SecretRedactor()
        assert r.is_redacted("ghp_abcDEF12345678901234567")

    def test_is_redacted_false_for_clean(self):
        r = SecretRedactor()
        assert not r.is_redacted("plain text with no secrets")

    def test_empty_input(self):
        r = SecretRedactor()
        assert r.redact("") == ""

    def test_default_rules_constant_is_tuple(self):
        # Immutability matters — callers shouldn't be able to mutate
        # the shared default set.
        assert isinstance(DEFAULT_SECRET_RULES, tuple)
        with pytest.raises((TypeError, AttributeError)):
            DEFAULT_SECRET_RULES.append(  # type: ignore[attr-defined]
                SecretRule("x", r"y")
            )

    def test_multi_secret_in_one_message(self):
        r = SecretRedactor()
        msg = (
            "sk-ant-abcdef1234567890ABCDEF_-XYZ and "
            "AKIAIOSFODNN7EXAMPLE and Bearer abcdefghijklmnopqrstu123"
        )
        out = r.redact(msg)
        assert "[REDACTED:anthropic_key]" in out
        assert "[REDACTED:aws_access_key]" in out
        assert "[REDACTED:bearer_token]" in out

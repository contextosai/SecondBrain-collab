"""Tests for document-level data classification (audit #13)."""

from __future__ import annotations

from brain.kernel.context_sources import Sensitivity
from brain.kernel.data_classification import classify_text


def test_plain_text_defaults_internal():
    label = classify_text("the quarterly roadmap is on track")
    assert label.sensitivity is Sensitivity.INTERNAL
    assert "no_sensitive_markers" in label.reasons


def test_email_and_phone_are_pii():
    assert classify_text("reach me at a@b.com").sensitivity is Sensitivity.PII
    assert classify_text("call 415-555-1212").sensitivity is Sensitivity.PII


def test_payment_card_is_payment():
    assert classify_text("card 4111 1111 1111 1111").sensitivity is Sensitivity.PAYMENT


def test_ssn_is_regulatory():
    assert classify_text("ssn 123-45-6789").sensitivity is Sensitivity.REGULATORY


def test_highest_sensitivity_wins():
    # contains both an email (PII) and an SSN (REGULATORY) -> REGULATORY
    label = classify_text("a@b.com and 123-45-6789")
    assert label.sensitivity is Sensitivity.REGULATORY
    assert "email" in label.reasons and "ssn" in label.reasons


def test_confidential_marker():
    assert classify_text("CONFIDENTIAL — internal use only").sensitivity is Sensitivity.CONFIDENTIAL


def test_redaction_spans_recorded():
    label = classify_text("email a@b.com here")
    assert label.redaction_spans  # at least one span
    s, e = label.redaction_spans[0]
    assert "a@b.com" in "email a@b.com here"[s:e]


def test_default_override():
    assert classify_text("nothing", default=Sensitivity.PUBLIC).sensitivity is Sensitivity.PUBLIC

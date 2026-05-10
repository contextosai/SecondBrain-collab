"""Intent/risk classifier unit tests."""

from __future__ import annotations

from brain.tasks import IntentRiskClassifier


def test_intent_risk_classifier_detects_high_risk_signals() -> None:
    classifier = IntentRiskClassifier()
    assessment = classifier.classify("Send refund approval notice to customer")

    assert assessment.risk_level == "high"
    assert "send" in assessment.signals
    assert "refund" in assessment.signals
    assert assessment.intent == "decision_review"


def test_intent_risk_classifier_detects_low_risk_summarization() -> None:
    classifier = IntentRiskClassifier()
    assessment = classifier.classify("Summarize sprint notes into a weekly digest")

    assert assessment.risk_level == "low"
    assert assessment.intent == "summarization"
    assert assessment.template_id == "tpl_summary_local"
    assert assessment.confidence >= 0.6


def test_intent_risk_classifier_detects_code_feature_template() -> None:
    classifier = IntentRiskClassifier()
    assessment = classifier.classify("Implement feature support for background agent review")

    assert assessment.intent == "code_feature"
    assert assessment.template_id == "tpl_code_feature"
    assert assessment.risk_level == "low"


def test_intent_risk_classifier_detects_docs_template_before_maintenance() -> None:
    classifier = IntentRiskClassifier()
    assessment = classifier.classify("Update docs and help text for the quality harness")

    assert assessment.intent == "docs_update"
    assert assessment.template_id == "tpl_docs_update"

"""Tool manager contract and arg validation tests."""

from __future__ import annotations

from brain.adapters import validate_arguments


def test_validate_arguments_required_and_pattern() -> None:
    constraints = {
        "order_id": {"type": "string", "required": True, "pattern": "^[A-Z0-9]{6,12}$"},
        "amount": {"type": "number", "minimum": 1, "maximum": 1000},
    }

    missing = validate_arguments({}, constraints)
    assert missing.valid is False
    assert "Missing required argument" in missing.message

    bad_pattern = validate_arguments({"order_id": "abc", "amount": 5}, constraints)
    assert bad_pattern.valid is False
    assert "pattern" in bad_pattern.message.lower()

    ok = validate_arguments({"order_id": "OR12CD", "amount": 250}, constraints)
    assert ok.valid is True


def test_validate_arguments_fields_allowlist() -> None:
    constraints = {
        "fields": {"type": "array", "fields_allowlist": ["status", "shipment", "total_amount_usd"]}
    }

    invalid = validate_arguments({"fields": ["status", "secret_field"]}, constraints)
    assert invalid.valid is False
    assert "disallowed" in invalid.message.lower()

    valid = validate_arguments({"fields": ["status", "shipment"]}, constraints)
    assert valid.valid is True

"""Tests for brain.cli._error_hints — structured error envelopes."""

from __future__ import annotations

import json

import pytest

from brain.cli._error_hints import _classify, emit_json_error, error_envelope


# ── _classify ─────────────────────────────────────────────────────────────────


class TestClassify:
    @pytest.mark.parametrize(
        "message,expected_type",
        [
            ("no documents found in vector store", "not_indexed"),
            ("vector store is empty", "not_indexed"),
            ("index not found: please run sb context index", "not_indexed"),
            ("API key not set", "missing_credential"),
            ("Anthropic client error: 401", "provider_error"),
            ("provider unavailable after retries", "provider_error"),
            ("no such table: context_items", "db_not_initialised"),
            ("database connection failed", "db_error"),
            ("vault directory does not exist", "vault_error"),
            ("authentication failed: token expired", "auth_error"),
            ("unexpected NoneType error", "internal_error"),
        ],
    )
    def test_classifies_message(self, message, expected_type):
        etype, hint = _classify(message)
        assert etype == expected_type
        assert hint  # hint should never be empty

    def test_hint_contains_command(self):
        _, hint = _classify("no documents in vector store")
        assert "sb" in hint or "run" in hint.lower()

    def test_fallback_on_unknown(self):
        etype, hint = _classify("completely unknown error xyz123")
        assert etype == "internal_error"
        assert hint


# ── error_envelope ────────────────────────────────────────────────────────────


class TestErrorEnvelope:
    def test_ok_is_false(self):
        env = error_envelope("something went wrong")
        assert env["ok"] is False

    def test_has_error_key(self):
        env = error_envelope("bad thing happened")
        assert "error" in env

    def test_error_has_required_fields(self):
        env = error_envelope("connection refused")
        err = env["error"]
        assert "type" in err
        assert "message" in err
        assert "hint" in err

    def test_message_preserved(self):
        env = error_envelope("vector store is empty")
        assert env["error"]["message"] == "vector store is empty"

    def test_explicit_error_type_wins(self):
        env = error_envelope("oops", error_type="my_custom_type")
        assert env["error"]["type"] == "my_custom_type"

    def test_explicit_hint_wins(self):
        env = error_envelope("oops", hint="run `sb magic`")
        assert env["error"]["hint"] == "run `sb magic`"

    def test_extra_fields_merged(self):
        env = error_envelope("oops", extra={"trace_id": "abc123"})
        assert env["trace_id"] == "abc123"

    def test_auto_enrichment_for_not_indexed(self):
        env = error_envelope("no documents found in vector store")
        assert "context index" in env["error"]["hint"]

    def test_auto_enrichment_for_db(self):
        env = error_envelope("no such table: events")
        hint = env["error"]["hint"]
        assert "doctor" in hint

    def test_is_json_serializable(self):
        env = error_envelope("test error")
        serialized = json.dumps(env)
        parsed = json.loads(serialized)
        assert parsed["ok"] is False


# ── emit_json_error ───────────────────────────────────────────────────────────


class TestEmitJsonError:
    def test_prints_json_to_stdout(self, capsys):
        with pytest.raises(SystemExit):
            emit_json_error("vector store is empty")
        out = capsys.readouterr().out
        parsed = json.loads(out)
        assert parsed["ok"] is False
        assert "error" in parsed

    def test_exits_with_code(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            emit_json_error("oops", exit_code=2)
        assert exc_info.value.code == 2

    def test_default_exit_code_is_1(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            emit_json_error("oops")
        assert exc_info.value.code == 1

    def test_envelope_is_valid_json(self, capsys):
        with pytest.raises(SystemExit):
            emit_json_error("some error")
        out = capsys.readouterr().out
        parsed = json.loads(out)
        assert isinstance(parsed, dict)

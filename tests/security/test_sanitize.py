"""Tests for brain.security.sanitize."""

from __future__ import annotations

import pytest

from brain.security.sanitize import (
    is_dangerous_unicode,
    sanitize_for_terminal,
    strip_ansi,
    strip_c0_controls,
    strip_dangerous_unicode,
)

# ── strip_ansi ────────────────────────────────────────────────────────────────


class TestStripAnsi:
    def test_no_escape_unchanged(self):
        text = "Hello, World!"
        assert strip_ansi(text) == text

    def test_strips_color_code(self):
        assert strip_ansi("\x1b[31mred\x1b[0m") == "red"

    def test_strips_bold(self):
        assert strip_ansi("\x1b[1mbold\x1b[0m") == "bold"

    def test_strips_multi_param_csi(self):
        assert strip_ansi("\x1b[1;32mgreen bold\x1b[0m") == "green bold"

    def test_strips_osc_title_sequence(self):
        text = "\x1b]0;terminal title\x07"
        assert strip_ansi(text) == ""

    def test_strips_osc_with_st(self):
        text = "\x1b]2;window\x1b\\"
        assert strip_ansi(text) == ""

    def test_strips_bare_esc(self):
        assert strip_ansi("\x1bcA") == "A"

    def test_preserves_normal_text(self):
        assert strip_ansi("no escapes here") == "no escapes here"

    def test_mixed_content(self):
        result = strip_ansi("\x1b[32mOK\x1b[0m — meeting notes")
        assert result == "OK — meeting notes"

    def test_empty_string(self):
        assert strip_ansi("") == ""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("\x1b[A", ""),  # cursor up
            ("\x1b[2J", ""),  # clear screen
            ("\x1b[?25l", ""),  # hide cursor
        ],
    )
    def test_various_csi(self, raw, expected):
        assert strip_ansi(raw) == expected


# ── strip_c0_controls ─────────────────────────────────────────────────────────


class TestStripC0Controls:
    def test_preserves_tab_lf_cr(self):
        text = "col1\tcol2\nrow2\rcol1"
        assert strip_c0_controls(text) == text

    def test_strips_null_byte(self):
        assert strip_c0_controls("hel\x00lo") == "hello"

    def test_strips_bell(self):
        assert strip_c0_controls("ding\x07dong") == "dingdong"

    def test_strips_backspace(self):
        assert strip_c0_controls("ab\x08c") == "abc"

    def test_strips_form_feed(self):
        assert strip_c0_controls("page\x0cbreak") == "pagebreak"

    def test_strips_escape_char(self):
        assert strip_c0_controls("a\x1bb") == "ab"

    def test_empty(self):
        assert strip_c0_controls("") == ""


# ── strip_dangerous_unicode ───────────────────────────────────────────────────


class TestStripDangerousUnicode:
    def test_strips_bidi_lre(self):
        # LRE U+202A
        assert strip_dangerous_unicode("abc‪def") == "abcdef"

    def test_strips_bidi_rle(self):
        # RLE U+202B
        assert strip_dangerous_unicode("abc‫def") == "abcdef"

    def test_strips_bidi_pdf(self):
        # PDF U+202C
        assert strip_dangerous_unicode("abc‬def") == "abcdef"

    def test_strips_bidi_lro_rlo(self):
        assert strip_dangerous_unicode("‭‮") == ""

    def test_strips_bidi_isolates(self):
        # LRI U+2066, RLI U+2067, FSI U+2068, PDI U+2069
        assert strip_dangerous_unicode("⁦⁧⁨⁩") == ""

    def test_strips_bidi_marks(self):
        # LRM U+200E, RLM U+200F
        assert strip_dangerous_unicode("‎‏") == ""

    def test_strips_zwsp(self):
        # ZWSP U+200B
        assert strip_dangerous_unicode("a​b") == "ab"

    def test_strips_zwj(self):
        # ZWJ U+200D
        assert strip_dangerous_unicode("a‍b") == "ab"

    def test_strips_zwnj(self):
        # ZWNJ U+200C
        assert strip_dangerous_unicode("a‌b") == "ab"

    def test_strips_bom(self):
        assert strip_dangerous_unicode("﻿hello") == "hello"

    def test_strips_word_joiner(self):
        # Word joiner U+2060
        assert strip_dangerous_unicode("a⁠b") == "ab"

    def test_strips_line_separator(self):
        # U+2028
        assert strip_dangerous_unicode("a b") == "ab"

    def test_strips_paragraph_separator(self):
        # U+2029
        assert strip_dangerous_unicode("a b") == "ab"

    def test_preserves_normal_text(self):
        text = "Hello — こんにちは — café — 日本語"
        assert strip_dangerous_unicode(text) == text

    def test_empty_string(self):
        assert strip_dangerous_unicode("") == ""


# ── is_dangerous_unicode ──────────────────────────────────────────────────────


class TestIsDangerousUnicode:
    @pytest.mark.parametrize(
        "ch",
        [
            "​",  # ZWSP
            "‌",  # ZWNJ
            "‍",  # ZWJ
            "﻿",  # BOM
            "‪",  # LRE
            "‫",  # RLE
            "‬",  # PDF
            " ",  # LS
            " ",  # PS
        ],
    )
    def test_dangerous_chars(self, ch):
        assert is_dangerous_unicode(ch)

    @pytest.mark.parametrize("ch", ["a", "1", " ", "\n", "\t", "é", "日"])
    def test_safe_chars(self, ch):
        assert not is_dangerous_unicode(ch)

    def test_multi_char_string_is_not_dangerous(self):
        assert not is_dangerous_unicode("ab")


# ── sanitize_for_terminal (combined) ─────────────────────────────────────────


class TestSanitizeForTerminal:
    def test_strips_ansi_and_bidi(self):
        text = "\x1b[31mred\x1b[0m ‪payload‬"
        result = sanitize_for_terminal(text)
        assert "\x1b" not in result
        assert "‪" not in result
        assert "‬" not in result
        assert "red" in result
        assert "payload" in result

    def test_preserves_newlines_and_tabs(self):
        text = "col1\tcol2\nrow2"
        assert sanitize_for_terminal(text) == text

    def test_strips_zwsp_from_terminal_output(self):
        text = "hello​world"
        assert sanitize_for_terminal(text) == "helloworld"

    def test_empty_string(self):
        assert sanitize_for_terminal("") == ""

    def test_clean_text_unchanged(self):
        text = "Meeting summary: Q3 targets reviewed. Action: operator to follow up."
        assert sanitize_for_terminal(text) == text

    def test_strips_null_and_bidi_in_one_pass(self):
        text = "a\x00‎b"
        result = sanitize_for_terminal(text)
        assert result == "ab"

    def test_unicode_text_preserved(self):
        text = "日本語のテキスト — données — кириллица"
        assert sanitize_for_terminal(text) == text

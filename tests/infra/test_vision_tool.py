"""Tests for the kernel vision tool (Phase 5)."""

from __future__ import annotations

import base64
import tempfile
from unittest.mock import MagicMock, patch


from brain.kernel.tools.vision import SUPPORTED_EXTENSIONS, vision_analyze


# ---------------------------------------------------------------------------
# Error cases
# ---------------------------------------------------------------------------


def test_vision_analyze_missing_file():
    result = vision_analyze("/tmp/does_not_exist_9999.png")
    assert "error" in result
    assert "not found" in result["error"].lower()


def test_vision_analyze_unsupported_extension():
    with tempfile.NamedTemporaryFile(suffix=".bmp", delete=False) as f:
        f.write(b"fake")
        path = f.name
    result = vision_analyze(path)
    assert "error" in result
    assert "Unsupported" in result["error"]


def test_vision_analyze_supported_extensions_constant():
    assert ".png" in SUPPORTED_EXTENSIONS
    assert ".jpg" in SUPPORTED_EXTENSIONS
    assert ".jpeg" in SUPPORTED_EXTENSIONS
    assert ".gif" in SUPPORTED_EXTENSIONS
    assert ".webp" in SUPPORTED_EXTENSIONS


# ---------------------------------------------------------------------------
# Provider integration (mocked)
# ---------------------------------------------------------------------------


def test_vision_analyze_sends_base64_image():
    """Verify the message sent to provider contains base64-encoded image."""
    captured_messages: list = []

    mock_provider = MagicMock()
    mock_provider.generate.side_effect = lambda messages, tools, **kw: (
        captured_messages.extend(messages) or MagicMock(text="a cat")
    )

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        image_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8  # minimal PNG-like bytes
        f.write(image_bytes)
        path = f.name

    with patch("brain.providers.make_provider_chain", return_value=mock_provider):
        result = vision_analyze(path, question="What is this?")

    assert "analysis" in result
    assert result["image_path"] == path
    assert result["question"] == "What is this?"

    # Verify message structure
    assert len(captured_messages) == 1
    content = captured_messages[0]["content"]
    image_block = next(b for b in content if b.get("type") == "image")
    assert image_block["source"]["type"] == "base64"
    assert image_block["source"]["media_type"] == "image/png"
    expected_b64 = base64.standard_b64encode(image_bytes).decode()
    assert image_block["source"]["data"] == expected_b64


def test_vision_analyze_correct_media_type_for_jpg():
    mock_provider = MagicMock()
    mock_provider.generate.return_value = MagicMock(text="a dog")
    captured_messages: list = []
    mock_provider.generate.side_effect = lambda messages, tools, **kw: (
        captured_messages.extend(messages) or MagicMock(text="a dog")
    )

    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
        f.write(b"fake jpg bytes")
        path = f.name

    with patch("brain.providers.make_provider_chain", return_value=mock_provider):
        vision_analyze(path)

    image_block = next(b for b in captured_messages[0]["content"] if b.get("type") == "image")
    assert image_block["source"]["media_type"] == "image/jpeg"


def test_vision_analyze_default_question():
    """When no question is provided, defaults to 'Describe this image.'"""
    mock_provider = MagicMock()
    captured_messages: list = []
    mock_provider.generate.side_effect = lambda messages, tools, **kw: (
        captured_messages.extend(messages) or MagicMock(text="desc")
    )

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(b"fake")
        path = f.name

    with patch("brain.providers.make_provider_chain", return_value=mock_provider):
        result = vision_analyze(path)

    assert result["question"] == "Describe this image."
    text_block = next(b for b in captured_messages[0]["content"] if b.get("type") == "text")
    assert text_block["text"] == "Describe this image."


# ---------------------------------------------------------------------------
# Registry registration
# ---------------------------------------------------------------------------


def test_vision_tool_registered_in_default_registry():
    from brain.kernel.tooling.registry import ToolRegistry, _register_builtins

    reg = ToolRegistry()
    _register_builtins(reg)
    assert "vision.analyze" in reg
    spec = reg.get("vision.analyze")
    assert spec is not None
    assert spec.name == "Vision Analyzer"


def test_vision_tool_spec_is_read_only():
    from brain.kernel.contracts import SafetyClass
    from brain.kernel.tooling.registry import ToolRegistry, _register_builtins

    reg = ToolRegistry()
    _register_builtins(reg)
    spec = reg.get("vision.analyze")
    assert spec.safety_class == SafetyClass.READ_ONLY


def test_vision_tool_callable_registered():
    from brain.kernel.tooling.registry import ToolRegistry, _register_builtins

    reg = ToolRegistry()
    _register_builtins(reg)
    fn = reg.get_callable("vision.analyze")
    assert fn is not None
    assert callable(fn)

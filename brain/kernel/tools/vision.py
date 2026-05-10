"""Kernel vision tool — analyze images via provider vision API."""

from __future__ import annotations

import base64
from pathlib import Path

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}

_EXT_TO_MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def vision_analyze(image_path: str, question: str = "Describe this image.") -> dict:
    """Analyze an image file and answer a question about it.

    Returns a dict with ``analysis``, ``image_path``, and ``question`` on
    success, or ``{"error": "<reason>"}`` on failure.
    """
    p = Path(image_path)
    if not p.exists():
        return {"error": f"File not found: {image_path}"}
    if p.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return {"error": f"Unsupported format: {p.suffix}"}

    media_type = _EXT_TO_MEDIA[p.suffix.lower()]
    b64 = base64.standard_b64encode(p.read_bytes()).decode()

    from brain.providers import make_provider_chain

    provider = make_provider_chain(["anthropic", "openai", "local"])
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": media_type, "data": b64},
                },
                {"type": "text", "text": question},
            ],
        }
    ]
    result = provider.generate(messages=messages, tools=[])
    return {"analysis": result.text, "image_path": image_path, "question": question}

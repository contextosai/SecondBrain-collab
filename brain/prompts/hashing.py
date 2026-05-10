"""Stable prompt canonicalization and hashing."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_TRAILING_SPACES = re.compile(r"[ \t]+$", re.MULTILINE)
_MULTI_BLANKS = re.compile(r"\n{3,}")


def canonicalize_text(text: str) -> str:
    cleaned = _TRAILING_SPACES.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = _MULTI_BLANKS.sub("\n\n", cleaned)
    return cleaned.strip()


def stable_render_hash(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()

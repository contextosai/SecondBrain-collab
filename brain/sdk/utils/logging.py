"""SDK-level structured logging, enabled by SB_TRACE=1."""

from __future__ import annotations

import logging
import os
import uuid


def get_sdk_logger(name: str) -> logging.Logger:
    """Return a logger under the ``secondbrain.sdk`` namespace.

    Debug output is written to stderr only when ``SB_TRACE=1`` is set.
    """
    logger = logging.getLogger(f"secondbrain.sdk.{name}")
    if os.environ.get("SB_TRACE") == "1" and not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s [SB_SDK] %(name)s %(levelname)s %(message)s")
        )
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    return logger


def new_trace_id() -> str:
    """Return a short 16-hex-char trace correlation ID."""
    return uuid.uuid4().hex[:16]

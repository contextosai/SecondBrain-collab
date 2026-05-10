"""Indriya connectors — pluggable sensory input sources.

Each connector implements the ``Connector`` protocol: ``poll() -> list[dict]``.
Connectors are pure data fetchers — they return normalized signal dicts
that IndriyaAdapter folds into the impulse payload.
"""

from __future__ import annotations

import os
import platform
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Connector(Protocol):
    """Protocol for pluggable sensory input sources."""

    name: str

    def poll(self) -> list[dict[str, Any]]:
        """Return zero or more signal dicts since last poll."""
        ...


# ── FileWatcherConnector ─────────────────────────────────────────────


class FileWatcherConnector:
    """Watches a directory for new/modified files since last poll."""

    name: str = "file_watcher"

    def __init__(
        self, watch_dir: Path | str, extensions: tuple[str, ...] = (".md", ".txt")
    ) -> None:
        self._watch_dir = Path(watch_dir)
        self._extensions = extensions
        self._last_poll: float = time.time()

    def poll(self) -> list[dict[str, Any]]:
        signals: list[dict[str, Any]] = []
        if not self._watch_dir.exists():
            return signals
        cutoff = self._last_poll
        self._last_poll = time.time()
        for ext in self._extensions:
            for path in self._watch_dir.rglob(f"*{ext}"):
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if mtime >= cutoff:
                    signals.append(
                        {
                            "source_type": "file",
                            "path": str(path),
                            "filename": path.name,
                            "modified_at": datetime.fromtimestamp(
                                mtime, tz=timezone.utc
                            ).isoformat(),
                        }
                    )
        return signals


# ── ContextSignalConnector ───────────────────────────────────────────


class ContextSignalConnector:
    """Emits ambient context signals: timezone, hostname, cwd."""

    name: str = "context_signal"

    def poll(self) -> list[dict[str, Any]]:
        return [
            {
                "source_type": "context",
                "hostname": platform.node(),
                "cwd": os.getcwd(),
                "platform": platform.system(),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ]


# ── VisionConnector ──────────────────────────────────────────────────


class VisionConnector:
    """Wraps the kernel vision_analyze tool as an Indriya connector.

    Only emits signals when an image path is provided.
    """

    name: str = "vision"

    def __init__(self, image_path: str | None = None) -> None:
        self._image_path = image_path

    def set_image(self, path: str) -> None:
        self._image_path = path

    def poll(self) -> list[dict[str, Any]]:
        if not self._image_path:
            return []
        path = self._image_path
        self._image_path = None  # consume once
        return [
            {
                "source_type": "vision",
                "image_path": path,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ]

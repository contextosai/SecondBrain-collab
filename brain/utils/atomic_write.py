"""Atomic file-write utilities.

Pattern: write to a sibling temp file → fsync → rename.
``os.replace()`` is atomic on POSIX (rename(2)); on Windows it is as close to
atomic as the OS allows.

Why this matters:
  A plain ``Path.write_text()`` or ``open(path, "w")`` leaves the file in a
  partially-written state if the process is killed or the disk fills up mid-
  write.  The rename-based pattern ensures the old file is intact until the
  new one is fully flushed.

Usage::

    from brain.utils.atomic_write import atomic_write_text, atomic_write_json

    atomic_write_text(Path("vault/notes/idea.md"), content)
    atomic_write_json(Path("~/.config/secondbrain/state.json"), state_dict)
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def atomic_write_bytes(
    path: str | Path,
    data: bytes,
    *,
    mode: int = 0o600,
    encoding: str = "utf-8",
) -> None:
    """Write *data* bytes to *path* atomically.

    Creates the parent directory if it does not exist.  The file is written to
    a temp file in the same directory, fsynced, then renamed over *path*.
    """
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)

    # Use the same directory so the rename is on one filesystem (avoids EXDEV)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".~" + path.name + ".")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:  # noqa: BLE001 — clean up tempfile on any failure incl. SIGINT
        try:
            os.unlink(tmp)
        except OSError:  # silent-ok: tempfile may already be gone
            pass
        raise


def atomic_write_text(
    path: str | Path,
    text: str,
    *,
    encoding: str = "utf-8",
    mode: int = 0o644,
) -> None:
    """Write *text* to *path* atomically (UTF-8 by default)."""
    atomic_write_bytes(path, text.encode(encoding), mode=mode)


def atomic_write_json(
    path: str | Path,
    obj: Any,
    *,
    indent: int = 2,
    sort_keys: bool = False,
    mode: int = 0o600,
) -> None:
    """Serialize *obj* as JSON and write to *path* atomically."""
    text = json.dumps(obj, indent=indent, sort_keys=sort_keys, ensure_ascii=False)
    atomic_write_bytes(path, (text + "\n").encode("utf-8"), mode=mode)

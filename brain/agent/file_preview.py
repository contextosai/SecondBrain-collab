"""Safe text-file previewing with allow-list root enforcement.

Extracted from ExecutionGuard. Not SQL-related; lives here because the
guard still surfaces it as a tool and the ingress check (allow-list
roots) is the only thing keeping it safe.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def is_allowed_path(path: Path, allowed_roots: list[str]) -> bool:
    roots = [Path(root).expanduser().resolve() for root in allowed_roots if str(root).strip()]
    if not roots:
        return False
    resolved_path = path.resolve()
    for root in roots:
        try:
            resolved_path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def preview_file(
    path: str,
    *,
    allowed_roots: list[str],
    lines: int = 40,
) -> dict[str, Any]:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = (Path.cwd() / candidate).resolve()

    if not is_allowed_path(candidate, allowed_roots):
        return {"status": "error", "error": f"Path is not allowed: {candidate}"}
    if not candidate.exists() or not candidate.is_file():
        return {"status": "error", "error": f"File not found: {candidate}"}

    try:
        limit = max(1, min(int(lines), 400))
        text = candidate.read_text(encoding="utf-8", errors="ignore")
        selected_lines = text.splitlines()[:limit]
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "error": str(exc)}

    return {
        "status": "ok",
        "path": str(candidate),
        "line_count": len(selected_lines),
        "preview": "\n".join(selected_lines),
    }


__all__ = ["is_allowed_path", "preview_file"]

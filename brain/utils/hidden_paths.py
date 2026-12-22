"""One definition of "hidden" for every reader that walks user files.

A dot-prefixed path component means "skip me" only when it sits *below* the
directory being read. The same component *above* that directory says nothing
about the files in it: ``make setup`` puts the demo vault in
``.secondbrain/demo_vault``, and git worktrees often live under
``.claude/worktrees``. Testing every component of an absolute path silently
empties such a tree.
"""

from __future__ import annotations

from pathlib import Path


def is_hidden_path(path: Path, root: Path | None = None) -> bool:
    """Return True when *path* is hidden as seen from *root*.

    Only components below *root* count. Without a root, or when *path* lies
    outside it, every component counts. Keep that strict reading for paths that
    agents or network callers supply: it is what stops ``~/.ssh/config`` from
    being read into the index.
    """
    parts = path.parts
    if root is not None and path.is_relative_to(root):
        parts = path.relative_to(root).parts
    return any(part.startswith(".") and part not in {".", ".."} for part in parts)

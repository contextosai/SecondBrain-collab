"""CLI shim for the silent-failure linter.

The real implementation lives in :mod:`brain.dev.silent_failures` so the
``sb dev silent-failures`` CLI command and tests can import it cleanly.
This script stays in ``tools/`` to mirror the convention used by
``tools/check_layers.py`` — a stable, no-frills entry point for CI and
ad-hoc shell use.

Run::

    python tools/check_silent_failures.py [--root .] [--scan brain] [--json]
                                          [--min-severity low|medium|high]

See :mod:`brain.dev.silent_failures` for the full surface, exit codes,
and suppression markers.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Allow running as a plain script without `pip install -e .` by ensuring
# the repo root is on sys.path before importing brain.*.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Re-export the public surface so existing importlib-based test loaders
# (tests/test_check_silent_failures.py) keep working unchanged.
from brain.dev.silent_failures import (  # noqa: E402, F401
    DEFAULT_BASELINE_PATH,
    REPO_ROOT_DEFAULT,
    SEVERITY_ORDER,
    Finding,
    check_file,
    check_tree,
    count_by_rule,
    iter_python_files,
    load_baseline,
    main,
    regressions_against,
)


if __name__ == "__main__":
    raise SystemExit(main())

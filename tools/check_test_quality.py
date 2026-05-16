"""CLI shim for the test-quality linter.

The real implementation lives in :mod:`brain.dev.test_quality`. This
script stays in ``tools/`` to mirror the convention used by
``tools/check_layers.py`` and ``tools/check_silent_failures.py`` — a
stable, no-frills entry point for CI and ad-hoc shell use.

Run::

    python tools/check_test_quality.py [--root .] [--scan tests] [--json]
                                       [--min-severity low|medium|high]

See :mod:`brain.dev.test_quality` for the full surface, exit codes,
and the ``# test-ok`` annotation.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from brain.dev.test_quality import (  # noqa: E402, F401
    DEFAULT_BASELINE_PATH,
    REPO_ROOT_DEFAULT,
    SEVERITY_ORDER,
    Finding,
    check_file,
    check_tree,
    count_by_rule,
    iter_test_files,
    load_baseline,
    main,
    regressions_against,
)


if __name__ == "__main__":
    raise SystemExit(main())

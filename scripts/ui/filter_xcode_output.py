#!/usr/bin/env python3
"""Filter noisy known Xcode/CoreSimulator warnings from build logs."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable, Iterator

_CORESIM_BLOCK_START = re.compile(r"DVTErrorPresenter: Unable to load simulator devices\.")
_IOSSIM_DISABLED_LINE = re.compile(
    r"iOSSimulator: \[SimServiceContext sharedServiceContextForDeveloperDir:error:\] "
    r"returned nil .*Simulator device support disabled\."
)


def filter_xcode_output(lines: Iterable[str]) -> Iterator[str]:
    """Drop the known CoreSimulator version mismatch warning cluster only."""
    suppress_coresim_block = False

    for line in lines:
        if suppress_coresim_block:
            if not line.strip():
                suppress_coresim_block = False
            continue

        if _CORESIM_BLOCK_START.search(line):
            suppress_coresim_block = True
            continue

        if _IOSSIM_DISABLED_LINE.search(line):
            continue

        yield line


def main() -> int:
    for line in filter_xcode_output(sys.stdin):
        sys.stdout.write(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

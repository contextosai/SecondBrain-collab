from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = REPO_ROOT / "scripts" / "ui" / "filter_xcode_output.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("filter_xcode_output", MODULE_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_filter_xcode_output_removes_known_coresimulator_warning() -> None:
    module = _load_module()
    sample = """\
2026-04-22 09:57:26.699 xcodebuild[24683:10811906]  DVTErrorPresenter: Unable to load simulator devices.
Domain: DVTCoreSimulatorAdditionsErrorDomain
Code: 3
Failure Reason: The version of the CoreSimulator framework installed on this Mac is out-of-date and not supported by this version of Xcode.
Recovery Suggestion: Please ensure that you have installed all available updates to your Mac's software, and that you are running the most recent version of Xcode supported by macOS.
--
CoreSimulator is out of date. Current version (1051.49.0) is older than build version (1051.50.0).
Domain: DVTCoreSimulatorAdditionsErrorDomain
Code: 3
--

2026-04-22 09:57:26.699 xcodebuild[24683:10811906]  iOSSimulator: [SimServiceContext sharedServiceContextForDeveloperDir:error:] returned nil (Error Domain=DVTCoreSimulatorAdditionsErrorDomain Code=3 "CoreSimulator is out of date. Current version (1051.49.0) is older than build version (1051.50.0)." UserInfo={NSLocalizedDescription=CoreSimulator is out of date. Current version (1051.49.0) is older than build version (1051.50.0).}). Simulator device support disabled.
Command line invocation:
    /Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild build

** BUILD SUCCEEDED **
"""  # noqa: E501

    filtered = "".join(module.filter_xcode_output(sample.splitlines(keepends=True)))

    assert "CoreSimulator is out of date" not in filtered
    assert "Unable to load simulator devices" not in filtered
    assert "Simulator device support disabled" not in filtered
    assert "Command line invocation:" in filtered
    assert "** BUILD SUCCEEDED **" in filtered


def test_filter_xcode_output_preserves_unrelated_warnings() -> None:
    module = _load_module()
    sample = """\
warning: Metadata extraction skipped. No AppIntents.framework dependency found.
** BUILD SUCCEEDED **
"""

    filtered = "".join(module.filter_xcode_output(sample.splitlines(keepends=True)))

    assert filtered == sample

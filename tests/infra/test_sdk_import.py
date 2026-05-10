"""Public API surface test — ensures no accidental symbol removal from brain.sdk."""

from __future__ import annotations

from pathlib import Path

GOLDEN_FILE = Path(__file__).parent.parent / "golden" / "sdk_public_symbols.txt"


def test_public_api_surface() -> None:
    """brain.sdk exports exactly the symbols listed in the golden file."""
    import brain.sdk as sdk_module

    actual = sorted(n for n in dir(sdk_module) if not n.startswith("_"))
    expected = GOLDEN_FILE.read_text().splitlines()
    assert actual == expected, (
        "SDK public surface changed!\n"
        f"Added:   {sorted(set(actual) - set(expected))}\n"
        f"Removed: {sorted(set(expected) - set(actual))}\n"
        "Update tests/golden/sdk_public_symbols.txt deliberately if intentional."
    )


def test_all_exports_importable() -> None:
    """Every symbol in __all__ can be imported without error.

    ``Trajectory`` is optional (requires brain.grounded); skip it if None.
    """
    import brain.sdk as sdk_module

    for name in sdk_module.__all__:
        obj = getattr(sdk_module, name, None)
        if name == "Trajectory" and obj is None:
            continue  # grounded subsystem is optional
        assert obj is not None, f"brain.sdk.{name} is listed in __all__ but not importable"


def test_version_string() -> None:
    """brain.sdk.__version__ is a non-empty string."""
    import brain.sdk as sdk_module

    assert isinstance(sdk_module.__version__, str)
    assert sdk_module.__version__ != ""

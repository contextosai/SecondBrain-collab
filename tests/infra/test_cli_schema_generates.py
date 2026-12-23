"""`sb ui-schema` works with every Typer the project allows.

The rest of its tests are slow, and nobody saw it break when Typer began to bundle Click.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import pytest

from brain.ui_schema.generator import _type_and_choices, generate_cli_schema, load_cli_schema


def test_generated_schema_matches_the_committed_one():
    assert generate_cli_schema() == load_cli_schema()


class _Colour(str, Enum):
    RED = "red"
    BLUE = "blue"


@pytest.mark.parametrize(
    ("annotation", "extra", "expected"),
    [
        (str, {}, ("text", [])),
        (list[str], {}, ("text", [])),
        (bool, {}, ("boolean", [])),
        (int, {}, ("integer", [])),
        (int, {"min": 1}, ("integer range", [])),
        (float, {"max": 1.0}, ("float range", [])),
        (Path, {}, ("path", [])),
        (Path, {"dir_okay": False}, ("file", [])),
        (Path, {"file_okay": False}, ("directory", [])),
        (_Colour, {}, ("choice", ["red", "blue"])),
        (Literal["on", "off"], {}, ("choice", ["on", "off"])),
    ],
)
def test_types_are_named_alike_when_typer_keeps_the_annotation(annotation, extra, expected):
    """Typer 0.29 dropped Click's types. Older ones are covered by the test above."""
    info = SimpleNamespace(
        file_okay=extra.pop("file_okay", True), dir_okay=extra.pop("dir_okay", True)
    )
    descriptor = SimpleNamespace(annotation=annotation, parameter_info=info)

    assert _type_and_choices(SimpleNamespace(type_descriptor=descriptor, **extra)) == expected

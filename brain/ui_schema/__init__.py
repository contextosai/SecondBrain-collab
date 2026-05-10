"""CLI schema generation for UI parity layers."""

from .generator import (
    CLI_SCHEMA_PATH,
    generate_cli_schema,
    load_cli_schema,
    write_cli_schema,
)

__all__ = [
    "CLI_SCHEMA_PATH",
    "generate_cli_schema",
    "load_cli_schema",
    "write_cli_schema",
]

"""SDK exception hierarchy — every error includes a 'hint' for actionable remediation."""

from __future__ import annotations


class SBError(Exception):
    """Base SDK exception. Always includes a how-to-fix hint."""

    hint: str = ""

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.hint = hint or self.__class__.hint

    def __str__(self) -> str:
        base = super().__str__()
        if self.hint:
            return f"{base}\nHint: {self.hint}"
        return base


class SBNotInitializedError(SBError):
    """DB or vault not found at the expected path."""

    hint = (
        "Run `sb doctor` to diagnose, or pass db_path/vault_path explicitly to SecondBrain.local()."
    )


class SBConnectionError(SBError):
    """Cannot reach the `sb serve` daemon."""

    hint = "Start the daemon with `sb serve --port 8000` and retry."


class SBSchemaError(SBError):
    """Snapshot failed schema validation."""

    def __init__(
        self,
        message: str,
        *,
        schema_version: str = "",
        field_path: str = "",
        hint: str = "",
    ) -> None:
        super().__init__(
            message, hint=hint or "Check the snapshot payload against the schema contract."
        )
        self.schema_version = schema_version
        self.field_path = field_path


class SBVersionError(SBError):
    """Requested schema_version is not supported, or no upcaster chain exists."""

    hint = "Call sb.schema.supported() to see available versions."

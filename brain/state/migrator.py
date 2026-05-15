"""Compatibility wrapper for database migration helpers."""

from brain.db.migrator import Migrator, run_migrations

__all__ = ["Migrator", "run_migrations"]

"""JSON schema export utilities for marketing domain models."""

from __future__ import annotations

import json
from pathlib import Path

from brain.contracts.paths import marketing_campaign_schema_path

from .models import CampaignSpec


def export_campaign_spec_schema(output_path: Path | None = None) -> dict:
    """Export CampaignSpec JSON schema.

    If output_path is provided, write schema to that file.
    Returns the schema dict.
    """
    schema = CampaignSpec.model_json_schema()

    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(schema, indent=2))

    return schema


def get_schema_path() -> Path:
    """Return the canonical schema output path."""
    return marketing_campaign_schema_path()


def ensure_schema_exported() -> Path:
    """Export schema to canonical path if not already present. Returns path."""
    path = get_schema_path()
    if not path.exists():
        export_campaign_spec_schema(path)
    return path

"""JSON schema export utilities for ContextOS typed pack and injection models."""

from __future__ import annotations

import json
from pathlib import Path

from brain.contracts.paths import runtime_contract_path


def export_preference_pack_schema(output_path: Path | None = None) -> dict:
    """Export PreferencePack JSON schema."""
    from .typed_packs import PreferencePack

    schema = PreferencePack.model_json_schema()
    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(schema, indent=2))
    return schema


def export_decision_spec_schema(output_path: Path | None = None) -> dict:
    """Export DecisionSpec JSON schema."""
    from brain.decisions.spec import DecisionSpec

    schema = DecisionSpec.model_json_schema()
    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(schema, indent=2))
    return schema


def get_preference_pack_schema_path() -> Path:
    return runtime_contract_path("preference_pack.v1.schema.json")


def get_decision_spec_schema_path() -> Path:
    return runtime_contract_path("decision_spec.v1.schema.json")


def ensure_schemas_exported() -> tuple[Path, Path]:
    """Export both schemas to canonical paths if not already present."""
    pref_path = get_preference_pack_schema_path()
    if not pref_path.exists():
        export_preference_pack_schema(pref_path)

    dec_path = get_decision_spec_schema_path()
    if not dec_path.exists():
        export_decision_spec_schema(dec_path)

    return pref_path, dec_path

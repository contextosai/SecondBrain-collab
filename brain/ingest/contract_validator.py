"""Runtime validation for context-refinery contract payloads."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from brain.config import get_contracts_dir


class ContractValidationError(ValueError):
    """Raised when a refinery payload violates its published JSON schema."""


@lru_cache(maxsize=16)
def _load_schema(schema_name: str, contracts_dir: str) -> dict[str, Any]:
    schema_path = Path(contracts_dir) / schema_name
    return json.loads(schema_path.read_text(encoding="utf-8"))


class RefineryContractValidator:
    """Validate refinery records against committed JSON schemas."""

    def __init__(self, contracts_dir: Path | None = None) -> None:
        self.contracts_dir = Path(contracts_dir or get_contracts_dir())
        try:
            import jsonschema  # type: ignore[import-untyped]
        except ImportError as exc:  # pragma: no cover - dependency is present in repo env
            raise RuntimeError("jsonschema is required for context-refinery validation") from exc
        self._validator_mod = jsonschema

    def validate_payload(self, schema_name: str, payload: dict[str, Any] | BaseModel) -> None:
        data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        schema = _load_schema(schema_name, str(self.contracts_dir))
        try:
            self._validator_mod.validate(data, schema)
        except Exception as exc:  # noqa: BLE001
            raise ContractValidationError(f"{schema_name}: {exc}") from exc

    def validate_raw_artifact(self, artifact: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("raw_artifact.schema.json", artifact)

    def validate_segment(self, segment: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("normalized_segment.schema.json", segment)

    def validate_score(self, score: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("segment_score.schema.json", score)

    def validate_promotion_record(self, record: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("promotion_record.schema.json", record)

    def validate_fact(self, fact: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("fact_record.schema.json", fact)

    def validate_decision(self, decision: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("decision_record.schema.json", decision)

    def validate_workflow(self, workflow: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("workflow_asset.schema.json", workflow)

    def validate_open_loop(self, open_loop: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("open_loop_record.schema.json", open_loop)

    def validate_evidence_bundle(self, bundle: dict[str, Any] | BaseModel) -> None:
        self.validate_payload("evidence_bundle.schema.json", bundle)

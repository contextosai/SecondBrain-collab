"""Load and validate capability bundle files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from brain.capabilities.models import CapabilityBundle, CapabilityBundleSummary
from brain.capabilities.paths import CapabilityPathResolver, PathResolutionError
from brain.config import Settings


class CapabilityCoverageSummary(BaseModel):
    """Quality/eval coverage extracted from a capability bundle."""

    contribution_targets: list[str] = Field(default_factory=list)
    quality_targets: list[str] = Field(default_factory=list)
    eval_targets: list[str] = Field(default_factory=list)
    gate_targets: list[str] = Field(default_factory=list)
    uncovered_quality_targets: list[str] = Field(default_factory=list)


class CapabilityBundleValidationResult(BaseModel):
    """Structured result for validating one capability bundle."""

    path: str
    valid: bool
    errors: list[str] = Field(default_factory=list)
    bundle: CapabilityBundleSummary | None = None
    coverage: CapabilityCoverageSummary | None = None
    resolved_paths: list[dict[str, str]] = Field(default_factory=list)


def load_capability_bundle_file(path: str | Path) -> CapabilityBundle:
    """Load one YAML/JSON capability bundle file."""
    bundle_path = Path(path).expanduser()
    payload = _load_payload(bundle_path)
    return CapabilityBundle.model_validate(payload)


def validate_capability_bundle_file(
    path: str | Path,
    *,
    check_paths: bool = False,
    settings: Settings | None = None,
) -> CapabilityBundleValidationResult:
    """Validate one bundle and optionally verify local path references exist."""
    bundle_path = Path(path).expanduser()
    try:
        bundle = load_capability_bundle_file(bundle_path)
    except (OSError, ValueError, ValidationError) as exc:
        return CapabilityBundleValidationResult(
            path=str(bundle_path),
            valid=False,
            errors=[str(exc)],
        )

    resolved_paths: list[dict[str, str]] = []
    errors: list[str] = []
    coverage, coverage_errors = _validate_coverage(bundle)
    errors.extend(coverage_errors)

    if check_paths:
        resolver = CapabilityPathResolver(
            base_dir=bundle_path.resolve().parent,
            state_dir=settings.paths.state_dir if settings is not None else None,
        )
        for ref in _iter_path_refs(bundle):
            try:
                resolved_paths.append(resolver.resolve(ref, must_exist=True).to_dict())
            except PathResolutionError as exc:
                errors.append(str(exc))

    return CapabilityBundleValidationResult(
        path=str(bundle_path),
        valid=not errors,
        errors=errors,
        bundle=CapabilityBundleSummary.from_bundle(bundle, source_path=str(bundle_path)),
        coverage=coverage,
        resolved_paths=resolved_paths,
    )


def _load_payload(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    text = path.read_text(encoding="utf-8")
    if suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(text) or {}
    elif suffix == ".json":
        payload = json.loads(text)
    else:
        raise ValueError(f"Unsupported capability bundle file type: {path.suffix}")
    if not isinstance(payload, dict):
        raise ValueError("Capability bundle payload must be a mapping")
    return payload


def _iter_path_refs(bundle: CapabilityBundle) -> list[str]:
    refs: list[str] = []
    for contribution in bundle.contributions:
        if contribution.path:
            refs.append(contribution.path)
    for prompt_pack in bundle.prompt_packs:
        refs.extend(value for value in prompt_pack.files.values() if value)
    for a2a_agent in bundle.a2a_agents:
        if a2a_agent.card_path:
            refs.append(a2a_agent.card_path)
    for eval_suite in bundle.eval_suites:
        if eval_suite.cases:
            refs.append(eval_suite.cases)
    return refs


def _validate_coverage(bundle: CapabilityBundle) -> tuple[CapabilityCoverageSummary, list[str]]:
    contribution_targets = sorted(
        f"{contribution.kind.value}:{contribution.id}"
        for contribution in bundle.contributions
        if contribution.kind.value != "eval_suite"
    )
    known_targets = set(contribution_targets)
    eval_targets: set[str] = set()
    gate_targets: set[str] = set()
    errors: list[str] = []

    for eval_suite in bundle.eval_suites:
        if eval_suite.gate_required and not eval_suite.coverage_targets:
            errors.append(
                f"eval_suites.{eval_suite.id}: gate_required suites must declare coverage_targets"
            )
        if eval_suite.gate_required and not (eval_suite.suite_id or eval_suite.cases):
            errors.append(
                f"eval_suites.{eval_suite.id}: gate_required suites must declare suite_id or cases"
            )
        for target in eval_suite.coverage_targets:
            normalized = _validate_coverage_target(
                target,
                known_targets=known_targets,
            )
            if normalized is None:
                errors.append(
                    f"eval_suites.{eval_suite.id}.coverage_targets: unknown target {target!r}"
                )
                continue
            eval_targets.add(normalized)
            if eval_suite.gate_required:
                gate_targets.add(normalized)

    quality_targets: set[str] = set()
    for target in bundle.quality.coverage_targets:
        normalized = _validate_coverage_target(
            target,
            known_targets=known_targets,
        )
        if normalized is None:
            errors.append(f"quality.coverage_targets: unknown target {target!r}")
            continue
        quality_targets.add(normalized)

    if bundle.quality.smoke_required and known_targets and not bundle.eval_suites:
        errors.append("quality.smoke_required requires at least one eval_suites entry")

    uncovered = sorted(quality_targets - eval_targets)
    if uncovered:
        errors.append(
            "quality.coverage_targets not covered by any eval suite: " + ", ".join(uncovered)
        )

    if bundle.quality.release_gate:
        if not any(eval_suite.gate_required for eval_suite in bundle.eval_suites):
            errors.append("quality.release_gate requires at least one gate_required eval suite")
        ungated = sorted(quality_targets - gate_targets)
        if ungated:
            errors.append(
                "quality.release_gate targets not covered by a gate_required eval suite: "
                + ", ".join(ungated)
            )

    return (
        CapabilityCoverageSummary(
            contribution_targets=contribution_targets,
            quality_targets=sorted(quality_targets),
            eval_targets=sorted(eval_targets),
            gate_targets=sorted(gate_targets),
            uncovered_quality_targets=uncovered,
        ),
        errors,
    )


def _validate_coverage_target(
    target: str,
    *,
    known_targets: set[str],
) -> str | None:
    value = str(target or "").strip()
    if not value or ":" not in value:
        return None
    kind, _, target_id = value.partition(":")
    normalized = f"{kind.strip()}:{target_id.strip()}"
    if not kind.strip() or not target_id.strip():
        return None
    return normalized if normalized in known_targets else None

"""Evaluator interfaces and built-in deterministic toy evaluator."""

from __future__ import annotations

import json
from typing import Any, Protocol

from brain.travel.evolution.types import FitnessResult


class Evaluator(Protocol):
    """Programmable evaluator used by Mind Evolution."""

    def evaluate(self, solution_text: str, task: dict[str, Any]) -> FitnessResult:
        """Return score, validity, and textual feedback for a candidate."""


class ToyItineraryEvaluator:
    """Deterministic evaluator for itinerary-JSON constraint satisfaction."""

    def evaluate(self, solution_text: str, task: dict[str, Any]) -> FitnessResult:
        payload, parse_error = _parse_solution_json(solution_text)
        if parse_error is not None:
            return FitnessResult(
                score=0.0,
                is_valid=False,
                feedback=f"- invalid_json: {parse_error}\n- fix: output valid JSON object with cities[] and total_days",  # noqa: E501
                details={"violations": ["invalid_json"], "constraint_count": 1},
            )

        violations: list[str] = []
        checks: list[str] = []

        cities_raw = payload.get("cities")
        if not isinstance(cities_raw, list) or not all(isinstance(v, str) for v in cities_raw):
            violations.append("schema.cities must be a list of strings")
            cities: list[str] = []
        else:
            cities = [str(v).strip() for v in cities_raw if str(v).strip()]
        checks.append("schema.cities")

        total_days_raw = payload.get("total_days")
        if not isinstance(total_days_raw, int):
            violations.append("schema.total_days must be an integer")
            total_days = 0
        else:
            total_days = int(total_days_raw)
        checks.append("schema.total_days")

        for key in (
            "required_cities",
            "forbidden_cities",
            "allowed_cities",
            "min_cities",
            "max_cities",
            "unique_cities",
            "min_total_days",
            "max_total_days",
            "exact_total_days",
        ):
            if key in task:
                _apply_named_constraint(
                    key,
                    task[key],
                    cities=cities,
                    total_days=total_days,
                    checks=checks,
                    violations=violations,
                )

        constraints = task.get("constraints", [])
        if isinstance(constraints, list):
            for idx, item in enumerate(constraints):
                if not isinstance(item, dict):
                    continue
                _apply_structured_constraint(
                    idx,
                    item,
                    cities=cities,
                    total_days=total_days,
                    checks=checks,
                    violations=violations,
                )

        constraint_count = max(1, len(checks))
        score = max(0.0, 1.0 - (len(violations) / float(constraint_count)))
        is_valid = len(violations) == 0

        if is_valid:
            feedback = "All constraints satisfied."
        else:
            lines = [f"- {item}" for item in violations]
            lines.append("- fix: revise cities[] and total_days to satisfy all constraints")
            feedback = "\n".join(lines)

        return FitnessResult(
            score=score,
            is_valid=is_valid,
            feedback=feedback,
            details={
                "violations": violations,
                "constraint_count": constraint_count,
                "parsed": payload,
            },
        )


def _parse_solution_json(solution_text: str) -> tuple[dict[str, Any], str | None]:
    text = str(solution_text or "").strip()
    if text.startswith("```"):
        parts = text.split("\n", 1)
        if len(parts) == 2:
            text = parts[1]
        text = text.rsplit("```", 1)[0].strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {}, str(exc)
    if not isinstance(data, dict):
        return {}, "top-level JSON must be an object"
    return data, None


def _apply_named_constraint(
    key: str,
    value: Any,
    *,
    cities: list[str],
    total_days: int,
    checks: list[str],
    violations: list[str],
) -> None:
    checks.append(key)
    if key == "required_cities":
        required = (
            {str(v).strip() for v in value if str(v).strip()} if isinstance(value, list) else set()
        )
        missing = sorted(city for city in required if city not in set(cities))
        if missing:
            violations.append(f"required_cities missing: {', '.join(missing)}")
        return

    if key == "forbidden_cities":
        forbidden = (
            {str(v).strip() for v in value if str(v).strip()} if isinstance(value, list) else set()
        )
        present = sorted(city for city in cities if city in forbidden)
        if present:
            violations.append(f"forbidden_cities present: {', '.join(present)}")
        return

    if key == "allowed_cities":
        allowed = (
            {str(v).strip() for v in value if str(v).strip()} if isinstance(value, list) else set()
        )
        if allowed:
            outside = sorted(city for city in cities if city not in allowed)
            if outside:
                violations.append(f"cities outside allowed_cities: {', '.join(outside)}")
        return

    if key == "min_cities":
        min_cities = int(value)
        if len(cities) < min_cities:
            violations.append(f"cities count {len(cities)} < min_cities {min_cities}")
        return

    if key == "max_cities":
        max_cities = int(value)
        if len(cities) > max_cities:
            violations.append(f"cities count {len(cities)} > max_cities {max_cities}")
        return

    if key == "unique_cities" and bool(value):
        if len(set(cities)) != len(cities):
            violations.append("cities must be unique")
        return

    if key == "min_total_days":
        min_days = int(value)
        if total_days < min_days:
            violations.append(f"total_days {total_days} < min_total_days {min_days}")
        return

    if key == "max_total_days":
        max_days = int(value)
        if total_days > max_days:
            violations.append(f"total_days {total_days} > max_total_days {max_days}")
        return

    if key == "exact_total_days":
        exact_days = int(value)
        if total_days != exact_days:
            violations.append(f"total_days {total_days} != exact_total_days {exact_days}")


def _apply_structured_constraint(
    idx: int,
    constraint: dict[str, Any],
    *,
    cities: list[str],
    total_days: int,
    checks: list[str],
    violations: list[str],
) -> None:
    kind = str(constraint.get("type") or constraint.get("kind") or "").strip().lower()
    checks.append(f"constraints[{idx}]::{kind or 'unknown'}")
    if not kind:
        violations.append(f"constraint[{idx}] missing type")
        return

    if kind in {"required_city", "must_include_city"}:
        city = str(constraint.get("city", "")).strip()
        if city and city not in set(cities):
            violations.append(f"constraint[{idx}] requires city {city}")
        return

    if kind in {"forbidden_city", "must_exclude_city"}:
        city = str(constraint.get("city", "")).strip()
        if city and city in set(cities):
            violations.append(f"constraint[{idx}] forbids city {city}")
        return

    if kind == "min_total_days":
        minimum = int(constraint.get("value", 0) or 0)
        if total_days < minimum:
            violations.append(f"constraint[{idx}] total_days {total_days} < {minimum}")
        return

    if kind == "max_total_days":
        maximum = int(constraint.get("value", 0) or 0)
        if total_days > maximum:
            violations.append(f"constraint[{idx}] total_days {total_days} > {maximum}")
        return

    if kind == "exact_total_days":
        exact = int(constraint.get("value", 0) or 0)
        if total_days != exact:
            violations.append(f"constraint[{idx}] total_days {total_days} != {exact}")
        return

    if kind == "max_cities":
        max_cities = int(constraint.get("value", 0) or 0)
        if len(cities) > max_cities:
            violations.append(f"constraint[{idx}] city_count {len(cities)} > {max_cities}")
        return

    if kind == "min_cities":
        min_cities = int(constraint.get("value", 0) or 0)
        if len(cities) < min_cities:
            violations.append(f"constraint[{idx}] city_count {len(cities)} < {min_cities}")
        return

    if kind == "unique_cities":
        if len(set(cities)) != len(cities):
            violations.append(f"constraint[{idx}] cities must be unique")
        return

    violations.append(f"constraint[{idx}] unknown type {kind}")

"""Evaluate expected process evidence on runtime traces."""

from __future__ import annotations

from typing import Any


def evaluate_process_contracts(
    *,
    trace: dict[str, Any] | None,
    events: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
) -> dict[str, Any]:
    """Score explicit process contracts attached to a decision trace."""

    contracts = _trace_contracts(trace)
    if not contracts:
        return {
            "status": "not_configured",
            "score": None,
            "contracts": [],
            "failures": [],
            "failed_contract_ids": [],
            "observed": {},
        }

    observed = _observed(trace=trace or {}, events=events, tool_calls=tool_calls)
    contract_results = [
        _evaluate_contract(contract=contract, index=index, observed=observed)
        for index, contract in enumerate(contracts, start=1)
    ]
    checks = [check for result in contract_results for check in result["checks"]]
    passed = sum(1 for check in checks if check["passed"])
    total = len(checks)
    score = (passed / total) if total else 1.0
    failures = [check for check in checks if not check["passed"]]
    failed_contract_ids = [
        result["contract_id"] for result in contract_results if result["status"] == "failed"
    ]
    return {
        "status": "failed" if failures else "passed",
        "score": round(score, 4),
        "contracts": contract_results,
        "failures": failures,
        "failed_contract_ids": failed_contract_ids,
        "observed": {
            "tools": sorted(observed["tools"]),
            "events": sorted(observed["events"]),
            "decisions": sorted(observed["decisions"]),
            "evidence": sorted(observed["evidence"]),
            "sequence": observed["sequence"],
        },
    }


def _trace_contracts(trace: dict[str, Any] | None) -> list[dict[str, Any]]:
    metadata = trace.get("metadata") if isinstance(trace, dict) else {}
    if not isinstance(metadata, dict):
        return []
    raw = metadata.get("process_contracts")
    if raw is None:
        raw = metadata.get("process_contract")
    if raw is None:
        return []
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def _evaluate_contract(
    *,
    contract: dict[str, Any],
    index: int,
    observed: dict[str, Any],
) -> dict[str, Any]:
    contract_id = str(contract.get("id") or contract.get("contract_id") or f"contract_{index}")
    checks: list[dict[str, Any]] = []
    requirements = contract.get("requires") if isinstance(contract.get("requires"), dict) else {}

    checks.extend(
        _presence_checks(
            contract_id=contract_id,
            kind="tool",
            expected=_list_values(
                contract.get("required_tools"),
                requirements.get("tools"),
            ),
            observed=observed["tools"],
        )
    )
    checks.extend(
        _presence_checks(
            contract_id=contract_id,
            kind="event",
            expected=_list_values(
                contract.get("required_events"),
                requirements.get("events"),
            ),
            observed=observed["events"],
        )
    )
    checks.extend(
        _presence_checks(
            contract_id=contract_id,
            kind="decision",
            expected=_list_values(
                contract.get("required_decisions"),
                requirements.get("decisions"),
            ),
            observed=observed["decisions"],
        )
    )
    checks.extend(
        _presence_checks(
            contract_id=contract_id,
            kind="evidence",
            expected=_list_values(
                contract.get("required_evidence"),
                requirements.get("evidence"),
            ),
            observed=observed["evidence"],
        )
    )
    checks.extend(
        _absence_checks(
            contract_id=contract_id,
            kind="tool",
            expected=_list_values(
                contract.get("forbidden_tools"),
                contract.get("disallowed_tools"),
            ),
            observed=observed["tools"],
        )
    )

    sequence = _list_values(
        contract.get("required_sequence"),
        requirements.get("sequence"),
    )
    if sequence:
        checks.append(
            {
                "contract_id": contract_id,
                "kind": "sequence",
                "expected": sequence,
                "observed": observed["sequence"],
                "passed": _sequence_present(sequence, observed["sequence"]),
            }
        )

    return {
        "contract_id": contract_id,
        "status": "failed" if any(not check["passed"] for check in checks) else "passed",
        "checks": checks,
    }


def _presence_checks(
    *,
    contract_id: str,
    kind: str,
    expected: list[str],
    observed: set[str],
) -> list[dict[str, Any]]:
    return [
        {
            "contract_id": contract_id,
            "kind": kind,
            "expected": expected_item,
            "observed": sorted(observed),
            "passed": _contains_token(observed, expected_item, kind=kind),
        }
        for expected_item in expected
    ]


def _absence_checks(
    *,
    contract_id: str,
    kind: str,
    expected: list[str],
    observed: set[str],
) -> list[dict[str, Any]]:
    return [
        {
            "contract_id": contract_id,
            "kind": f"forbidden_{kind}",
            "expected": expected_item,
            "observed": sorted(observed),
            "passed": not _contains_token(observed, expected_item, kind=kind),
        }
        for expected_item in expected
    ]


def _observed(
    *,
    trace: dict[str, Any],
    events: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
) -> dict[str, Any]:
    tools: set[str] = set()
    event_names: set[str] = set()
    decisions: set[str] = set()
    evidence: set[str] = set()
    sequence: list[str] = []

    for item in trace.get("tool_calls") or []:
        if isinstance(item, dict):
            tool_name = _normalize(item.get("tool_name") or item.get("name") or item.get("tool"))
            if tool_name:
                tools.add(tool_name)
                sequence.append(f"tool:{tool_name}")
    for item in tool_calls:
        tool_name = _normalize(item.get("tool_name") or item.get("name") or item.get("tool"))
        if tool_name:
            tools.add(tool_name)
            sequence.append(f"tool:{tool_name}")

    ordered_events = sorted(
        events,
        key=lambda item: (
            str(item.get("ts") or ""),
            int(item.get("id") or 0),
        ),
    )
    for item in ordered_events:
        event_name = str(item.get("event_type") or "").strip()
        if not event_name:
            continue
        normalized = _normalize(event_name)
        event_names.add(normalized)
        sequence.append(f"event:{normalized}")

    for item in trace.get("decision_log") or []:
        if not isinstance(item, dict):
            continue
        decision_name = _first_text(
            item,
            "decision",
            "decision_type",
            "event_type",
            "step_id",
            "action",
            "name",
            "type",
        )
        if decision_name:
            normalized = _normalize(decision_name)
            decisions.add(normalized)
            sequence.append(f"decision:{normalized}")

    for item in trace.get("step_results") or []:
        if not isinstance(item, dict):
            continue
        step_id = str(item.get("step_id") or "").strip()
        if step_id:
            sequence.append(f"step:{_normalize(step_id)}")

    evidence_rows = list(trace.get("evidence_manifest") or [])
    manifests = trace.get("manifests") if isinstance(trace.get("manifests"), dict) else {}
    evidence_rows.extend(manifests.get("evidence_manifest") or [])
    for item in evidence_rows:
        if not isinstance(item, dict):
            continue
        for key in ("id", "source_id", "chunk_id", "kind", "type", "name", "title"):
            label = _normalize(item.get(key))
            if not label:
                continue
            evidence.add(label)
            evidence.add(f"{_evidence_key_label(key)}:{label}")

    return {
        "tools": tools,
        "events": event_names,
        "decisions": decisions,
        "evidence": evidence,
        "sequence": sequence,
    }


def _contains_token(observed: set[str], expected: str, *, kind: str) -> bool:
    wanted = _normalize(expected)
    if not wanted:
        return False
    if wanted.startswith(f"{kind}:"):
        wanted = wanted.split(":", 1)[1]
    return wanted in observed


def _sequence_present(expected: list[str], observed: list[str]) -> bool:
    cursor = 0
    for wanted in expected:
        normalized = _normalize(wanted)
        if not normalized:
            continue
        match_index = next(
            (
                index
                for index in range(cursor, len(observed))
                if _sequence_token_matches(observed[index], normalized)
            ),
            None,
        )
        if match_index is None:
            return False
        cursor = match_index + 1
    return True


def _sequence_token_matches(observed: str, expected: str) -> bool:
    if observed == expected:
        return True
    return ":" not in expected and observed.endswith(f":{expected}")


def _list_values(*values: Any) -> list[str]:
    out: list[str] = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip():
                out.append(value.strip())
            continue
        if isinstance(value, list):
            out.extend(str(item).strip() for item in value if str(item).strip())
    return list(dict.fromkeys(out))


def _first_text(item: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def _evidence_key_label(key: str) -> str:
    return {
        "source_id": "source",
        "chunk_id": "chunk",
    }.get(key, key)


def _normalize(value: Any) -> str:
    return str(value or "").strip().lower()

"""Tests for brain.runtime.triggers — TriggerSpec, registry, build plans."""

from __future__ import annotations

import pytest

from brain.runtime.triggers import (
    BuildArtifact,
    BuildPlan,
    BuildTarget,
    TriggerKind,
    TriggerRegistry,
    TriggerSpec,
    TriggerValidationError,
    build_plan,
)


# ---------------------------------------------------------------------------
# TriggerSpec validation
# ---------------------------------------------------------------------------


def test_schedule_requires_cron() -> None:
    with pytest.raises(TriggerValidationError):
        TriggerSpec(kind=TriggerKind.SCHEDULE, name="nightly", config={})


def test_schedule_with_cron_validates() -> None:
    spec = TriggerSpec(
        kind=TriggerKind.SCHEDULE,
        name="nightly",
        config={"cron": "0 2 * * *"},
    )
    assert spec.kind is TriggerKind.SCHEDULE
    assert spec.config["cron"] == "0 2 * * *"


def test_webhook_requires_path() -> None:
    with pytest.raises(TriggerValidationError):
        TriggerSpec(kind=TriggerKind.WEBHOOK, name="alerts", config={})


def test_cli_requires_command() -> None:
    with pytest.raises(TriggerValidationError):
        TriggerSpec(kind=TriggerKind.CLI, name="run", config={})


def test_github_event_requires_event() -> None:
    with pytest.raises(TriggerValidationError):
        TriggerSpec(kind=TriggerKind.GITHUB_EVENT, name="pr", config={})


def test_inbound_requires_channel() -> None:
    with pytest.raises(TriggerValidationError):
        TriggerSpec(kind=TriggerKind.INBOUND, name="ingest", config={})


def test_manual_needs_no_config() -> None:
    spec = TriggerSpec(kind=TriggerKind.MANUAL, name="adhoc")
    assert spec.config == {}


def test_empty_name_rejected() -> None:
    with pytest.raises(TriggerValidationError):
        TriggerSpec(kind=TriggerKind.MANUAL, name="")


def test_empty_required_value_rejected() -> None:
    with pytest.raises(TriggerValidationError):
        TriggerSpec(kind=TriggerKind.SCHEDULE, name="n", config={"cron": ""})


def test_to_dict_round_trip() -> None:
    spec = TriggerSpec(
        kind=TriggerKind.WEBHOOK,
        name="alert",
        config={"path": "/inbound/alert"},
        description="Triage alerts",
    )
    d = spec.to_dict()
    assert d["kind"] == "webhook"
    assert d["name"] == "alert"
    assert d["config"] == {"path": "/inbound/alert"}
    assert d["enabled"] is True


# ---------------------------------------------------------------------------
# TriggerRegistry
# ---------------------------------------------------------------------------


def _schedule(name: str, cron: str = "0 0 * * *", *, enabled: bool = True) -> TriggerSpec:
    return TriggerSpec(
        kind=TriggerKind.SCHEDULE,
        name=name,
        config={"cron": cron},
        enabled=enabled,
    )


def _webhook(name: str, path: str = "/x") -> TriggerSpec:
    return TriggerSpec(kind=TriggerKind.WEBHOOK, name=name, config={"path": path})


def test_registry_initial_specs_added() -> None:
    reg = TriggerRegistry(_schedule("a"), _webhook("b"))
    assert len(reg) == 2


def test_registry_get_and_all() -> None:
    reg = TriggerRegistry(_schedule("a"))
    assert reg.get("a") is not None
    assert reg.get("missing") is None
    assert len(reg.all()) == 1


def test_registry_duplicate_name_rejected() -> None:
    reg = TriggerRegistry(_schedule("a"))
    with pytest.raises(TriggerValidationError):
        reg.add(_schedule("a", cron="0 1 * * *"))


def test_registry_remove() -> None:
    reg = TriggerRegistry(_schedule("a"))
    reg.remove("a")
    assert reg.get("a") is None
    # Idempotent: removing a missing name is a no-op.
    reg.remove("a")


def test_registry_active_excludes_disabled() -> None:
    reg = TriggerRegistry(
        _schedule("a"),
        _schedule("b", enabled=False),
    )
    active_names = {spec.name for spec in reg.active()}
    assert active_names == {"a"}
    all_names = {spec.name for spec in reg.all()}
    assert all_names == {"a", "b"}


def test_registry_by_kind_filters_correctly() -> None:
    reg = TriggerRegistry(_schedule("a"), _webhook("b"))
    schedules = reg.by_kind(TriggerKind.SCHEDULE)
    assert [s.name for s in schedules] == ["a"]
    webhooks = reg.by_kind(TriggerKind.WEBHOOK)
    assert [s.name for s in webhooks] == ["b"]


def test_registry_iteration() -> None:
    reg = TriggerRegistry(_schedule("a"), _webhook("b"))
    names = [spec.name for spec in reg]
    assert names == ["a", "b"]


# ---------------------------------------------------------------------------
# build_plan — local target
# ---------------------------------------------------------------------------


def test_build_plan_local_emits_cron_and_cli_artifacts() -> None:
    reg = TriggerRegistry(
        _schedule("nightly", cron="0 2 * * *"),
        TriggerSpec(
            kind=TriggerKind.CLI,
            name="weekly",
            config={"command": "sb routines run weekly"},
        ),
    )
    plan = build_plan(reg, BuildTarget.LOCAL)
    assert plan.target is BuildTarget.LOCAL
    assert {a.kind for a in plan.artifacts} == {"cron_entry", "cli_entry"}
    assert plan.skipped == []


def test_build_plan_local_skips_unsupported_webhook() -> None:
    reg = TriggerRegistry(
        _schedule("nightly"),
        _webhook("alert", path="/x"),
    )
    plan = build_plan(reg, BuildTarget.LOCAL)
    skipped_names = {name for name, _ in plan.skipped}
    assert skipped_names == {"alert"}
    artifact_names = {a.name for a in plan.artifacts}
    assert artifact_names == {"nightly"}


def test_build_plan_skips_disabled() -> None:
    reg = TriggerRegistry(_schedule("a"), _schedule("b", enabled=False))
    plan = build_plan(reg, BuildTarget.LOCAL)
    skipped = dict(plan.skipped)
    assert skipped["b"] == "disabled"
    artifact_names = {a.name for a in plan.artifacts}
    assert artifact_names == {"a"}


# ---------------------------------------------------------------------------
# build_plan — github_action target
# ---------------------------------------------------------------------------


def test_build_plan_github_action_supports_schedule_and_event() -> None:
    reg = TriggerRegistry(
        _schedule("nightly", cron="0 2 * * *"),
        TriggerSpec(
            kind=TriggerKind.GITHUB_EVENT,
            name="pr_opened",
            config={"event": "pull_request", "action": "opened"},
        ),
    )
    plan = build_plan(reg, BuildTarget.GITHUB_ACTION)
    kinds = {a.kind for a in plan.artifacts}
    assert kinds == {"workflow_schedule", "workflow_event"}
    pr_artifact = next(a for a in plan.artifacts if a.name == "pr_opened")
    assert pr_artifact.payload["event"] == "pull_request"
    assert pr_artifact.payload["action"] == "opened"


def test_build_plan_github_action_skips_webhook() -> None:
    reg = TriggerRegistry(_webhook("x", path="/y"))
    plan = build_plan(reg, BuildTarget.GITHUB_ACTION)
    assert plan.is_empty()
    assert plan.skipped[0][0] == "x"


# ---------------------------------------------------------------------------
# build_plan — docker / serverless targets
# ---------------------------------------------------------------------------


def test_build_plan_docker_supports_schedule_webhook_cli() -> None:
    reg = TriggerRegistry(
        _schedule("nightly"),
        _webhook("alert", path="/inbound/alert"),
        TriggerSpec(kind=TriggerKind.CLI, name="run", config={"command": "sb run"}),
    )
    plan = build_plan(reg, BuildTarget.DOCKER)
    kinds = {a.kind for a in plan.artifacts}
    assert kinds == {"cron_entry", "http_route", "cli_entry"}


def test_build_plan_serverless_only_takes_webhook_and_schedule() -> None:
    reg = TriggerRegistry(
        _schedule("nightly"),
        _webhook("alert"),
        TriggerSpec(kind=TriggerKind.CLI, name="run", config={"command": "x"}),
    )
    plan = build_plan(reg, BuildTarget.SERVERLESS)
    artifact_names = {a.name for a in plan.artifacts}
    assert artifact_names == {"nightly", "alert"}
    skipped_names = {name for name, _ in plan.skipped}
    assert "run" in skipped_names


# ---------------------------------------------------------------------------
# build_plan — accepts list as well as registry
# ---------------------------------------------------------------------------


def test_build_plan_accepts_list_input() -> None:
    plan = build_plan([_schedule("a")], BuildTarget.LOCAL)
    assert len(plan.artifacts) == 1


def test_build_plan_includes_runtime_hints() -> None:
    plan = build_plan(
        [_schedule("a")],
        BuildTarget.DOCKER,
        runtime_hints={"image": "python:3.12-slim", "memory_mb": 512},
    )
    assert plan.runtime_hints == {"image": "python:3.12-slim", "memory_mb": 512}


def test_build_plan_to_dict_serialises() -> None:
    plan = build_plan([_schedule("a", cron="*/5 * * * *")], BuildTarget.LOCAL)
    d = plan.to_dict()
    assert d["target"] == "local"
    assert len(d["artifacts"]) == 1
    artifact = d["artifacts"][0]
    assert artifact["kind"] == "cron_entry"
    assert artifact["payload"]["cron"] == "*/5 * * * *"


def test_build_plan_artifact_payload_carries_description() -> None:
    spec = TriggerSpec(
        kind=TriggerKind.WEBHOOK,
        name="alert",
        config={"path": "/x"},
        description="Process inbound alerts",
    )
    plan = build_plan([spec], BuildTarget.DOCKER)
    assert plan.artifacts[0].payload["description"] == "Process inbound alerts"


def test_build_artifact_is_frozen() -> None:
    artifact = BuildArtifact(kind="cron_entry", name="x", payload={"cron": "0 0 * * *"})
    with pytest.raises(Exception):
        artifact.kind = "other"  # type: ignore[misc]


def test_build_plan_is_empty_when_no_supported_triggers() -> None:
    plan = build_plan([_webhook("only-webhook")], BuildTarget.GITHUB_ACTION)
    assert plan.is_empty() is True
    assert isinstance(plan, BuildPlan)

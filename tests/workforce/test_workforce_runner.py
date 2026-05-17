from __future__ import annotations

import json

from brain.background_sessions.automations import BackgroundSessionAutomationRunner
from brain.background_sessions.models import BackgroundSessionRecord
from brain.background_sessions.store import BackgroundSessionStore
from brain.config import get_settings
from brain.projects.store import ProjectStore
from brain.projects.workspace import compile_project_workspace_context
from brain.serve.services import build_services
from brain.workforce import WorkforceRegistry, WorkforceRunner, WorkforceStore
from brain.workforce.models import parse_workforce_payload


def test_workforce_dry_run_generates_project_artifacts_and_context(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    store = ProjectStore(services.settings.paths.db_path)
    project = store.create_project(
        "Alpha",
        description="Launch the workforce proof slice.",
        goals=["Ship portfolio scouts"],
    )
    registry = WorkforceRegistry(settings=services.settings)
    row = registry.get_workforce("portfolio_scouts")
    assert row is not None

    result = WorkforceRunner(services=services).run(
        spec=row.spec,
        project_ids=[project.project_id],
        dry_run=True,
        detach=False,
    )

    assert result["status"] == "dry_run"
    assert result["dashboard_uri"]
    assert result["role_previews"]
    first_request = result["role_previews"][0]["session_request"]
    assert first_request["tool_sets"]
    assert "Role SOPs:" in first_request["goal"]
    knowledge = store.list_knowledge_sources(project.project_id)
    assert {source["metadata"]["artifact"] for source in knowledge} >= {
        "evergreen",
        "task_registry",
        "flow",
    }
    compiled = compile_project_workspace_context(
        get_settings(),
        project.project_id,
        query="workforce continuity",
    )
    assert "Launch the workforce proof slice." in compiled.text
    assert "portfolio_scouts" in compiled.text


def test_workforce_dry_run_includes_role_work_packages_and_dependency_waves(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    spec = parse_workforce_payload(
        {
            "id": "handoff_team",
            "version": "1.0.0",
            "title": "Handoff Team",
            "roles": [
                {
                    "id": "researcher",
                    "goal": "Research the release risk.",
                    "ownership_scope": ["topic:release-risk"],
                    "expected_outputs": ["Risk findings with sources."],
                    "produces_artifacts": ["risk-notes"],
                    "metadata": {
                        "durable_agent_contract": {
                            "trigger": "manual test run",
                            "output_artifact": "risk-notes",
                        }
                    },
                },
                {
                    "id": "reviewer",
                    "goal": "Review the research handoff.",
                    "depends_on": ["researcher"],
                    "ownership_scope": ["topic:release-review"],
                    "acceptance_criteria": ["Reviewer cites the researcher handoff."],
                    "consumes_artifacts": ["risk-notes"],
                },
            ],
        }
    )

    result = WorkforceRunner(services=services).run(spec=spec, dry_run=True, detach=False)

    assert result["status"] == "dry_run"
    assert result["metadata"]["role_dependency_waves"] == [["researcher"], ["reviewer"]]
    previews = {row["role_id"]: row for row in result["role_previews"]}
    assert previews["researcher"]["work_package"]["ownership_scope"] == ["topic:release-risk"]
    assert (
        previews["researcher"]["work_package"]["role_metadata"]["durable_agent_contract"]["trigger"]
        == "manual test run"
    )
    assert "role_metadata:" in previews["researcher"]["session_request"]["goal"]
    assert "durable_agent_contract:" in previews["researcher"]["session_request"]["goal"]
    assert "trigger: manual test run" in previews["researcher"]["session_request"]["goal"]
    assert previews["reviewer"]["work_package"]["depends_on"] == ["researcher"]
    assert "Work package:" in previews["reviewer"]["session_request"]["goal"]
    assert "Prerequisite handoffs:" in previews["reviewer"]["session_request"]["goal"]


def test_workforce_sync_run_passes_prerequisite_handoffs(monkeypatch, test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    requests = {}

    def fake_start_background_session(*, services, request, schedule):  # noqa: ANN001
        _ = (services, schedule)
        requests[request.session_id] = request
        return BackgroundSessionRecord(
            session_id=request.session_id,
            engine=request.engine,
            runner_kind=request.runner_kind,
            status="queued",
            title=request.title,
            goal=request.goal,
            provider=request.provider,
            model=request.model or "",
            web_mode=request.web_mode,
            top_k=request.top_k,
        )

    def fake_run_background_session_once(session_id, *, services):  # noqa: ANN001
        _ = services
        request = requests[session_id]
        role_id = request.metadata["workforce_role_id"]
        if role_id == "researcher":
            output = json.dumps(
                {
                    "findings": [
                        {
                            "summary": "researcher completed",
                            "verification_status": "verified",
                        }
                    ],
                    "draft": "x" * 5000 + "FULL_DRAFT_SENTINEL",
                }
            )
        else:
            output = json.dumps(
                {
                    "findings": [
                        {
                            "summary": f"{role_id} completed",
                            "verification_status": "verified",
                        }
                    ]
                }
            )
        return BackgroundSessionRecord(
            session_id=session_id,
            engine=request.engine,
            runner_kind=request.runner_kind,
            status="completed",
            title=request.title,
            goal=request.goal,
            provider=request.provider,
            model=request.model or "",
            web_mode=request.web_mode,
            top_k=request.top_k,
            last_output=output,
        )

    monkeypatch.setattr(
        "brain.workforce.runner.start_background_session",
        fake_start_background_session,
    )
    monkeypatch.setattr(
        "brain.workforce.continuation.start_background_session",
        fake_start_background_session,
    )
    monkeypatch.setattr(
        "brain.workforce.runner.run_background_session_once",
        fake_run_background_session_once,
    )
    monkeypatch.setattr(
        "brain.workforce.continuation.run_background_session_once",
        fake_run_background_session_once,
    )
    spec = parse_workforce_payload(
        {
            "id": "sync_handoff_team",
            "version": "1.0.0",
            "title": "Sync Handoff Team",
            "roles": [
                {
                    "id": "researcher",
                    "goal": "Research the release risk.",
                    "expected_outputs": ["Risk findings."],
                    "produces_artifacts": ["risk-notes"],
                },
                {
                    "id": "reviewer",
                    "goal": "Review the research handoff.",
                    "depends_on": ["researcher"],
                    "acceptance_criteria": ["Reviewer cites the researcher handoff."],
                    "consumes_artifacts": ["risk-notes"],
                },
            ],
        }
    )

    result = WorkforceRunner(services=services).run(spec=spec, dry_run=False, detach=False)

    assert result["status"] == "completed"
    role_runs = {row["role_id"]: row for row in result["role_runs"]}
    reviewer_meta = role_runs["reviewer"]["metadata"]
    assert reviewer_meta["prerequisite_handoffs"][0]["role_id"] == "researcher"
    assert (
        reviewer_meta["prerequisite_handoffs"][0]["normalized_result"]["findings"][0]["summary"]
        == "researcher completed"
    )
    reviewer_request = requests[role_runs["reviewer"]["session_id"]]
    assert "researcher: completed" in reviewer_request.goal
    assert "FULL_DRAFT_SENTINEL" in reviewer_request.goal
    researcher_meta = role_runs["researcher"]["metadata"]
    assert "FULL_DRAFT_SENTINEL" in researcher_meta["handoff"]["output_text"]
    assert researcher_meta["last_output_artifact_uri"].endswith("researcher-output.md")
    assert result["metadata"]["role_handoffs"]["reviewer"]["role_id"] == "reviewer"


def test_workforce_continue_run_launches_ready_dependency_wave(monkeypatch, test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    session_store = BackgroundSessionStore(services.settings.paths.db_path)
    requests = {}

    def fake_start_background_session(*, services, request, schedule):  # noqa: ANN001
        _ = (services, schedule)
        requests[request.session_id] = request
        return session_store.create(
            BackgroundSessionRecord(
                session_id=request.session_id,
                engine=request.engine,
                runner_kind=request.runner_kind,
                status="queued",
                title=request.title,
                goal=request.goal,
                provider=request.provider,
                model=request.model or "",
                web_mode=request.web_mode,
                top_k=request.top_k,
                metadata=request.metadata,
            )
        )

    def fake_run_background_session_once(session_id, *, services):  # noqa: ANN001
        _ = services
        request = requests[session_id]
        role_id = request.metadata["workforce_role_id"]
        return session_store.update(
            session_id,
            status="completed",
            last_output=(
                '{"findings":[{"summary":"'
                + role_id
                + ' completed","verification_status":"verified"}]}'
            ),
        )

    monkeypatch.setattr(
        "brain.workforce.runner.start_background_session",
        fake_start_background_session,
    )
    monkeypatch.setattr(
        "brain.workforce.continuation.start_background_session",
        fake_start_background_session,
    )
    monkeypatch.setattr(
        "brain.workforce.runner.run_background_session_once",
        fake_run_background_session_once,
    )
    monkeypatch.setattr(
        "brain.workforce.continuation.run_background_session_once",
        fake_run_background_session_once,
    )
    spec = parse_workforce_payload(
        {
            "id": "continued_handoff_team",
            "version": "1.0.0",
            "title": "Continued Handoff Team",
            "roles": [
                {
                    "id": "researcher",
                    "goal": "Research the release risk.",
                    "expected_outputs": ["Risk findings."],
                    "produces_artifacts": ["risk-notes"],
                },
                {
                    "id": "reviewer",
                    "goal": "Review the research handoff.",
                    "depends_on": ["researcher"],
                    "acceptance_criteria": ["Reviewer cites the researcher handoff."],
                    "consumes_artifacts": ["risk-notes"],
                },
            ],
        }
    )
    runner = WorkforceRunner(services=services)

    first = runner.run(spec=spec, dry_run=False, detach=True)

    assert first["status"] == "running"
    assert first["metadata"]["pending_role_ids"] == ["reviewer"]
    assert [row["role_id"] for row in first["role_runs"]] == ["researcher"]
    researcher_session_id = first["role_runs"][0]["session_id"]
    researcher_output = json.dumps(
        {
            "findings": [
                {
                    "summary": "researcher completed",
                    "verification_status": "verified",
                }
            ],
            "draft": "x" * 5000 + "CONTINUED_DRAFT_SENTINEL",
        }
    )
    session_store.update(
        researcher_session_id,
        status="completed",
        last_output=researcher_output,
    )

    continued = runner.continue_run(run_id=first["run_id"], spec=spec, detach=False)

    assert continued["status"] == "completed"
    role_runs = {row["role_id"]: row for row in continued["role_runs"]}
    assert set(role_runs) == {"researcher", "reviewer"}
    reviewer_meta = role_runs["reviewer"]["metadata"]
    assert reviewer_meta["prerequisite_handoffs"][0]["role_id"] == "researcher"
    assert (
        reviewer_meta["prerequisite_handoffs"][0]["normalized_result"]["findings"][0]["summary"]
        == "researcher completed"
    )
    reviewer_request = requests[role_runs["reviewer"]["session_id"]]
    assert "researcher: completed" in reviewer_request.goal
    assert "CONTINUED_DRAFT_SENTINEL" in reviewer_request.goal
    assert (
        "CONTINUED_DRAFT_SENTINEL" in role_runs["researcher"]["metadata"]["handoff"]["output_text"]
    )
    assert role_runs["researcher"]["artifact_uri"].endswith("researcher-output.md")
    assert "pending_role_ids" not in continued["metadata"]
    assert continued["metadata"]["role_handoffs"]["reviewer"]["role_id"] == "reviewer"


def test_all_builtin_workforces_dry_run_offline(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    store = ProjectStore(services.settings.paths.db_path)
    project = store.create_project("Bravo", description="Shared offline fixture project.")
    registry = WorkforceRegistry(settings=services.settings)
    runner = WorkforceRunner(services=services)

    for row in registry.list_workforces():
        result = runner.run(
            spec=row.spec,
            project_ids=[project.project_id],
            dry_run=True,
            detach=False,
        )
        assert result["status"] == "dry_run", row.spec.id
        assert result["role_previews"], row.spec.id


def test_workforce_lesson_review_and_promotion(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = WorkforceStore(settings.paths.db_path)
    lesson = store.create_lesson(
        workforce_id="portfolio_scouts",
        title="Keep review gates explicit",
        body="External side effects should stay behind approvals.",
    )
    services = build_services(enforce_approvals=True)
    runner = WorkforceRunner(services=services)

    reviewed = runner.review_lesson(lesson.lesson_id)
    promoted = runner.promote_lesson(lesson.lesson_id)

    assert reviewed["status"] == "reviewed"
    assert promoted["status"] == "promoted"
    assert promoted["promoted_at"]


def test_workforce_proposal_lifecycle(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    runner = WorkforceRunner(services=services)
    proposal = runner.store.create_proposal(
        workforce_id="portfolio_scouts",
        title="Review risk",
        kind="risk",
        body="Review before action.",
    )

    reviewed = runner.review_proposal(proposal.proposal_id)
    rejected = runner.reject_proposal(proposal.proposal_id)

    assert reviewed["status"] == "reviewed"
    assert rejected["status"] == "rejected"


def test_workforce_deployed_automation_runs_workforce(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    registry = WorkforceRegistry(settings=services.settings)
    row = registry.get_workforce("portfolio_scouts")
    assert row is not None

    deployed = WorkforceRunner(services=services).deploy(spec=row.spec)
    automation_id = deployed["automation"]["automation_id"]
    preview = BackgroundSessionAutomationRunner(services=services).preview_run(automation_id)
    result = BackgroundSessionAutomationRunner(services=services).run(
        automation_id,
        detach=False,
    )

    assert preview["workforce_preview"]["workforce_id"] == "portfolio_scouts"
    assert result["workforce_run"]["status"] == "completed"
    assert len(result["workforce_run"]["role_runs"]) == 4
    assert result["workforce_run"]["metadata"]["proposal_count"] == 4
    assert WorkforceRunner(services=services).dashboard(workforce_id="portfolio_scouts")[
        "proposals"
    ]
    assert result["automation"]["metadata"]["managed_by"] == "workforce"
    assert result["automation"]["last_session_id"]

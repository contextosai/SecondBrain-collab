"""Tests for SOTA projects toolset additions (burndown, risk, deps, timeline, summary)."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest


def _make_registry(tmp_path):
    """Create a registry mock with ProjectStore-compatible settings."""
    mock = MagicMock()
    mock.settings.paths.db_path = tmp_path / "test.db"
    mock.settings.paths.vault = tmp_path / "vault"
    mock.tools = {}
    mock._write_tools = set()
    (tmp_path / "vault" / "05_reports").mkdir(parents=True, exist_ok=True)
    return mock


def _make_project(
    name="Test Project", milestones=None, deadline=None, priority="medium", status="active"
):
    """Create a mock project object."""
    p = MagicMock()
    p.name = name
    p.project_id = "proj_001"
    p.status = status
    p.priority = priority
    p.deadline = deadline
    p.created_at = "2026-01-01T00:00:00"
    p.updated_at = datetime.now().isoformat()
    p.milestones = milestones or []
    p.to_dict.return_value = {"project_id": "proj_001", "name": name}
    return p


def _make_milestone(title, status="pending", due_date=None, completed_at=None):
    m = MagicMock()
    m.title = title
    m.status = status
    m.due_date = due_date
    m.completed_at = completed_at
    m.updated_at = completed_at
    m.milestone_id = f"ms_{title}"
    return m


# ---------------------------------------------------------------------------
# project_burndown
# ---------------------------------------------------------------------------


class TestProjectBurndown:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.projects import _project_burndown

        return _project_burndown(registry, kwargs)

    def test_basic(self, tmp_path):
        reg = _make_registry(tmp_path)
        milestones = [
            _make_milestone("M1", status="completed", completed_at=datetime.now().isoformat()),
            _make_milestone("M2", status="pending"),
            _make_milestone("M3", status="pending"),
        ]
        reg._project_store = MagicMock()
        project = _make_project(milestones=milestones)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: project),
            )
            result = self._call(reg, project_id="proj_001")
        assert result["total_milestones"] == 3
        assert result["completed"] == 1
        assert result["remaining"] == 2

    def test_not_found(self, tmp_path):
        reg = _make_registry(tmp_path)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: None),
            )
            result = self._call(reg, project_id="nope")
        assert "error" in result


# ---------------------------------------------------------------------------
# project_risk_score
# ---------------------------------------------------------------------------


class TestProjectRiskScore:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.projects import _project_risk_score

        return _project_risk_score(registry, kwargs)

    def test_low_risk(self, tmp_path):
        reg = _make_registry(tmp_path)
        milestones = [
            _make_milestone("M1", status="completed"),
            _make_milestone("M2", status="completed"),
        ]
        future = (datetime.now() + timedelta(days=90)).strftime("%Y-%m-%d")
        project = _make_project(milestones=milestones, deadline=future, priority="low")
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: project),
            )
            result = self._call(reg, project_id="proj_001")
        assert result["risk_level"] in ("low", "medium")

    def test_high_risk_overdue(self, tmp_path):
        reg = _make_registry(tmp_path)
        past = (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d")
        project = _make_project(milestones=[], deadline=past, priority="critical")
        project.updated_at = (datetime.now() - timedelta(days=60)).isoformat()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: project),
            )
            result = self._call(reg, project_id="proj_001")
        assert result["risk_score"] >= 50

    def test_range(self, tmp_path):
        reg = _make_registry(tmp_path)
        project = _make_project()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: project),
            )
            result = self._call(reg, project_id="proj_001")
        assert 0 <= result["risk_score"] <= 100


# ---------------------------------------------------------------------------
# project_context_audit
# ---------------------------------------------------------------------------


def test_project_context_audit_tool_is_registered_read_only(tmp_path):
    from brain.agent.toolsets.projects import register_project_tools

    reg = _make_registry(tmp_path)
    register_project_tools(reg)

    assert "project_context_audit" in reg.tools
    assert "project_context_audit" not in reg._write_tools


def test_project_context_audit_tool_delegates_to_shared_audit(tmp_path):
    from brain.agent.toolsets.projects import _project_context_audit

    reg = _make_registry(tmp_path)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "brain.projects.context_audit.audit_project_context",
            lambda settings, project_id, *, knowledge_source_limit: {
                "project": {"project_id": project_id},
                "score": 0.8,
                "limit": knowledge_source_limit,
                "vault": str(settings.paths.vault),
            },
        )

        result = _project_context_audit(
            reg,
            {"project_id": "proj_001", "knowledge_source_limit": 5},
        )

    assert result["project"]["project_id"] == "proj_001"
    assert result["limit"] == 5
    assert result["vault"].endswith("vault")


def test_project_context_audit_tool_rejects_invalid_limit(tmp_path):
    from brain.agent.toolsets.projects import _project_context_audit

    reg = _make_registry(tmp_path)

    result = _project_context_audit(
        reg,
        {"project_id": "proj_001", "knowledge_source_limit": "many"},
    )

    assert result["error"] == "knowledge_source_limit must be an integer"


# ---------------------------------------------------------------------------
# project_dependencies
# ---------------------------------------------------------------------------


class TestProjectDependencies:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.projects import _project_dependencies

        return _project_dependencies(registry, kwargs)

    def test_add_and_list(self, tmp_path):
        reg = _make_registry(tmp_path)
        add_result = self._call(reg, action="add", project_id="A", depends_on="B")
        assert add_result["added"] is True

        list_result = self._call(reg, action="list", project_id="A")
        assert "B" in list_result["depends_on"]

    def test_self_dependency(self, tmp_path):
        reg = _make_registry(tmp_path)
        result = self._call(reg, action="add", project_id="A", depends_on="A")
        assert "error" in result

    def test_check_blockers(self, tmp_path):
        reg = _make_registry(tmp_path)
        self._call(reg, action="add", project_id="A", depends_on="B")
        blocker_project = _make_project(status="active")
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: blocker_project),
            )
            result = self._call(reg, action="check_blockers", project_id="A")
        assert result["blocked"] is True

    def test_unknown_action(self, tmp_path):
        reg = _make_registry(tmp_path)
        result = self._call(reg, action="nope", project_id="A")
        assert "error" in result


# ---------------------------------------------------------------------------
# project_timeline
# ---------------------------------------------------------------------------


class TestProjectTimeline:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.projects import _project_timeline

        return _project_timeline(registry, kwargs)

    def test_basic(self, tmp_path):
        reg = _make_registry(tmp_path)
        future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        milestones = [
            _make_milestone("M1", status="completed", completed_at="2026-01-15T00:00:00"),
            _make_milestone("M2", status="pending", due_date=future),
        ]
        project = _make_project(milestones=milestones, deadline=future)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: project),
            )
            result = self._call(reg, project_id="proj_001")
        assert result["total_events"] >= 2
        assert len(result["upcoming"]) >= 1

    def test_not_found(self, tmp_path):
        reg = _make_registry(tmp_path)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: None),
            )
            result = self._call(reg, project_id="nope")
        assert "error" in result


# ---------------------------------------------------------------------------
# work_graph tools
# ---------------------------------------------------------------------------


def test_work_graph_snapshot_tool_delegates_to_service(tmp_path):
    reg = _make_registry(tmp_path)
    reg._current_run_context.return_value = None

    class _FakeService:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def snapshot(self, *, operator_context, run_context, limit):
            assert operator_context["project_summaries"][0]["name"] == "Alpha"
            assert run_context is None
            assert limit == 7
            return {"summary": {"active_project_count": 1}, "top_items": []}

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "brain.cli._operator_context.gather_operator_context_snapshot",
            lambda **kwargs: {"project_summaries": [{"project_id": "proj_alpha", "name": "Alpha"}]},
        )
        mp.setattr("brain.work_graph.WorkGraphService", _FakeService)
        from brain.agent.toolsets.projects import _work_graph_snapshot

        result = _work_graph_snapshot(reg, {"limit": 7})

    assert result["summary"]["active_project_count"] == 1


def test_work_graph_sync_tool_returns_sync_stats(tmp_path):
    reg = _make_registry(tmp_path)
    fake_ctx = MagicMock()
    reg._current_run_context.return_value = fake_ctx

    class _FakeService:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def sync_graph(self, *, operator_context, run_context):
            assert operator_context["commitments"][0]["title"] == "Ship Alpha"
            assert run_context is fake_ctx
            return {"nodes_upserted": 4, "edges_upserted": 3, "graph_nodes": 10, "graph_edges": 9}

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "brain.cli._operator_context.gather_operator_context_snapshot",
            lambda **kwargs: {"commitments": [{"commitment_id": "com_1", "title": "Ship Alpha"}]},
        )
        mp.setattr("brain.work_graph.WorkGraphService", _FakeService)
        from brain.agent.toolsets.projects import _work_graph_sync

        result = _work_graph_sync(reg, {})

    assert result["synced"] is True
    assert result["nodes_upserted"] == 4


# ---------------------------------------------------------------------------
# project_summary_report
# ---------------------------------------------------------------------------


class TestProjectSummaryReport:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.projects import _project_summary_report

        return _project_summary_report(registry, kwargs)

    def test_generates_report(self, tmp_path):
        reg = _make_registry(tmp_path)
        project = _make_project(
            milestones=[_make_milestone("M1", status="completed", completed_at="2026-01-15")]
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: project),
            )
            result = self._call(reg, project_id="proj_001")
        assert "report" in result
        assert "Burndown" in result["report"]
        assert "Risk" in result["report"]

    def test_not_found(self, tmp_path):
        reg = _make_registry(tmp_path)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "brain.agent.toolsets.projects._get_store",
                lambda r: MagicMock(get_project=lambda pid: None),
            )
            result = self._call(reg, project_id="nope")
        assert "error" in result

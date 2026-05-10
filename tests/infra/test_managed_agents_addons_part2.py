"""Tests for the second wave of managed-agents umbrella additions:

1. Typed notification inbox (:mod:`brain.notifications`).
2. Background-session orphan sweeper
   (:mod:`brain.background_sessions.sweeper`).
3. Autopilot concurrency + execution-mode policies
   (:mod:`brain.automations.policies`).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.automations.policies import (
    ConcurrencyAction,
    ConcurrencyPolicy,
    ExecutionMode,
    OriginTrace,
    coerce_concurrency_policy,
    coerce_execution_mode,
    decide_concurrency,
)
from brain.background_sessions.models import BackgroundSessionRecord
from brain.background_sessions.sweeper import (
    DEFAULT_HEARTBEAT_TIMEOUT_S,
    DEFAULT_QUEUED_TIMEOUT_S,
    sweep_orphan_sessions,
)
from brain.notifications.emit import notify_agent, notify_user
from brain.notifications.models import (
    Notification,
    NotificationRecipientType,
    NotificationSeverity,
)
from brain.notifications.store import NotificationStore

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Notification inbox
# ---------------------------------------------------------------------------


@pytest.fixture
def notif_store(tmp_path: Path) -> NotificationStore:
    return NotificationStore(db_path=tmp_path / "notifications.db")


class TestNotificationStore:
    def test_emit_roundtrips(self, notif_store: NotificationStore):
        n = Notification(
            type="session.completed",
            subject="Done",
            body="it finished",
            severity=NotificationSeverity.INFO,
        )
        notif_store.emit(n)
        loaded = notif_store.get(n.notification_id)
        assert loaded is not None
        assert loaded.subject == "Done"
        assert loaded.severity == NotificationSeverity.INFO

    def test_list_unread_filter(self, notif_store: NotificationStore):
        n1 = notif_store.emit(Notification(type="a"))
        n2 = notif_store.emit(Notification(type="b"))
        notif_store.mark_read(n1.notification_id)
        unread = notif_store.list(only_unread=True)
        assert [n.notification_id for n in unread] == [n2.notification_id]

    def test_list_by_recipient_type(self, notif_store: NotificationStore):
        notif_store.emit(Notification(type="x", recipient_type=NotificationRecipientType.USER))
        notif_store.emit(
            Notification(
                type="x",
                recipient_type=NotificationRecipientType.AGENT,
                recipient_id="meeting-copilot",
            )
        )
        user_only = notif_store.list(recipient_type=NotificationRecipientType.USER)
        assert len(user_only) == 1
        agent_only = notif_store.list(
            recipient_type=NotificationRecipientType.AGENT, recipient_id="meeting-copilot"
        )
        assert len(agent_only) == 1

    def test_list_severity_filter(self, notif_store: NotificationStore):
        notif_store.emit(Notification(type="a", severity=NotificationSeverity.INFO))
        notif_store.emit(Notification(type="b", severity=NotificationSeverity.ACTION_REQUIRED))
        hits = notif_store.list(severity=NotificationSeverity.ACTION_REQUIRED)
        assert len(hits) == 1
        assert hits[0].type == "b"

    def test_archive_hides_from_default_list(self, notif_store: NotificationStore):
        n = notif_store.emit(Notification(type="x"))
        notif_store.archive(n.notification_id)
        assert notif_store.list() == []
        assert len(notif_store.list(include_archived=True)) == 1

    def test_mark_all_read(self, notif_store: NotificationStore):
        for _ in range(3):
            notif_store.emit(Notification(type="x"))
        updated = notif_store.mark_all_read()
        assert updated == 3
        assert notif_store.list(only_unread=True) == []

    def test_counts(self, notif_store: NotificationStore):
        notif_store.emit(Notification(type="x", severity=NotificationSeverity.INFO))
        notif_store.emit(Notification(type="x", severity=NotificationSeverity.ACTION_REQUIRED))
        archived = notif_store.emit(Notification(type="x"))
        notif_store.archive(archived.notification_id)

        counts = notif_store.counts()
        assert counts["total"] == 3
        assert counts["archived"] == 1
        assert counts["action_required"] == 1

    def test_clear_archived_only(self, notif_store: NotificationStore):
        keep = notif_store.emit(Notification(type="x"))
        gone = notif_store.emit(Notification(type="y"))
        notif_store.archive(gone.notification_id)
        removed = notif_store.clear(only_archived=True)
        assert removed == 1
        assert notif_store.get(keep.notification_id) is not None
        assert notif_store.get(gone.notification_id) is None


class TestNotificationEmit:
    def test_notify_user_defaults(self, notif_store: NotificationStore):
        n = notify_user("session.completed", subject="OK", store=notif_store)
        assert n.recipient_type == NotificationRecipientType.USER
        assert n.recipient_id == ""
        assert n.severity == NotificationSeverity.INFO

    def test_notify_agent(self, notif_store: NotificationStore):
        n = notify_agent(
            "meeting-copilot",
            "review.requested",
            subject="Review draft",
            severity="attention",
            store=notif_store,
        )
        assert n.recipient_type == NotificationRecipientType.AGENT
        assert n.recipient_id == "meeting-copilot"
        assert n.severity == NotificationSeverity.ATTENTION

    def test_notify_user_raises_on_bad_severity(self, notif_store: NotificationStore):
        with pytest.raises(ValueError):
            notify_user("x", severity="not-a-real-severity", store=notif_store)


class TestNotificationsCLI:
    @pytest.fixture
    def app(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("SB_STATE_DIR", str(tmp_path / "state"))
        import typer

        from brain.cli import notifications_cmd

        a = typer.Typer()
        notifications_cmd.register(a)
        return a

    def test_list_empty(self, app):
        runner = CliRunner()
        result = runner.invoke(app, ["list"])
        assert result.exit_code == 0
        assert "No notifications" in result.output

    def test_emit_then_list_json(self, app):
        runner = CliRunner()
        r1 = runner.invoke(app, ["emit", "session.completed", "-s", "Done", "--severity", "info"])
        assert r1.exit_code == 0
        r2 = runner.invoke(app, ["list", "--json"])
        assert r2.exit_code == 0
        payload = json.loads(r2.output.strip())
        assert len(payload) == 1
        assert payload[0]["type"] == "session.completed"

    def test_read_and_archive(self, app):
        runner = CliRunner()
        runner.invoke(app, ["emit", "x", "-s", "sub"])
        listing = json.loads(runner.invoke(app, ["list", "--json"]).output.strip())
        nid = listing[0]["notification_id"]
        runner.invoke(app, ["read", nid])
        runner.invoke(app, ["archive", nid])
        # By default archived are hidden
        after = json.loads(runner.invoke(app, ["list", "--json"]).output.strip())
        assert after == []


# ---------------------------------------------------------------------------
# Orphan sweeper
# ---------------------------------------------------------------------------


class _FakeSessionStore:
    """Lightweight in-memory stand-in honouring BackgroundSessionStore's API
    surface used by :func:`sweep_orphan_sessions`."""

    def __init__(self, records: list[BackgroundSessionRecord]):
        self._records = {r.session_id: r for r in records}
        self.updates: list[tuple[str, dict]] = []

    def list(self, *, status: str | None = None, limit: int = 500):
        rows = list(self._records.values())
        if status is not None:
            rows = [r for r in rows if r.status == status]
        return rows

    def update(self, session_id: str, **fields):
        self.updates.append((session_id, dict(fields)))
        rec = self._records[session_id].model_copy(update=fields)
        self._records[session_id] = rec
        return rec


def _make_record(**overrides) -> BackgroundSessionRecord:
    base = {
        "session_id": "bg_xxx",
        "engine": "native",
        "runner_kind": "chat",
        "status": "queued",
        "goal": "test",
        "created_at": "2026-04-01T00:00:00+00:00",
        "updated_at": "2026-04-01T00:00:00+00:00",
    }
    base.update(overrides)
    return BackgroundSessionRecord(**base)


class TestSweeperDefaults:
    def test_constants_match_doc(self):
        assert DEFAULT_QUEUED_TIMEOUT_S == 5 * 60
        assert DEFAULT_HEARTBEAT_TIMEOUT_S == 150 * 60


class TestSweeperQueuedBranch:
    def test_reaps_old_queued_session(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        old = (now - timedelta(minutes=30)).isoformat()
        store = _FakeSessionStore(
            [_make_record(session_id="bg_old", status="queued", created_at=old)]
        )
        report = sweep_orphan_sessions(store, now=now)
        assert report.swept_count == 1
        assert report.swept[0].session_id == "bg_old"
        assert store.updates[0][1]["status"] == "failed"

    def test_leaves_recent_queued_alone(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        fresh = (now - timedelta(seconds=30)).isoformat()
        store = _FakeSessionStore(
            [_make_record(session_id="bg_fresh", status="queued", created_at=fresh)]
        )
        report = sweep_orphan_sessions(store, now=now)
        assert report.swept_count == 0
        assert store.updates == []

    def test_dry_run_reports_but_does_not_mutate(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        old = (now - timedelta(minutes=30)).isoformat()
        store = _FakeSessionStore(
            [_make_record(session_id="bg_old", status="queued", created_at=old)]
        )
        report = sweep_orphan_sessions(store, now=now, dry_run=True)
        assert report.swept_count == 1
        assert report.dry_run is True
        assert store.updates == []


class TestSweeperRunningBranch:
    def test_reaps_stale_heartbeat_unreachable_pid(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        stale_hb = (now - timedelta(hours=5)).isoformat()
        store = _FakeSessionStore(
            [
                _make_record(
                    session_id="bg_dead",
                    status="running",
                    created_at=(now - timedelta(hours=6)).isoformat(),
                    last_heartbeat_at=stale_hb,
                    process_id=999999,
                )
            ]
        )
        # Mock process_is_alive to False (pid unreachable)
        with patch("brain.background_sessions.sweeper.process_is_alive", return_value=False):
            report = sweep_orphan_sessions(store, now=now)
        assert report.swept_count == 1

    def test_leaves_running_with_alive_pid(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        stale_hb = (now - timedelta(hours=5)).isoformat()
        store = _FakeSessionStore(
            [
                _make_record(
                    session_id="bg_alive",
                    status="running",
                    created_at=(now - timedelta(hours=6)).isoformat(),
                    last_heartbeat_at=stale_hb,
                    process_id=12345,
                )
            ]
        )
        # PID is alive → sweeper should skip
        with patch("brain.background_sessions.sweeper.process_is_alive", return_value=True):
            report = sweep_orphan_sessions(store, now=now)
        assert report.swept_count == 0
        assert "bg_alive" in report.skipped_alive

    def test_leaves_running_with_fresh_heartbeat(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        fresh_hb = (now - timedelta(seconds=30)).isoformat()
        store = _FakeSessionStore(
            [
                _make_record(
                    session_id="bg_ok",
                    status="running",
                    last_heartbeat_at=fresh_hb,
                )
            ]
        )
        report = sweep_orphan_sessions(store, now=now)
        assert report.swept_count == 0

    def test_ignores_awaiting_approval(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        old = (now - timedelta(hours=10)).isoformat()
        store = _FakeSessionStore(
            [
                _make_record(
                    session_id="bg_waiting",
                    status="awaiting_approval",
                    created_at=old,
                )
            ]
        )
        report = sweep_orphan_sessions(store, now=now)
        # Non-(queued|running) rows are deliberately skipped
        assert report.scanned == 0
        assert report.swept_count == 0


class TestSweeperReportShape:
    def test_to_dict_is_json_serialisable(self):
        now = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
        old = (now - timedelta(minutes=30)).isoformat()
        store = _FakeSessionStore(
            [_make_record(session_id="bg_old", status="queued", created_at=old)]
        )
        report = sweep_orphan_sessions(store, now=now, dry_run=True)
        payload = report.to_dict()
        assert payload["scanned"] == 1
        assert payload["swept_count"] == 1
        assert payload["dry_run"] is True
        # Roundtrip through JSON
        assert json.loads(json.dumps(payload))["swept"][0]["session_id"] == "bg_old"


# ---------------------------------------------------------------------------
# Autopilot policies
# ---------------------------------------------------------------------------


class TestConcurrencyPolicy:
    def test_no_active_runs_returns_run(self):
        d = decide_concurrency(ConcurrencyPolicy.SKIP, active_run_ids=[])
        assert d.action == ConcurrencyAction.RUN

    def test_skip_with_active(self):
        d = decide_concurrency(ConcurrencyPolicy.SKIP, active_run_ids=["r1"])
        assert d.action == ConcurrencyAction.SKIP

    def test_queue_with_active(self):
        d = decide_concurrency(ConcurrencyPolicy.QUEUE, active_run_ids=["r1", "r2"])
        assert d.action == ConcurrencyAction.QUEUE

    def test_replace_cancels_all_active(self):
        d = decide_concurrency(ConcurrencyPolicy.REPLACE, active_run_ids=["r1", "r2", "r3"])
        assert d.action == ConcurrencyAction.CANCEL_ACTIVE_THEN_RUN
        assert d.active_runs_to_cancel == ["r1", "r2", "r3"]

    def test_coerce_policy_happy(self):
        assert coerce_concurrency_policy("skip") == ConcurrencyPolicy.SKIP
        assert coerce_concurrency_policy("QUEUE") == ConcurrencyPolicy.QUEUE
        assert coerce_concurrency_policy(ConcurrencyPolicy.REPLACE) == ConcurrencyPolicy.REPLACE

    def test_coerce_policy_rejects_unknown(self):
        with pytest.raises(ValueError):
            coerce_concurrency_policy("maybe")


class TestExecutionMode:
    def test_coerce_execution_mode(self):
        assert coerce_execution_mode("run_only") == ExecutionMode.RUN_ONLY
        assert coerce_execution_mode("emit_decision") == ExecutionMode.EMIT_DECISION
        assert coerce_execution_mode(ExecutionMode.RUN_ONLY) == ExecutionMode.RUN_ONLY

    def test_coerce_rejects_unknown(self):
        with pytest.raises(ValueError):
            coerce_execution_mode("something_else")


class TestOriginTrace:
    def test_empty_origin_is_empty_metadata(self):
        assert OriginTrace().as_metadata() == {}

    def test_populated_origin_in_metadata(self):
        ot = OriginTrace(origin_type="autopilot", origin_id="ap_1", origin_run_id="r_9")
        assert ot.as_metadata() == {
            "origin": {
                "origin_type": "autopilot",
                "origin_id": "ap_1",
                "origin_run_id": "r_9",
            }
        }

    def test_partial_origin_omits_empty_keys(self):
        ot = OriginTrace(origin_type="autopilot")
        assert ot.as_metadata() == {"origin": {"origin_type": "autopilot"}}

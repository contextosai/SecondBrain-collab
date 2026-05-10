"""Tests for heartbeat wiring: Antahkarana gather, Slack posting, draft expiry."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


def test_deterministic_briefing_with_goals(tmp_path):
    """_deterministic_briefing handles active goals in data."""
    from brain.cli.heartbeat_cmd import _deterministic_briefing

    data = {
        "date": "2026-04-06",
        "habits": {"completed": 1, "total": 2},
        "active_goals": [
            {"title": "Ship v2", "progress": "40%", "priority": 5.0, "deadline": "2026-05-01"}
        ],
        "today_events": [{"summary": "Standup", "start": "2026-04-06T09:00:00Z", "location": ""}],
        "gmail_unread": 3,
        "pending_actions": [{"id": "abc12345", "description": "Review PR", "due": "2026-04-07"}],
        "stale_commitments": [{"title": "Prepare checklist", "owner": "alice", "days_overdue": 3}],
        "pending_governed_actions": [{"action_type": "draft_send", "title": "Send project update"}],
        "decision_watchlist": [
            {
                "title": "Delay external alpha launch",
                "assessment": "at_risk",
                "stale_commitment_count": 1,
                "pending_action_count": 0,
                "denied_action_count": 1,
            }
        ],
        "recommended_actions": [
            {"command": "sb proactivity review"},
            {"command": "sb decisions retrospective dec_123"},
        ],
    }
    briefing = _deterministic_briefing(data)
    assert "2026-04-06" in briefing
    assert "Habits" in briefing or "habits" in briefing.lower()
    assert "Gmail" in briefing or "gmail" in briefing.lower()
    assert "Stale commitments" in briefing
    assert "Decision watchlist" in briefing
    assert "Recommended next steps" in briefing


def test_post_briefing_to_slack_skips_when_no_channel(tmp_path):
    """_post_briefing_to_slack does nothing when no channel configured."""
    from brain.cli import heartbeat_cmd as hb_mod

    settings = MagicMock()
    settings.proactivity.level = "advisor"
    settings.connectors.slack.enabled = True
    settings.connectors.slack.default_channel = ""

    profile = MagicMock()
    profile.slack_briefing_channel = ""

    # patch at the module level where load_profile is imported
    with patch.object(hb_mod, "load_profile", return_value=profile):
        hb_mod._post_briefing_to_slack("briefing text", settings, tmp_path)


def test_post_briefing_to_slack_skips_when_disabled(tmp_path):
    """_post_briefing_to_slack does nothing when slack connector disabled."""
    from brain.cli import heartbeat_cmd as hb_mod

    settings = MagicMock()
    settings.proactivity.level = "advisor"
    settings.connectors.slack.enabled = False
    settings.connectors.slack.default_channel = "#general"

    profile = MagicMock()
    profile.slack_briefing_channel = "#general"

    with patch.object(hb_mod, "load_profile", return_value=profile):
        hb_mod._post_briefing_to_slack("briefing", settings, tmp_path)


def test_post_briefing_to_slack_observer_skips(tmp_path):
    """OBSERVER proactivity level suppresses Slack posting."""
    from brain.cli import heartbeat_cmd as hb_mod

    settings = MagicMock()
    settings.proactivity.level = "observer"
    settings.connectors.slack.enabled = True
    settings.connectors.slack.default_channel = "#general"

    profile = MagicMock()
    profile.slack_briefing_channel = "#general"

    with patch.object(hb_mod, "load_profile", return_value=profile):
        # At OBSERVER level, can_write_briefings returns False so Slack is skipped
        hb_mod._post_briefing_to_slack("briefing", settings, tmp_path)
        # No connector is created, so no send happens


def test_hash_payload():
    """_hash_payload returns consistent hashes for same data."""
    from brain.cli.heartbeat_cmd import _hash_payload

    data = {"a": 1, "b": [1, 2]}
    h1 = _hash_payload(data)
    h2 = _hash_payload(data)
    assert h1 == h2
    assert len(h1) == 64  # SHA-256 hex


def test_hash_payload_differs_for_different_data():
    from brain.cli.heartbeat_cmd import _hash_payload

    h1 = _hash_payload({"a": 1})
    h2 = _hash_payload({"a": 2})
    assert h1 != h2


def test_state_save_and_load(tmp_path, monkeypatch):
    from brain.cli import heartbeat_cmd as hb_mod

    state_file = tmp_path / "heartbeat_state.json"
    monkeypatch.setattr(hb_mod, "_state_path", lambda: state_file)

    hb_mod._save_state("abc123")
    state = hb_mod._load_state()
    assert state["last_hash"] == "abc123"
    assert "last_run" in state


def test_unchanged_returns_true_for_same_hash(tmp_path, monkeypatch):
    from brain.cli import heartbeat_cmd as hb_mod

    state_file = tmp_path / "heartbeat_state.json"
    monkeypatch.setattr(hb_mod, "_state_path", lambda: state_file)

    hb_mod._save_state("xyz789")
    assert hb_mod._unchanged("xyz789") is True
    assert hb_mod._unchanged("different") is False


def test_today_gather_includes_habits(tmp_path, monkeypatch):
    """_gather in today_cmd picks up habits summary."""
    import sys

    # Ensure today_cmd is loaded fresh
    mod_name = "brain.cli.today_cmd"
    if mod_name in sys.modules:
        del sys.modules[mod_name]

    from brain.cli import today_cmd as today_mod
    from brain.daily.log import DailyLog

    # Minimal antahkarana stack mock
    stack = MagicMock()
    stack.get_handler.return_value = None  # No layers active

    vault_root = tmp_path / "vault"
    vault_root.mkdir()

    # Write a habits file
    (vault_root / "HABITS.md").write_text(
        "---\nhabits:\n  - name: Read\n    pillar: learning\n    auto_detect:\n      - read\n---\n",
        encoding="utf-8",
    )

    # Write today's log with completion
    log = DailyLog(vault_root)
    log.append("note", "I read a book today.")

    with patch.object(today_mod, "get_vault_dir", return_value=vault_root):
        ctx = today_mod._gather(stack)

    assert "habits" in ctx
    assert ctx["habits"]["total"] == 1


def test_heartbeat_gather_includes_operator_snapshot(tmp_path, monkeypatch):
    from brain.cli import heartbeat_cmd as hb_mod

    settings = MagicMock()
    settings.paths.antahkarana_db_path = tmp_path / "antahkarana.db"
    settings.connectors.gmail.enabled = False
    settings.connectors.gcal.enabled = False
    settings.connectors.linear.enabled = False
    settings.connectors.asana.enabled = False
    settings.apple.enabled = False
    settings.drafts.active_dir = tmp_path / "drafts" / "active"
    settings.drafts.sent_dir = tmp_path / "drafts" / "sent"
    settings.drafts.expired_dir = tmp_path / "drafts" / "expired"
    settings.drafts.expiry_days = 7

    vault_root = tmp_path / "vault"
    vault_root.mkdir()

    monkeypatch.setattr(
        hb_mod, "load_profile", lambda root: MagicMock(display_name="User", timezone="UTC")
    )
    monkeypatch.setattr(
        hb_mod,
        "build_ops_snapshot_payload",
        lambda: {
            "operator_context": {
                "stale_commitments": [{"title": "Prepare checklist", "days_overdue": 3}],
                "pending_governed_actions": [{"action_type": "draft_send", "title": "Send update"}],
                "decision_watchlist": [
                    {"title": "Delay external alpha launch", "assessment": "at_risk"}
                ],
            },
            "recommended_actions": [{"command": "sb proactivity review", "why": "Review loops"}],
        },
    )
    monkeypatch.setattr("brain.config.get_vault_dir", lambda: vault_root)

    data = hb_mod._gather(settings, quiet=True)
    assert "operator_snapshot" in data
    assert data["stale_commitments"][0]["title"] == "Prepare checklist"
    assert data["pending_governed_actions"][0]["action_type"] == "draft_send"
    assert data["decision_watchlist"][0]["title"] == "Delay external alpha launch"
    assert data["recommended_actions"][0]["command"] == "sb proactivity review"

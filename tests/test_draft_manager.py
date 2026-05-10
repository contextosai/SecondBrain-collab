"""Tests for brain.drafts.manager.DraftManager."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _make_manager(tmp_path):
    from brain.drafts.manager import DraftManager

    return DraftManager(vault_root=tmp_path)


def test_create_draft(tmp_path):
    manager = _make_manager(tmp_path)
    draft = manager.create(to="alice@example.com", subject="Hello", body="Hi Alice!")
    assert draft.id
    assert draft.to == "alice@example.com"
    assert draft.subject == "Hello"
    assert draft.body == "Hi Alice!"
    assert draft.path is not None
    assert draft.path.exists()


def test_list_active_drafts(tmp_path):
    from brain.drafts.models import DraftStatus

    manager = _make_manager(tmp_path)
    manager.create(to="a@b.com", subject="S1", body="B1")
    manager.create(to="c@d.com", subject="S2", body="B2")
    drafts = manager.list(DraftStatus.ACTIVE)
    assert len(drafts) == 2


def test_get_draft_by_id(tmp_path):
    manager = _make_manager(tmp_path)
    created = manager.create(to="a@b.com", subject="Test", body="body")
    found = manager.get(created.id)
    assert found is not None
    assert found.subject == "Test"


def test_get_missing_draft_returns_none(tmp_path):
    manager = _make_manager(tmp_path)
    assert manager.get("nonexistent") is None


def test_mark_sent_moves_draft(tmp_path):
    from brain.drafts.models import DraftStatus

    manager = _make_manager(tmp_path)
    draft = manager.create(to="x@y.com", subject="S", body="B")
    sent = manager.mark_sent(draft.id)
    assert sent is not None
    assert sent.status == DraftStatus.SENT

    active = manager.list(DraftStatus.ACTIVE)
    assert not any(d.id == draft.id for d in active)

    sent_list = manager.list(DraftStatus.SENT)
    assert any(d.id == draft.id for d in sent_list)


def test_expire_stale(tmp_path):
    from brain.drafts.manager import DraftManager
    from brain.drafts.models import DraftStatus

    manager = DraftManager(vault_root=tmp_path, expiry_days=0)
    draft = manager.create(to="x@y.com", subject="Old", body="body")

    # Manually set expires_at to the past by rewriting the file
    import frontmatter

    post = frontmatter.load(str(draft.path))
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    post.metadata["expires_at"] = past
    draft.path.write_text(frontmatter.dumps(post), encoding="utf-8")

    expired = manager.expire_stale()
    assert draft.id in expired
    assert not manager.list(DraftStatus.ACTIVE)
    assert manager.list(DraftStatus.EXPIRED)


def test_draft_frontmatter_roundtrip(tmp_path):
    manager = _make_manager(tmp_path)
    draft = manager.create(
        to="bob@example.com",
        subject="Re: Meeting",
        body="Sounds good!",
        context="project proposal",
        voice_model="user",
    )
    found = manager.get(draft.id)
    assert found is not None
    assert found.to == "bob@example.com"
    assert found.context == "project proposal"
    assert found.voice_model == "user"
    assert found.body == "Sounds good!"


def test_list_all(tmp_path):
    manager = _make_manager(tmp_path)
    d1 = manager.create(to="a@b.com", subject="One", body="")
    manager.mark_sent(d1.id)
    manager.create(to="c@d.com", subject="Two", body="")
    all_drafts = manager.list()
    assert len(all_drafts) == 2

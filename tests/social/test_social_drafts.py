from __future__ import annotations

from brain.social import SocialDraftFormat, SocialDraftStatus, SocialDraftStore


def test_social_draft_store_create_list_review(tmp_path) -> None:
    store = SocialDraftStore(tmp_path / "drafts.json")

    draft = store.create(
        platform="x",
        text="Agent Engineering Note #1\n\nA tool call is not an action.",
        pillar="Agent Engineering",
        post_format=SocialDraftFormat.AGENT_ENGINEERING_NOTE,
        source_refs=["repo://docs/how-to/workforces.md"],
        audience="AI builders",
        quality_score=91,
    )

    assert draft.draft_id.startswith("sd_")
    assert draft.status == SocialDraftStatus.PROPOSED
    assert store.get(draft.draft_id) == draft

    rows = store.list(platform="x", status=SocialDraftStatus.PROPOSED)
    assert [row.draft_id for row in rows] == [draft.draft_id]

    reviewed = store.review(
        draft.draft_id,
        status=SocialDraftStatus.APPROVED,
        reviewer="operator",
        notes="Ready for governed publish queue.",
    )

    assert reviewed is not None
    assert reviewed.status == SocialDraftStatus.APPROVED
    assert reviewed.reviewer == "operator"
    assert reviewed.review_notes == "Ready for governed publish queue."
    assert store.list(platform="x", status=SocialDraftStatus.PROPOSED) == []
    assert store.list(platform="x", status=SocialDraftStatus.APPROVED)[0].draft_id == draft.draft_id

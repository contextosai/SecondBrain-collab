"""Tests for brain.connectors.notion.comments — NotionCommentClient."""

from __future__ import annotations

from unittest.mock import MagicMock


from brain.connectors.notion.comments import NotionCommentClient, _extract_comment_text


def _make_comment(text: str) -> dict:
    return {
        "id": "comment-id",
        "rich_text": [{"plain_text": text, "type": "text"}],
    }


def _make_client(comments: list[dict] | None = None) -> MagicMock:
    client = MagicMock()
    client.list_comments.return_value = comments or []
    client.create_comment.return_value = {"id": "new-comment"}
    return client


class TestExtractCommentText:
    def test_basic(self):
        comment = _make_comment("Hello there")
        assert _extract_comment_text(comment) == "Hello there"

    def test_empty(self):
        assert _extract_comment_text({}) == ""

    def test_empty_rich_text(self):
        assert _extract_comment_text({"rich_text": []}) == ""


class TestNotionCommentClientList:
    def test_list_comments(self):
        comments = [_make_comment("First comment"), _make_comment("Second")]
        client_obj = _make_client(comments)
        comment_client = NotionCommentClient(client_obj)
        result = comment_client.list_comments("page-1")
        assert len(result) == 2
        client_obj.list_comments.assert_called_once_with("page-1")

    def test_list_empty(self):
        comment_client = NotionCommentClient(_make_client([]))
        assert comment_client.list_comments("page-1") == []


class TestNotionCommentClientCreate:
    def test_create_comment(self):
        client_obj = _make_client()
        comment_client = NotionCommentClient(client_obj)
        result = comment_client.create_comment("page-1", "Test comment")
        assert result == {"id": "new-comment"}
        client_obj.create_comment.assert_called_once()
        call_args = client_obj.create_comment.call_args
        assert call_args.kwargs["parent"] == {"page_id": "page-1"}
        # rich_text should be set
        rt = call_args.kwargs["rich_text"]
        assert isinstance(rt, list)
        assert "Test comment" in rt[0]["text"]["content"]


class TestNotionCommentClientAwaitApproval:
    def test_approved_immediately(self):
        comments = [_make_comment("✅ approved")]
        client_obj = _make_client(comments)
        comment_client = NotionCommentClient(client_obj)
        result = comment_client.await_approval("page-1", timeout_s=5, poll_interval_s=0.01)
        assert result is True

    def test_approved_marker_approved(self):
        comments = [_make_comment("approved")]
        client_obj = _make_client(comments)
        comment_client = NotionCommentClient(client_obj)
        assert comment_client.await_approval("page-1", timeout_s=5, poll_interval_s=0.01)

    def test_timeout_returns_false(self):
        client_obj = _make_client([_make_comment("no approval here")])
        comment_client = NotionCommentClient(client_obj)
        result = comment_client.await_approval("page-1", timeout_s=0.05, poll_interval_s=0.01)
        assert result is False

    def test_list_error_does_not_crash(self):
        client_obj = _make_client()
        client_obj.list_comments.side_effect = RuntimeError("network error")
        comment_client = NotionCommentClient(client_obj)
        result = comment_client.await_approval("page-1", timeout_s=0.05, poll_interval_s=0.01)
        assert result is False


class TestGetApprovalStatus:
    def test_approved(self):
        client_obj = _make_client([_make_comment("✅ approved by reviewer")])
        assert NotionCommentClient(client_obj).get_approval_status("page-1") == "approved"

    def test_pending(self):
        client_obj = _make_client([_make_comment("Looks good, but needs review")])
        assert NotionCommentClient(client_obj).get_approval_status("page-1") == "pending"

    def test_unknown_when_no_comments(self):
        client_obj = _make_client([])
        assert NotionCommentClient(client_obj).get_approval_status("page-1") == "unknown"

    def test_unknown_on_error(self):
        client_obj = _make_client()
        client_obj.list_comments.side_effect = RuntimeError("error")
        assert NotionCommentClient(client_obj).get_approval_status("page-1") == "unknown"

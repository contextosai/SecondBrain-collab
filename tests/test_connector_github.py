"""Tests for GitHub connector."""

from unittest.mock import MagicMock, patch

import pytest
import yaml

from brain.connectors.github import GitHubConnector, IngestItem

pytestmark = [pytest.mark.slow]


class TestGitHubConnectorWriteVault:
    def test_write_items_creates_files(self, tmp_path):
        connector = GitHubConnector.__new__(GitHubConnector)
        items = [
            IngestItem(
                title="[owner/repo] #42: Bug fix",
                content="# Bug fix\n\nFixed a critical issue.",
                source_id="github:owner/repo/issues/42",
                source_url="https://github.com/owner/repo/issues/42",
                metadata={"connector": "github", "repo": "owner/repo"},
            )
        ]

        paths = connector.write_items_to_vault(items, tmp_path)
        assert len(paths) == 1
        assert paths[0].exists()
        content = paths[0].read_text()
        assert "Bug fix" in content
        assert "connector: github" in content

    def test_write_items_uses_unique_filenames_and_safe_yaml_frontmatter(self, tmp_path):
        connector = GitHubConnector.__new__(GitHubConnector)
        items = [
            IngestItem(
                title='[owner/repo] #42: "Quoted" title',
                content="first body",
                source_id="github:owner/repo/issues/42",
                source_url="https://github.com/owner/repo/issues/42",
            ),
            IngestItem(
                title='[owner/repo] #42: "Quoted" title',
                content="second body",
                source_id="github:owner/repo/issues/42-copy",
                source_url="https://github.com/owner/repo/issues/42?copy=1",
            ),
        ]

        paths = connector.write_items_to_vault(items, tmp_path)

        assert len(paths) == 2
        assert len({path.name for path in paths}) == 2
        for path, item in zip(paths, items):
            frontmatter, body = path.read_text(encoding="utf-8").split("---\n\n", maxsplit=1)
            metadata = yaml.safe_load(frontmatter.removeprefix("---\n"))
            assert metadata["title"] == item.title
            assert metadata["source"] == item.source_url
            assert body == item.content


class TestGitHubConnectorSync:
    @patch("brain.connectors.github.httpx")
    def test_sync_issues(self, mock_httpx, tmp_path):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = [
            {
                "number": 1,
                "title": "Test Issue",
                "body": "Issue body text",
                "state": "open",
                "updated_at": "2026-03-29T00:00:00Z",
                "html_url": "https://github.com/owner/repo/issues/1",
                "labels": [{"name": "bug"}],
            }
        ]
        mock_httpx.get.return_value = mock_response

        from brain.connectors.state import ConnectorStateStore

        state_store = ConnectorStateStore(tmp_path / "state.db")
        connector = GitHubConnector(
            token="test-token",
            repos=["owner/repo"],
            state_store=state_store,
        )
        items = connector.sync(what={"issues"})

        assert len(items) == 1
        assert items[0].title == "[owner/repo] #1: Test Issue"
        assert "Issue body text" in items[0].content
        assert items[0].metadata["repo"] == "owner/repo"

    @patch("brain.connectors.github.httpx")
    def test_sync_skips_pull_requests(self, mock_httpx, tmp_path):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = [
            {
                "number": 2,
                "title": "PR Title",
                "body": "PR body",
                "state": "open",
                "updated_at": "2026-03-29T00:00:00Z",
                "html_url": "https://github.com/owner/repo/pull/2",
                "labels": [],
                "pull_request": {"url": "..."},
            }
        ]
        mock_httpx.get.return_value = mock_response

        connector = GitHubConnector(token="tok", repos=["owner/repo"])
        items = connector.sync(what={"issues"})
        assert len(items) == 0

    def test_no_repos_returns_empty(self):
        connector = GitHubConnector(token="tok", repos=[])
        items = connector.sync()
        assert items == []

    @patch("brain.connectors.github.httpx")
    def test_sync_warns_on_unsupported_targets(self, mock_httpx, caplog):
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = []
        mock_response.headers = {}
        mock_httpx.get.return_value = mock_response

        connector = GitHubConnector(token="tok", repos=["owner/repo"])
        items = connector.sync(what={"issues", "wiki", "discussions"})

        assert items == []
        assert "unsupported sync targets" in caplog.text
        assert "wiki" in caplog.text
        assert "discussions" in caplog.text

    @patch("brain.connectors.github.httpx")
    def test_sync_follows_link_header_pagination(self, mock_httpx):
        first_page = MagicMock()
        first_page.raise_for_status = MagicMock()
        first_page.json.return_value = [
            {
                "number": 1,
                "title": "First issue",
                "body": "Body 1",
                "state": "open",
                "updated_at": "2026-03-29T00:00:00Z",
                "html_url": "https://github.com/owner/repo/issues/1",
                "labels": [],
            }
        ]
        first_page.headers = {
            "link": '<https://api.github.com/repos/owner/repo/issues?page=2>; rel="next"'
        }

        second_page = MagicMock()
        second_page.raise_for_status = MagicMock()
        second_page.json.return_value = [
            {
                "number": 2,
                "title": "Second issue",
                "body": "Body 2",
                "state": "open",
                "updated_at": "2026-03-28T00:00:00Z",
                "html_url": "https://github.com/owner/repo/issues/2",
                "labels": [],
            }
        ]
        second_page.headers = {}

        mock_httpx.get.side_effect = [first_page, second_page]

        connector = GitHubConnector(token="tok", repos=["owner/repo"])
        items = connector.sync(what={"issues"})

        assert [item.metadata["issue_number"] for item in items] == [1, 2]
        assert mock_httpx.get.call_count == 2
        _, first_kwargs = mock_httpx.get.call_args_list[0]
        _, second_kwargs = mock_httpx.get.call_args_list[1]
        assert first_kwargs["params"]["per_page"] == 100
        assert second_kwargs["params"] == {}

    def test_get_paginated_raises_without_httpx(self):
        connector = GitHubConnector(token="tok", repos=["owner/repo"])

        with patch("brain.connectors.github.httpx", None):
            with pytest.raises(ImportError, match="GitHub connector requires httpx"):
                connector._get_paginated("/repos/owner/repo/issues")

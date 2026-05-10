"""Notion file client — download files from Notion pages.

Notion's file API supports:
- Downloading file blocks (files, images, pdfs, videos, audio)
- Listing file blocks on a page

Note: Notion does not have a public file-upload API endpoint for
attaching arbitrary files to pages. Files must be uploaded through
the Notion UI or via the append-block-children endpoint with a
pre-hosted URL.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from brain.connectors.notion.client import NotionRESTClient

logger = logging.getLogger(__name__)

# Block types that may contain downloadable files
_FILE_BLOCK_TYPES = frozenset({"file", "image", "pdf", "video", "audio"})


class NotionFileClient:
    """Download files from Notion pages and list file blocks."""

    def __init__(self, client: NotionRESTClient):
        self._client = client

    def list_file_blocks(self, page_id: str) -> list[dict[str, Any]]:
        """Return all file/image/pdf/video/audio blocks on a page."""
        blocks = self._client.get_block_children(page_id)
        return [b for b in blocks if b.get("type") in _FILE_BLOCK_TYPES]

    def download(self, file_url: str, dest: Path) -> Path:
        """Download a Notion-hosted file to ``dest``.

        Args:
            file_url: The ``url`` field from a Notion file block.
            dest:     Destination file path (parent must exist).

        Returns:
            The path where the file was written.
        """
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = self._client.download_file(file_url)
        dest.write_bytes(data)
        logger.info("notion: downloaded file to %s (%d bytes)", dest, len(data))
        return dest

    def download_all(self, page_id: str, dest_dir: Path) -> list[Path]:
        """Download all file blocks from a page into ``dest_dir``.

        File names are derived from the block ID to avoid collisions.
        Returns the list of downloaded file paths.
        """
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        file_blocks = self.list_file_blocks(page_id)
        paths: list[Path] = []

        for block in file_blocks:
            btype = block.get("type", "file")
            block_data = block.get(btype, {})
            file_obj = block_data.get("file") or block_data.get("external") or {}
            url = str(file_obj.get("url", ""))
            if not url:
                continue

            block_id = str(block.get("id", "unknown"))
            # Guess extension from URL (best effort)
            ext = _guess_extension(url, btype)
            dest = dest_dir / f"{block_id}{ext}"

            try:
                self.download(url, dest)
                paths.append(dest)
            except Exception:
                logger.warning("notion: failed to download file block %s", block_id, exc_info=True)

        return paths

    def attach_url(
        self,
        page_id: str,
        url: str,
        caption: str = "",
        file_type: str = "file",
    ) -> dict[str, Any]:
        """Attach an externally-hosted file to a Notion page via a block.

        This uses append-block-children with an "external" file reference.
        The file must be publicly accessible via the URL.

        Args:
            page_id:   Page to attach the file to.
            url:       Public URL of the file.
            caption:   Optional caption text.
            file_type: Notion block type: "file", "image", "pdf", "video", "audio".

        Returns:
            The Notion API response for the append call.
        """
        from brain.connectors.notion.markdown import _rich_text

        block: dict[str, Any] = {
            "object": "block",
            "type": file_type,
            file_type: {
                "type": "external",
                "external": {"url": url},
            },
        }
        if caption:
            block[file_type]["caption"] = _rich_text(caption)

        return self._client.append_block_children(page_id, [block])


def _guess_extension(url: str, block_type: str) -> str:
    """Guess file extension from URL or block type."""
    path_part = url.split("?")[0].split("/")[-1]
    if "." in path_part:
        return "." + path_part.rsplit(".", 1)[-1]
    defaults = {
        "image": ".png",
        "pdf": ".pdf",
        "video": ".mp4",
        "audio": ".mp3",
        "file": ".bin",
    }
    return defaults.get(block_type, ".bin")

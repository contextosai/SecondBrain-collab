from __future__ import annotations

import asyncio

import pytest

try:
    from prompt_toolkit.completion import CompleteEvent, NestedCompleter, merge_completers
    from prompt_toolkit.document import Document
except ImportError:  # pragma: no cover
    pytest.skip("prompt_toolkit is required for chat completion tests", allow_module_level=True)

from brain.chat.repl import _VaultPathCompleter


def test_vault_path_completer_supports_async_in_merged_completer(tmp_path):
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")

    slash_completer = NestedCompleter.from_nested_dict({"/ingest": None})
    vault_completer = _VaultPathCompleter(tmp_path)
    combined = merge_completers([slash_completer, vault_completer])

    document = Document(text="/ingest no", cursor_position=len("/ingest no"))
    event = CompleteEvent(completion_requested=True)

    async def _collect() -> list[str]:
        return [c.text async for c in combined.get_completions_async(document, event)]

    completions = asyncio.run(_collect())
    assert "note.md" in completions

"""A comment in a code block is not a heading."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.company_brain.compiler import _sections_for_file
from brain.context.compiler import _markdown_sections, _markdown_title
from brain.ingest.chunker import chunk_markdown
from brain.ingest.parser import ParsedDocument
from brain.utils.markdown import find_headings
from brain.wiki.memory_bridge import _split_on_headings

NOTE = """\
```bash
# not the title
```

# Setup

Run this first:

```bash
# install the tools
make setup
```

Then restart.

## Next

Done.
"""


def _titles(text: str) -> list[str]:
    return [heading.title for heading in find_headings(text.split("\n"))]


@pytest.mark.parametrize(
    ("text", "titles"),
    [
        (NOTE, ["Setup", "Next"]),
        ("~~~\n# a\n~~~\n# B", ["B"]),
        ("````\n```\n# a\n```\n````\n# B", ["B"]),
        ("```\n# a\n~~~\n# b\n```\n# C", ["C"]),
        ("- step\n  ```\n# a\n  ```\n# B", ["B"]),
        ("```inline``` text\n# A", ["A"]),
        ("```\n# Kept, since the block is never closed\n# B", None),
        ("#hashtag\n#", []),
        ("# Trailing space  ", ["Trailing space"]),
    ],
)
def test_find_headings(text, titles):
    expected = ["Kept, since the block is never closed", "B"] if titles is None else titles
    assert _titles(text) == expected


def test_every_splitter_keeps_a_snippet_with_its_text():
    document = ParsedDocument(
        path=Path("setup.md"), content=NOTE, title="Setup", doc_type="markdown"
    )
    chunks = {chunk.heading: chunk.content for chunk in chunk_markdown(document)}
    context = dict(_markdown_sections(NOTE))
    company = {s.title: s.body for s in _sections_for_file(Path("setup.md"), NOTE)}
    wiki = {s.lstrip("# ").split("\n")[0]: s for s in _split_on_headings(NOTE) if s[0] == "#"}

    for sections in (chunks, context, company, wiki):
        assert "install the tools" not in sections
        assert "make setup" in sections["Setup"]
        assert "Then restart." in sections["Setup"]
        assert "Done." in sections["Next"]
    assert _markdown_title(Path("x.md"), NOTE) == "Setup"

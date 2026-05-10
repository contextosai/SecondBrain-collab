"""DailyLog — append-only markdown file under vault/daily/YYYY-MM-DD.md."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path


class DailyLog:
    """Manages a single vault/daily/YYYY-MM-DD.md file.

    The file is created on first append with a YAML frontmatter header.
    Sections are appended as markdown H2 blocks with a timestamp.

    Usage::

        log = DailyLog(vault_root=Path("vault"))
        log.append("heartbeat", "## Morning briefing\\n...")
        log.append("session", "Session ended at 18:00")
        text = log.read()
    """

    def __init__(self, vault_root: Path, date: date | None = None) -> None:
        self._vault_root = Path(vault_root)
        self._date = date or datetime.now(timezone.utc).date()

    @property
    def path(self) -> Path:
        return self._vault_root / "daily" / f"{self._date.isoformat()}.md"

    def exists(self) -> bool:
        return self.path.exists()

    def read(self) -> str:
        if not self.path.exists():
            return ""
        return self.path.read_text(encoding="utf-8")

    def append(self, section: str, content: str) -> None:
        """Append a named section to today's daily log.

        Creates the file with frontmatter if it doesn't exist yet.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        if not self.path.exists():
            header = (
                f"---\n"
                f"date: {self._date.isoformat()}\n"
                f"created_at: {ts}\n"
                f"---\n\n"
                f"# Daily Log — {self._date.isoformat()}\n\n"
            )
            self.path.write_text(header, encoding="utf-8")

        block = f"\n## {section} [{ts}]\n\n{content.strip()}\n"
        with self.path.open("a", encoding="utf-8") as f:
            f.write(block)

    def replace_section(self, section: str, content: str) -> None:
        """Replace an existing section (matched by H2 heading prefix), or append."""
        if not self.path.exists():
            self.append(section, content)
            return

        text = self.path.read_text(encoding="utf-8")
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        new_block = f"\n## {section} [{ts}]\n\n{content.strip()}\n"

        # Find any existing "## section [...]" block and replace it
        import re

        pattern = rf"\n## {re.escape(section)} \[.*?\]\n.*?(?=\n## |\Z)"
        replaced, count = re.subn(pattern, new_block, text, flags=re.DOTALL)
        if count:
            self.path.write_text(replaced, encoding="utf-8")
        else:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(new_block)

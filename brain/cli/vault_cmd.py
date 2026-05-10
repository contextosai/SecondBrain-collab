"""sb vault — vault management: stats, cleanup, retitling, and people sync.

Commands
--------
sb vault stats            show file counts and problems detected (read-only)
sb vault clean            dry-run: show what would change
sb vault clean --apply    rename hash files, archive re-ingested duplicates
sb vault sync-people      seed people graph from vault frontmatter + USER.md
sb vault sync-people -v   verbose: show every person upserted
"""

from __future__ import annotations

import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path

import typer
from rich.table import Table

from brain.cli._factory import console
from brain.config import get_vault_dir


# ---------------------------------------------------------------------------
# Frontmatter parser (no PyYAML dep needed here)
# ---------------------------------------------------------------------------

_FM_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
_KEY_RE = re.compile(r"^(\w[\w_]*):\s*(.*)$")


def _parse_frontmatter(text: str) -> dict:
    m = _FM_RE.match(text)
    if not m:
        return {}
    result: dict = {}
    for line in m.group(1).splitlines():
        km = _KEY_RE.match(line)
        if km:
            key, val = km.group(1), km.group(2).strip().strip('"')
            result[key] = val
    return result


# ---------------------------------------------------------------------------
# Filename helpers
# ---------------------------------------------------------------------------


def _extract_file_parts(name: str) -> tuple[str, str, str]:
    """Split 'YYYY-MM-DD_slug_shortid.md' → (date, slug, shortid).

    Falls back gracefully for non-standard names.
    """
    stem = name.removesuffix(".md")
    parts = stem.split("_")
    if len(parts) >= 3:
        return parts[0], "_".join(parts[1:-1]), parts[-1]
    if len(parts) == 2:
        return parts[0], parts[1], ""
    return stem, "", ""


_DATE_SLUG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_HASH_SLUG_RE = re.compile(r"^cap-[a-f0-9]{10,}")

# Words to ignore when extracting a title from raw content
_STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "but",
    "in",
    "on",
    "at",
    "to",
    "for",
    "of",
    "with",
    "by",
    "from",
    "is",
    "it",
    "this",
    "that",
    "was",
    "are",
    "be",
    "as",
    "we",
    "he",
    "she",
    "they",
    "you",
    "i",
    "me",
    "my",
    "our",
    "not",
    "no",
    "so",
    "if",
    "then",
    "what",
    "how",
    "when",
    "where",
    "who",
    "do",
    "did",
    "does",
    "will",
    "would",
    "can",
    "could",
    "should",
    "have",
    "has",
    "had",
    "just",
    "let",
    "say",
    "said",
    "going",
    "get",
    "got",
    "also",
    "its",
    "your",
    "their",
    "there",
    "here",
    "more",
    "some",
    "any",
    "all",
    "one",
    "two",
    "three",
    "think",
    "know",
    "want",
    "need",
    "make",
    "like",
    "well",
    "now",
    "okay",
    "right",
    "yeah",
    "yes",
    "ok",
    "good",
    "about",
    "from",
    "into",
    "over",
    "than",
    "them",
    "been",
    "being",
    "each",
    "much",
    "most",
    "such",
    "very",
    "same",
    "only",
    "both",
    "back",
    "take",
    "look",
    "even",
    "still",
    "come",
    "made",
    "also",
    "through",
    "after",
    "before",
    "between",
    "little",
    "come",
    "here",
    "there",
    "because",
    "different",
    "other",
    "another",
    "these",
    "those",
}


def _slugify(text: str, max_len: int = 40) -> str:
    """Convert text to a filesystem-safe slug."""
    slug = re.sub(r"[^\w\s-]", "", text.lower())
    slug = re.sub(r"[\s_-]+", "-", slug).strip("-")
    return slug[:max_len].rstrip("-")


def _extract_title_from_content(text: str, max_len: int = 50) -> str:
    """Extract a meaningful title from file content (no LLM required).

    Priority:
    1. First H1 heading that isn't a hash/capture name
    2. Top-4 most frequent non-stopword words (≥4 chars) from body text
    """
    # Strip frontmatter
    body = _FM_RE.sub("", text, count=1).strip()

    # Try first H1
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            # Skip hash-based titles like "cap aa3176873f32" or "cap-aa3176873f32"
            if not re.match(r"cap[\s-][a-f0-9]{6,}", title, re.IGNORECASE) and len(title) > 4:
                return title[:max_len]

    # Frequency-based fallback
    clean = re.sub(r"#+\s.*", "", body)  # remove headings
    clean = re.sub(r"\[.*?\]|\(.*?\)", "", clean)  # remove links
    words = re.findall(r"\b[a-zA-Z]{4,}\b", clean.lower())
    counts = Counter(w for w in words if w not in _STOPWORDS)
    top_words = [w for w, _ in counts.most_common(15) if len(w) >= 4][:4]
    if top_words:
        return " ".join(top_words)

    return "untitled"


# ---------------------------------------------------------------------------
# Vault scanner + classifier
# ---------------------------------------------------------------------------

# Words that appear in section headings / doc structure — not person names
_SECTION_WORDS = {
    "adapter",
    "agent",
    "agents",
    "agree",
    "architecture",
    "blueprint",
    "contract",
    "contracts",
    "criterion",
    "decide",
    "decision",
    "decisions",
    "discussion",
    "document",
    "driver",
    "drivers",
    "focus",
    "framework",
    "integration",
    "model",
    "needs",
    "notes",
    "now",
    "operating",
    "overview",
    "pilot",
    "plan",
    "platform",
    "profile",
    "proposal",
    "required",
    "requirement",
    "risk",
    "risks",
    "roadmap",
    "schedule",
    "solution",
    "strategy",
    "success",
    "summary",
    "system",
    "technical",
    "travel",
    "update",
    "value",
    "values",
    "we",
    "what",
    "how",
    "when",
    "where",
    "who",
    "why",
}


def _extract_names_llm(text: str, provider) -> list[str]:
    """Ask the LLM to extract all person names mentioned in the note body.

    Returns a deduplicated list of display-name strings.
    Falls back to empty list on any error.
    """
    # Strip frontmatter and keep only first 1500 chars to stay fast + cheap
    body = re.sub(r"^---\n.*?\n---\n?", "", text, flags=re.DOTALL).strip()
    if not body:
        return []
    snippet = body[:1500]

    prompt = (
        "You are a named-entity extractor. From the text below, list every PERSON's "
        "full name (first + last at minimum). Return ONLY a JSON array of strings, "
        'e.g. ["Alice Smith", "Bob Jones"]. If there are no people, return []. '
        "Do NOT include company names, product names, or headings.\n\n"
        f"TEXT:\n{snippet}"
    )
    try:
        resp = provider.generate([{"role": "user", "content": prompt}], tools=[])
        raw = resp.text.strip()
        # Extract JSON array
        m = re.search(r"\[.*?\]", raw, re.DOTALL)
        if not m:
            return []
        import json as _json

        names = _json.loads(m.group())
        filtered: list[str] = []
        seen: set[str] = set()
        for value in names:
            if not isinstance(value, str):
                continue
            name = value.strip()
            key = name.lower()
            if not name or key in seen or not _is_person_name(name):
                continue
            seen.add(key)
            filtered.append(name)
        return filtered
    except Exception:
        return []


def _is_person_name(name: str) -> bool:
    """Return True only if name looks like a real person name.

    Rejects section headings, single generic words, and non-title-case strings.
    """
    name = name.strip()
    if not name or len(name) < 3:
        return False
    words = name.split()
    # Must have at least 2 words (first + last name)
    if len(words) < 2:
        return False
    # Every word must start with a capital letter
    if not all(w[0].isupper() for w in words if w):
        return False
    # None of the words should be known section-header words
    if any(w.lower() in _SECTION_WORDS for w in words):
        return False
    return True


_SKIP_DIRS = {
    ".archive",
    ".experiments",
    ".datasets",
    "_prompts",
    "daily",
    "wiki",
    "raw",
    "meetings",
    "transcripts",
}


def _iter_vault_note_paths(vault_root: Path) -> list[Path]:
    paths: list[Path] = []
    for path in sorted(vault_root.rglob("*.md")):
        rel = path.relative_to(vault_root)
        if any(part in _SKIP_DIRS or part.startswith(".") for part in rel.parts):
            continue
        if len(rel.parts) == 1:
            continue
        paths.append(path)
    return paths


def _scan_vault(vault_root: Path) -> list[dict]:
    """Scan vault .md files and return a list of file metadata dicts."""
    result = []
    for path in _iter_vault_note_paths(vault_root):
        rel = path.relative_to(vault_root)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            fm = _parse_frontmatter(text)
            date_str, slug, shortid = _extract_file_parts(path.name)
            result.append(
                {
                    "path": path,
                    "rel": str(rel),
                    "date": date_str,
                    "slug": slug,
                    "shortid": shortid,
                    "note_id": fm.get("note_id", ""),
                    "note_type": fm.get("note_type", ""),
                    "created_at": fm.get("created_at", ""),
                    "text": text,
                    "action": None,  # "archive" | "retitle" | None
                    "reason": "",
                    "new_name": None,
                }
            )
        except Exception:
            continue
    return result


def _scan_and_classify(vault_root: Path) -> list[dict]:
    return _classify(_scan_vault(vault_root))


def _partition_classified_files(files: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    to_archive = [item for item in files if item["action"] == "archive"]
    to_retitle = [item for item in files if item["action"] == "retitle"]
    clean_files = [item for item in files if not item["action"]]
    return to_archive, to_retitle, clean_files


def _classify(files: list[dict]) -> list[dict]:
    """Tag each file with an action."""

    # Pass 1 — RE_INGESTED: slug starts with the SAME date as the filename's date
    for f in files:
        if not f["slug"]:
            continue
        if _DATE_SLUG_RE.match(f["slug"]):
            slug_date = f["slug"][:10]
            if slug_date == f["date"]:
                f["action"] = "archive"
                f["reason"] = "re-ingested duplicate (slug date = file date)"

    # Pass 2 — HASH_NAMED: slug matches cap-[hex]
    for f in files:
        if f["action"]:
            continue
        if _HASH_SLUG_RE.match(f["slug"]):
            title = _extract_title_from_content(f["text"])
            new_slug = _slugify(title)
            if not new_slug or new_slug == "untitled":
                new_slug = f"transcript-{f['shortid']}"
            f["action"] = "retitle"
            f["reason"] = f"hash name → '{title[:35]}'"
            f["new_name"] = f"{f['date']}_{new_slug}_{f['shortid']}.md"

    # Pass 3 — DUPLICATE: same (parent_dir, slug) across multiple files → keep newest
    slug_groups: dict = defaultdict(list)
    for f in files:
        if f["action"]:
            continue
        key = (f["path"].parent, f["slug"])
        slug_groups[key].append(f)

    for (parent, slug), group in slug_groups.items():
        if len(group) <= 1:
            continue
        # Sort: newest created_at first (ISO strings sort lexicographically)
        group.sort(key=lambda x: x["created_at"] or x["path"].name, reverse=True)
        for dup in group[1:]:
            dup["action"] = "archive"
            dup["reason"] = f"slug duplicate — keeping {group[0]['path'].name}"

    return files


# ---------------------------------------------------------------------------
# Apply actions
# ---------------------------------------------------------------------------


def _apply(files: list[dict], vault_root: Path, *, dry_run: bool) -> dict:
    archive_dir = vault_root / ".archive"
    counts = {"archived": 0, "retitled": 0, "skipped": 0, "errors": 0}

    if not dry_run:
        archive_dir.mkdir(exist_ok=True)

    for f in files:
        if not f["action"]:
            continue
        try:
            if f["action"] == "archive":
                dest = archive_dir / f["path"].name
                if not dry_run:
                    shutil.move(str(f["path"]), str(dest))
                counts["archived"] += 1

            elif f["action"] == "retitle":
                new_name = f["new_name"]
                if not new_name:
                    counts["skipped"] += 1
                    continue
                dest = f["path"].parent / new_name
                # Avoid overwriting an existing file
                if dest.exists() and not dry_run:
                    base = dest.stem
                    dest = f["path"].parent / f"{base}_r.md"
                if not dry_run:
                    f["path"].rename(dest)
                counts["retitled"] += 1

        except Exception as e:
            counts["errors"] += 1
            console.print(f"[red]Error on {f['rel']}: {e}[/red]")

    return counts


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------


def register(app: typer.Typer) -> None:
    vault_app = typer.Typer(help="Vault management — stats, cleanup, and retitling.")
    app.add_typer(vault_app, name="vault")

    @vault_app.command("stats")
    def stats() -> None:
        """Show vault file counts and detected problems (read-only)."""
        vault_root = get_vault_dir()
        with console.status("Scanning vault..."):
            classified = _scan_and_classify(vault_root)

        total = len(classified)
        ok = sum(1 for f in classified if not f["action"])
        to_archive = sum(1 for f in classified if f["action"] == "archive")
        to_retitle = sum(1 for f in classified if f["action"] == "retitle")

        # Type breakdown
        type_counts: Counter = Counter(f["note_type"] or "unknown" for f in classified)

        table = Table(title=f"Vault — {vault_root}", show_header=True)
        table.add_column("Status", style="bold")
        table.add_column("Count", justify="right")
        table.add_row("[green]Clean[/green]", str(ok))
        table.add_row("[yellow]To retitle (hash name)[/yellow]", str(to_retitle))
        table.add_row("[red]To archive (duplicate/re-ingested)[/red]", str(to_archive))
        table.add_row("Total", str(total))
        console.print(table)

        if type_counts:
            t2 = Table(title="By note type")
            t2.add_column("Type")
            t2.add_column("Count", justify="right")
            for nt, cnt in sorted(type_counts.items(), key=lambda x: -x[1]):
                t2.add_row(nt, str(cnt))
            console.print(t2)

        if to_archive or to_retitle:
            console.print(
                "\n[yellow]Run `sb vault clean` to preview changes, "
                "`sb vault clean --apply` to execute.[/yellow]"
            )

    @vault_app.command("clean")
    def clean(
        apply: bool = typer.Option(
            False, "--apply", help="Actually rename/archive (default is dry-run)"
        ),
        verbose: bool = typer.Option(
            False, "--verbose", "-v", help="Show all files including clean ones"
        ),
    ) -> None:
        """Clean vault: archive duplicate/re-ingested files and retitle hash-named files.

        Runs as a dry-run by default — use --apply to make changes.
        Archived files are moved to vault/.archive/ (never deleted).

        Examples::

            sb vault clean             # preview what would change
            sb vault clean --apply     # apply all changes
            sb vault clean -v          # show all files (including clean)
        """
        vault_root = get_vault_dir()

        with console.status("Scanning vault..."):
            classified = _scan_and_classify(vault_root)

        to_archive, to_retitle, clean_files = _partition_classified_files(classified)

        if not to_archive and not to_retitle:
            console.print("[green]Vault is already clean — nothing to do.[/green]")
            return

        # Preview table
        label = "Changes applied" if apply else "Dry-run (add --apply to execute)"
        table = Table(title=label, show_header=True)
        table.add_column("Action", style="bold", width=10)
        table.add_column("File", width=55)
        table.add_column("Reason / New name")

        for f in to_retitle:
            table.add_row(
                "[yellow]RETITLE[/yellow]",
                f["rel"],
                f.get("new_name") or f["reason"],
            )
        for f in to_archive:
            table.add_row(
                "[red]ARCHIVE[/red]",
                f["rel"],
                f["reason"],
            )
        if verbose:
            for f in clean_files:
                table.add_row("[green]OK[/green]", f["rel"], "")

        console.print(table)
        console.print(
            f"\n[bold]{len(to_retitle)}[/bold] retitle  |  "
            f"[bold]{len(to_archive)}[/bold] archive  |  "
            f"[bold]{len(clean_files)}[/bold] clean"
        )

        if not apply:
            console.print("\n[dim]Add --apply to execute these changes.[/dim]")
            return

        counts = _apply(classified, vault_root, dry_run=False)
        console.print(
            f"\n[green]Done:[/green] "
            f"{counts['retitled']} retitled, "
            f"{counts['archived']} archived, "
            f"{counts['errors']} errors."
        )
        if counts["archived"]:
            console.print(f"[dim]Archived files are in: {vault_root}/.archive/[/dim]")

    @vault_app.command("sync-people")
    def sync_people(
        verbose: bool = typer.Option(False, "--verbose", "-v", help="Show each person upserted"),
    ) -> None:
        """Seed the people graph from vault frontmatter and USER.md.

        Sources (in priority order):
          1. vault/USER.md — you, as the self-node
          2. note text mentions — recorded as evidence/candidates, not canonical people
          3. meeting notes — full action/participant extraction via PeopleGraphService

        Idempotent — safe to run repeatedly.

        Examples::

            sb vault sync-people        # sync all sources
            sb vault sync-people -v     # show every person upserted
        """
        from brain.cli._factory import get_people_graph_service, get_settings
        from brain.cli._helpers import _get_provider
        from brain.profile.model import load_profile

        vault_root = get_vault_dir()
        svc = get_people_graph_service()
        settings = get_settings()
        provider = _get_provider(settings)
        counts = {
            "self": 0,
            "resolved_mentions": 0,
            "candidate_mentions": 0,
            "from_meetings": 0,
            "errors": 0,
        }
        seen_names: set[str] = set()

        # ── 0. Purge stale / garbage entries before re-seeding ─────────────
        prune_result = svc.people_prune(apply=True, limit=5000)
        if prune_result["deleted_people"]:
            console.print(
                "[dim]Purged "
                f"{prune_result['deleted_people']} stale person(s), "
                f"{prune_result['deleted_graph_nodes']} graph node(s), "
                f"{prune_result['deleted_graph_edges']} graph edge(s).[/dim]"
            )

        # ── 1. Self-node from USER.md ──────────────────────────────────────
        profile = load_profile(vault_root)
        if profile.name:
            result = svc.people_upsert(
                display_name=profile.name,
                email=profile.email or None,
                team=profile.team or None,
                timezone=profile.timezone or None,
                accounts=dict(profile.accounts or {}),
                preferences=dict(profile.preferences or {}),
                source_kind="self_profile",
                source_ref=str(vault_root / "USER.md"),
                source_confidence=1.0,
            )
            counts["self"] = 1
            seen_names.add(profile.name.lower().strip())
            if verbose:
                console.print(
                    f"[cyan]SELF[/cyan]  {result['display_name']}  id={result['person_id']}"
                )

        # ── 2. Scan vault files for people: frontmatter + meeting sync ─────
        for path in _iter_vault_note_paths(vault_root):
            rel = path.relative_to(vault_root)

            try:
                text = path.read_text(encoding="utf-8", errors="replace")
                fm = _parse_frontmatter(text)
                note_type = fm.get("note_type", "")
                source_ref = str(path)

                # LLM-extract people from the full note text
                names = _extract_names_llm(text, provider)

                for name in names:
                    key = name.lower().strip()
                    if key in seen_names:
                        continue
                    seen_names.add(key)
                    try:
                        result = svc.ingest_person_mention(
                            name,
                            source_kind="vault_note",
                            source_ref=source_ref,
                            source_context=str(rel),
                        )
                        if result["linked"]:
                            counts["resolved_mentions"] += 1
                            if verbose:
                                console.print(
                                    f"[green]NOTE[/green]  {result['display_name']}  "
                                    f"← {rel}  id={result['person_id']}"
                                )
                        elif result["queued_candidate"]:
                            counts["candidate_mentions"] += 1
                            if verbose:
                                console.print(f"[yellow]CAND[/yellow]  {name}  ← {rel}")
                        elif verbose:
                            console.print(f"[dim]SKIP[/dim]  {name}  ← {rel}")
                    except Exception as e:
                        counts["errors"] += 1
                        if verbose:
                            console.print(f"[red]ERR[/red] {name}: {e}")

                # Meeting notes: full action + participant extraction
                if note_type == "meeting":
                    try:
                        result = svc.sync_from_meeting_note(
                            path,
                            meeting_title=fm.get("note_id", path.stem),
                            meeting_date=fm.get("created_at", "")[:10] or None,
                        )
                        counts["from_meetings"] += result.get("linked_owners", 0)
                        if verbose and result.get("action_count", 0):
                            console.print(
                                f"[blue]MTG[/blue]   {rel}  "
                                f"actions={result['action_count']}  "
                                f"linked={result['linked_owners']}"
                            )
                    except Exception as e:
                        counts["errors"] += 1
                        if verbose:
                            console.print(f"[red]ERR[/red] meeting {rel}: {e}")

            except Exception as e:
                counts["errors"] += 1
                if verbose:
                    console.print(f"[red]ERR[/red] {rel}: {e}")

        # ── Summary ────────────────────────────────────────────────────────
        total = counts["self"] + counts["resolved_mentions"]
        console.print(
            f"\n[green]People graph seeded:[/green] "
            f"{counts['self']} self  |  "
            f"{counts['resolved_mentions']} note mentions linked  |  "
            f"{counts['candidate_mentions']} note candidates queued  |  "
            f"{counts['from_meetings']} meeting owners linked  |  "
            f"{counts['errors']} errors"
        )
        console.print(f"[dim]Total canonical people touched: {total}[/dim]")
        console.print("[dim]Run `sb identity people-search` to browse the graph.[/dim]")

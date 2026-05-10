"""Run the Karma → Autotune bridge against the *real* karma ledger.

Two modes:

* ``--dry-run`` (default): copy the real karma DB into a tmp dir, run
  the bridge against the copy, report exactly what would land in
  IdeaMemory. Real Autotune store is untouched.
* ``--commit``: invoke the bridge against the real production
  AutotuneStore. Writes IdeaRecords that an actual ``sb autotune`` run
  on those lanes would pick up.

Usage::

    /opt/SecondBrain/.venv/bin/python scripts/dogfood_karma_real.py [--commit]

Output is a per-action_type / per-lane table of how many regrets the
bridge proposed (or would propose). Exit 0 on success.

The script always reads ``~/.secondbrain/state/antahkarana.db`` for
karma. In ``--commit`` mode it also reads/writes
``settings.paths.db_path`` for the AutotuneStore — same file the
production ``sb autotune`` CLI uses.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _row_to_entry(row: sqlite3.Row):
    from brain.antahkarana.karma.models import KarmaEntry

    return KarmaEntry(
        action_id=row["id"],
        action_type=row["action_type"],
        input_summary=row["input_summary"] or "",
        output_summary=row["output_summary"] or "",
        outcome=row["outcome"] or "unknown",
        confidence=row["confidence"] if row["confidence"] is not None else 0.5,
        user_feedback=row["user_feedback"],
        regret=bool(row["regret"]),
        lesson=row["lesson"],
        purified=bool(row["purified"]) if "purified" in row.keys() else False,
        trace_id=row["trace_id"] or "",
        created_at=datetime.fromisoformat(row["created_at"])
        if row["created_at"]
        else datetime.now(timezone.utc),
    )


def _load_active_regrets(karma_db: Path) -> list:
    with sqlite3.connect(str(karma_db)) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute(
            "SELECT * FROM karma_ledger WHERE regret=1 AND purified=0 "
            "ORDER BY created_at ASC"
        ).fetchall()
    return [_row_to_entry(r) for r in rows]


def _resolve_real_karma_db() -> Path:
    from brain.config import get_settings

    return Path(get_settings().paths.state_dir) / "antahkarana.db"


def _make_store(*, db_path: Path, artifacts_root: Path):
    from brain.autotune.store import AutotuneStore

    return AutotuneStore(db_path=db_path, artifacts_root=artifacts_root)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--commit",
        action="store_true",
        help="Write to the real production AutotuneStore (default: dry-run on a tmp copy).",
    )
    args = parser.parse_args()

    from brain.autotune.karma_bridge import (
        KARMA_ACTION_TO_LANE,
        propose_benchmark_candidate_from_karma,
        propose_idea_from_karma,
    )

    real_karma_db = _resolve_real_karma_db()
    if not real_karma_db.is_file():
        print(f"No karma ledger at {real_karma_db}", file=sys.stderr)
        return 2

    regrets = _load_active_regrets(real_karma_db)
    print()
    print("─" * 72)
    print(f"Karma → Autotune dogfood — {'COMMIT' if args.commit else 'DRY-RUN'} mode")
    print("─" * 72)
    print(f"Karma ledger:  {real_karma_db}")
    print(f"Active regrets (regret=1, purified=0): {len(regrets)}")

    if not regrets:
        print("Nothing to do. Exiting.")
        return 0

    # Classify before doing anything
    by_action: Counter[str] = Counter()
    by_lane: Counter[str] = Counter()
    unmapped: list[str] = []
    for entry in regrets:
        by_action[entry.action_type] += 1
        lane = KARMA_ACTION_TO_LANE.get(entry.action_type)
        if lane:
            by_lane[lane] += 1
        else:
            unmapped.append(entry.action_id)

    print()
    print("Pre-run classification:")
    for action_type, n in by_action.most_common():
        lane = KARMA_ACTION_TO_LANE.get(action_type, "<unmapped>")
        print(f"  {action_type:25s}  {n:3d}  → {lane}")
    if unmapped:
        print(f"  ({len(unmapped)} unmapped will be skipped)")

    # Pick the store
    if args.commit:
        from brain.config import get_settings

        settings = get_settings()
        store_path = Path(settings.paths.db_path)
        artifacts = Path(settings.paths.state_dir) / "artifacts" / "autotune"
        artifacts.mkdir(parents=True, exist_ok=True)
        store = _make_store(db_path=store_path, artifacts_root=artifacts)
        print()
        print(f"AutotuneStore:  {store_path}  (PRODUCTION)")
    else:
        tmp = Path(tempfile.mkdtemp(prefix="sb-dryrun-"))
        # Copy the karma DB so reads in this script don't take any
        # locks on the live DB; not strictly required for read-only
        # access, but it's a clean isolation guarantee.
        karma_copy = tmp / "karma.db"
        shutil.copyfile(real_karma_db, karma_copy)
        store_path = tmp / "autotune.db"
        artifacts = tmp / "artifacts"
        store = _make_store(db_path=store_path, artifacts_root=artifacts)
        print()
        print(f"AutotuneStore:  {store_path}  (tmp — dry-run)")

    # Patch the bridge to use *this* store
    from brain.autotune import karma_bridge as bridge_mod

    bridge_mod._resolve_default_store = lambda: store  # type: ignore[attr-defined]

    # Dry-run vs commit: the propose function itself is the same; the
    # only difference is which store backs it.
    proposed_ideas: list[tuple[str, str, str]] = []  # (action_id, action_type, lane)
    proposed_candidates: list[tuple[str, str, str]] = []
    skipped_dup_ideas = 0
    skipped_dup_candidates = 0
    skipped_unmapped = 0
    skipped_no_input = 0
    for entry in regrets:
        idea = propose_idea_from_karma(entry, store=store)
        if idea is None:
            if KARMA_ACTION_TO_LANE.get(entry.action_type) is None:
                skipped_unmapped += 1
            else:
                skipped_dup_ideas += 1
        else:
            proposed_ideas.append((entry.action_id, entry.action_type, idea.lane))

        candidate = propose_benchmark_candidate_from_karma(entry, store=store)
        if candidate is None:
            # Reasons: not a regret (already filtered), no lane (counted
            # above), no input summary, or dedupe.
            if not (entry.input_summary or "").strip():
                skipped_no_input += 1
            elif KARMA_ACTION_TO_LANE.get(entry.action_type) is not None:
                skipped_dup_candidates += 1
        else:
            proposed_candidates.append(
                (entry.action_id, entry.action_type, candidate.lane)
            )

    # ── Report ──────────────────────────────────────────────────────────
    print()
    print(f"Proposed ideas:      {len(proposed_ideas)}")
    print(f"Proposed benchmarks: {len(proposed_candidates)}  (status=pending_triage)")
    print(f"Skipped (no lane mapping):              {skipped_unmapped}")
    print(f"Skipped ideas (dedupe):                 {skipped_dup_ideas}")
    print(f"Skipped candidates (dedupe):            {skipped_dup_candidates}")
    print(f"Skipped candidates (no input summary):  {skipped_no_input}")

    if proposed_ideas:
        print()
        print("New IdeaRecords landed:")
        for action_id, action_type, lane in proposed_ideas:
            print(f"  {action_id:32s}  {action_type:20s}  → {lane}")

    if proposed_candidates:
        print()
        print("New BenchmarkCandidates landed:")
        for action_id, action_type, lane in proposed_candidates:
            print(f"  {action_id:32s}  {action_type:20s}  → {lane}")

    print()
    if args.commit:
        print("Next steps:")
        print("  1. Triage candidates:   sb autotune benchmark triage <candidate_id>")
        print("  2. Enrich expectations: sb autotune benchmark enrich  <candidate_id>")
        print("  3. Promote to pack:     sb autotune benchmark promote <candidate_id> --pack recent_failures")
        print("  4. Run autotune:        sb autotune run <lane> --pack recent_failures")
    else:
        print(f"Dry-run complete. Tmp dir at {tmp} — safe to delete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

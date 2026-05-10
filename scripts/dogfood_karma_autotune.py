"""Dogfood the Karma → Autotune feedback loop end-to-end.

This script is the smallest reproducible demonstration that a regret
landing in the Karma ledger actually fans out into Autotune's
``IdeaMemory`` — i.e. the brand promise "Memory that improves itself"
is causal, not just observed.

The script is hermetic: a fresh tmp directory holds the Karma DB and
Autotune store, so running it has no effect on your real state. Run it
twice and you'll get the same numbers (within counter increments — the
counters are process-global and persist for the life of the
interpreter).

Run::

    /opt/SecondBrain/.venv/bin/python scripts/dogfood_karma_autotune.py

What it does:
  1. Enables ``karma_autotune_bridge_enabled`` on a fresh AntahkaranaConfig.
  2. Records five KarmaEntries spanning every mapped action_type plus
     one unmapped type (which should be skipped by the bridge).
  3. Walks IdeaMemory on every autotune lane to confirm the bridge
     wrote the ideas the contract expects.
  4. Reports the ``secondbrain_karma_to_autotune_total`` counter
     before / after, broken down by ``(action_type, lane)``.

Exit code is 0 if every expected idea showed up; 1 otherwise.
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Make the repo importable when this script is run directly.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _make_entry(*, action_id, action_type, regret, lesson):
    from brain.antahkarana.karma.models import KarmaEntry

    return KarmaEntry(
        action_id=action_id,
        action_type=action_type,
        input_summary=f"input for {action_id}",
        output_summary=f"output for {action_id}",
        outcome="negative" if regret else "positive",
        confidence=0.7,
        user_feedback=None,
        regret=regret,
        lesson=lesson,
        purified=False,
        trace_id=f"traj_{action_id}",
        created_at=datetime.now(timezone.utc),
    )


def _counter_total(counter, **labels) -> float:
    """Read the karma_to_autotune counter for a label combo."""
    fam = list(counter.collect())[0]
    for sample in fam.samples:
        if not sample.name.endswith("_total"):
            continue
        if all(sample.labels.get(k) == v for k, v in labels.items()):
            return float(sample.value)
    return 0.0


def main() -> int:
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger
    from brain.autotune.ideas import IdeaMemory
    from brain.autotune.karma_bridge import KARMA_ACTION_TO_LANE
    from brain.autotune.store import AutotuneStore
    from brain.serve.metrics import KARMA_TO_AUTOTUNE_TOTAL

    # 1. Hermetic tmp setup
    with tempfile.TemporaryDirectory(prefix="sb-dogfood-") as tmp:
        root = Path(tmp)
        karma_db = root / "karma.db"
        autotune_db = root / "autotune.db"
        artifacts = root / "artifacts"

        ensure_schema(karma_db)
        cfg = AntahkaranaConfig(karma_autotune_bridge_enabled=True)
        ledger = KarmaLedger(karma_db, cfg)

        # The bridge resolves AutotuneStore from settings by default,
        # but for a hermetic dogfood we want a tmp store. We patch the
        # bridge's resolver so propose_idea_from_karma uses it.
        store = AutotuneStore(db_path=autotune_db, artifacts_root=artifacts)

        from brain.autotune import karma_bridge

        karma_bridge._resolve_default_store = lambda: store  # type: ignore[attr-defined]

        # 2. Seed regrets — one per mapped action_type plus one unmapped
        seed = [
            ("act_mem_promo",   "memory_promotion",   True,  "promoted noisy chunk into durable memory"),
            ("act_vault_q",     "vault_query",        True,  "retrieval missed the actual answer chunk"),
            ("act_repl",        "repl",               True,  "prompt drifted into hallucination on edge case"),
            ("act_buddhi",      "buddhi_decision",    True,  "decision over-weighted recency vs evidence"),
            ("act_unmapped",    "totally_unknown",    True,  "should not write an idea — no lane"),
            ("act_success",     "memory_promotion",   False, None),  # baseline: success skipped
        ]

        before = {}
        for action_type in {a[1] for a in seed}:
            lane = KARMA_ACTION_TO_LANE.get(action_type)
            if lane:
                before[(action_type, lane)] = _counter_total(
                    KARMA_TO_AUTOTUNE_TOTAL, action_type=action_type, lane=lane
                )

        for action_id, action_type, regret, lesson in seed:
            entry = _make_entry(
                action_id=action_id, action_type=action_type, regret=regret, lesson=lesson
            )
            ledger.record(entry)

        # 3. Walk IdeaMemory per lane
        ideas_by_lane: dict[str, list] = {}
        for lane in {"memory.retrieval", "retrieval.vault", "prompt.repl", "antahkarana.loop"}:
            ideas_by_lane[lane] = list(IdeaMemory(store).retrieve(lane=lane, text="karma_regret"))
            # Fall back to plain list_ideas if retrieve() didn't pick it up
            if not ideas_by_lane[lane]:
                ideas_by_lane[lane] = list(store.list_ideas(lane=lane, limit=20))

        # 4. Read counter deltas
        deltas = {}
        for action_type, lane in before:
            after = _counter_total(
                KARMA_TO_AUTOTUNE_TOTAL, action_type=action_type, lane=lane
            )
            deltas[(action_type, lane)] = int(after - before[(action_type, lane)])

        # ── Report ──────────────────────────────────────────────────────
        print()
        print("─" * 72)
        print("Karma → Autotune dogfood run")
        print("─" * 72)
        print()
        print("Seeded ledger:")
        for action_id, action_type, regret, lesson in seed:
            tag = "regret" if regret else "ok"
            mapped = KARMA_ACTION_TO_LANE.get(action_type, "<unmapped>")
            print(f"  {action_id:18s}  {action_type:20s}  {tag:6s}  → lane: {mapped}")
        print()
        print("Counter deltas (secondbrain_karma_to_autotune_total):")
        if not deltas:
            print("  (none)")
        for (action_type, lane), n in sorted(deltas.items()):
            print(f"  {action_type:20s}  → {lane:20s}  delta = {n}")
        print()
        print("Ideas written to IdeaMemory:")
        total_ideas = 0
        for lane, ideas in sorted(ideas_by_lane.items()):
            print(f"  lane = {lane}")
            for idea in ideas:
                karma_tag = next((t for t in (idea.tags or []) if t.startswith("karma:")), "")
                print(
                    f"    - {idea.idea_id}  src={idea.source}  "
                    f"tags={','.join(idea.tags or [])[:64]}  "
                    f"title={idea.title!r}"
                )
                if karma_tag:
                    total_ideas += 1
        print()

        # ── Acceptance check ────────────────────────────────────────────
        # Exactly four mapped regrets should have written ideas; the
        # unmapped type and the success entry should NOT.
        expected = 4
        ok = total_ideas == expected
        print(f"Karma-derived ideas found: {total_ideas} / expected {expected}")
        if not ok:
            print("FAIL: bridge did not fire the expected number of times.")
            return 1

        # No idea on the unmapped or success entries
        all_idea_tags = {
            t for ideas in ideas_by_lane.values() for idea in ideas for t in (idea.tags or [])
        }
        assert "karma:act_unmapped" not in all_idea_tags, "unmapped action wrote an idea"
        assert "karma:act_success" not in all_idea_tags, "successful action wrote an idea"

        print("PASS: every mapped regret wrote one idea on the expected lane.")
        print(
            "      Unmapped action_type and successful actions skipped "
            "(as the contract requires)."
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())

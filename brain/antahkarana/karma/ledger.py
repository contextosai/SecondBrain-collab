"""Karma layer — action-outcome ledger with learning loop."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import get_connection
from brain.antahkarana.karma.models import KarmaEntry, KarmaNextAction
from brain.antahkarana.prompting import complete_json_prompt

log = logging.getLogger(__name__)


class KarmaLedger:
    """Persistent action-outcome ledger (LayerHandler)."""

    layer_id = LayerID.KARMA

    def __init__(self, db_path: Path | str, config: AntahkaranaConfig) -> None:
        self._db_path = str(db_path)
        self._config = config

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _conn(self):
        """Return a WAL-mode connection context manager."""
        return get_connection(self._db_path)

    def _row_to_entry(self, row: sqlite3.Row) -> KarmaEntry:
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

    def _row_to_action(self, row: sqlite3.Row) -> KarmaNextAction:
        return KarmaNextAction(
            id=row["id"],
            karma_id=row["karma_id"],
            description=row["description"],
            status=row["status"] or "pending",
            due_date=row["due_date"],
            goal_id=row["goal_id"],
            source=row["source"] or "reflection",
            created_at=datetime.fromisoformat(row["created_at"])
            if row["created_at"]
            else datetime.now(timezone.utc),
            completed_at=datetime.fromisoformat(row["completed_at"])
            if row["completed_at"]
            else None,
        )

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def record(self, entry: KarmaEntry) -> None:
        """Insert a KarmaEntry into the karma_ledger table."""
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO karma_ledger
                   (id, action_type, input_summary, output_summary,
                    outcome, confidence, user_feedback, regret, lesson,
                    purified, trace_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    entry.action_id,
                    entry.action_type,
                    entry.input_summary,
                    entry.output_summary,
                    entry.outcome,
                    entry.confidence,
                    entry.user_feedback,
                    1 if entry.regret else 0,
                    entry.lesson,
                    1 if entry.purified else 0,
                    entry.trace_id,
                    entry.created_at.isoformat(),
                ),
            )
            conn.commit()

        # Surface to Prometheus so the cognitive uplift dashboard can
        # show what fraction of decisions have measured outcomes.
        # Best-effort — never block the ledger write on observability.
        try:
            from brain.serve.metrics import record_karma_outcome

            record_karma_outcome(entry.outcome or "pending")
        except Exception:  # noqa: BLE001
            pass

        # Closes the loop: a regret on a known action_type fans out to
        # Autotune as both *direction* (an IdeaRecord — what to try) and
        # *fixture* (a BenchmarkCandidate — how to measure success).
        # Gated on ``karma_autotune_bridge_enabled`` (default off) so
        # the change is opt-in until adopters have Autotune configured.
        if getattr(entry, "regret", False) and getattr(
            self._config, "karma_autotune_bridge_enabled", False
        ):
            try:
                from brain.autotune.karma_bridge import (
                    propose_benchmark_candidate_from_karma,
                    propose_idea_from_karma,
                )

                propose_idea_from_karma(entry)
                propose_benchmark_candidate_from_karma(entry)
            except Exception:  # noqa: BLE001 — never block on autotune internals
                log.debug("karma: autotune bridge failed", exc_info=True)

    def get_recent(self, limit: int = 20) -> list[KarmaEntry]:
        """Return the most recent ledger entries."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM karma_ledger ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_entry(r) for r in rows]

    def get_lessons(self) -> list[KarmaEntry]:
        """Return entries where a lesson has been recorded."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM karma_ledger WHERE lesson IS NOT NULL ORDER BY created_at DESC",
            ).fetchall()
            return [self._row_to_entry(r) for r in rows]

    def get_regrets(self, limit: int | None = None) -> list[KarmaEntry]:
        """Return entries marked as regrets that are unpurified (Prarabdha/Active Destiny)."""
        with self._conn() as conn:
            cur = conn.execute("PRAGMA table_info(karma_ledger)")
            columns = {r[1] for r in cur.fetchall()}
            if "purified" in columns:
                query = "SELECT * FROM karma_ledger WHERE regret = 1 AND purified = 0 ORDER BY created_at DESC"  # noqa: E501
            else:
                query = "SELECT * FROM karma_ledger WHERE regret = 1 ORDER BY created_at DESC"
            if limit is not None:
                query = f"{query} LIMIT ?"
                rows = conn.execute(query, (limit,)).fetchall()
            else:
                rows = conn.execute(query).fetchall()
            return [self._row_to_entry(r) for r in rows]

    def get_sanchit_karmas(self) -> list[KarmaEntry]:
        """Return all historical regrets and lessons, including purified ones (Sanchit)."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM karma_ledger WHERE regret = 1 OR lesson IS NOT NULL ORDER BY created_at DESC",  # noqa: E501
            ).fetchall()
            return [self._row_to_entry(r) for r in rows]

    def chittashuddhi_purify(
        self, recent_limit: int = 10, confidence_threshold: float = 0.8
    ) -> bool:
        """Purify the oldest regret if recent karmas are overwhelmingly positive.

        Evaluates the last `recent_limit` actions. If a high majority are successful
        with strong confidence, marks the oldest unpurified regret as purified.
        Returns True if a purification event occurred.
        """
        with self._conn() as conn:
            cur = conn.execute("PRAGMA table_info(karma_ledger)")
            if "purified" not in {r[1] for r in cur.fetchall()}:
                return False

            recent = conn.execute(
                "SELECT outcome, confidence FROM karma_ledger ORDER BY created_at DESC LIMIT ?",
                (recent_limit,),
            ).fetchall()

            if len(recent) < recent_limit:
                return False

            successes = sum(1 for r in recent if r["outcome"] == "success")
            avg_conf = sum(r["confidence"] or 0.5 for r in recent) / recent_limit

            if successes >= (recent_limit * 0.8) and avg_conf >= confidence_threshold:
                oldest_regret = conn.execute(
                    "SELECT id FROM karma_ledger WHERE regret = 1 AND purified = 0 ORDER BY created_at ASC LIMIT 1"  # noqa: E501
                ).fetchone()

                if oldest_regret:
                    conn.execute(
                        "UPDATE karma_ledger SET purified = 1 WHERE id = ?",
                        (oldest_regret["id"],),
                    )
                    conn.commit()
                    log.info(
                        "chittashuddhi: purified regret %s due to positive karma streak",
                        oldest_regret["id"],
                    )
                    return True
            return False

    def mark_regret(self, action_id: str, lesson: str) -> None:
        """Mark an action as a regret and attach a lesson."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE karma_ledger SET regret = 1, lesson = ? WHERE id = ?",
                (lesson, action_id),
            )
            conn.commit()

    def purify_regrets_for_action_type(self, action_type: str) -> int:
        """Mark active regrets for an action type as purified."""
        with self._conn() as conn:
            cur = conn.execute(
                """UPDATE karma_ledger
                   SET purified = 1
                   WHERE regret = 1
                     AND COALESCE(purified, 0) = 0
                     AND action_type = ?""",
                (action_type,),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def add_feedback(self, action_id: str, feedback: str) -> None:
        """Attach user feedback to an action."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE karma_ledger SET user_feedback = ? WHERE id = ?",
                (feedback, action_id),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # next-action API — close real loops
    # ------------------------------------------------------------------

    def create_next_action(
        self,
        karma_id: str,
        description: str,
        *,
        source: str = "reflection",
        due_date: str | None = None,
        goal_id: str | None = None,
    ) -> KarmaNextAction:
        """Create a concrete next-action from a karma entry."""
        action = KarmaNextAction(
            id=uuid.uuid4().hex[:16],
            karma_id=karma_id,
            description=description,
            source=source,
            due_date=due_date,
            goal_id=goal_id,
        )
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO karma_next_actions
                   (id, karma_id, description, status, due_date, goal_id,
                    source, created_at, completed_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    action.id,
                    action.karma_id,
                    action.description,
                    action.status,
                    action.due_date,
                    action.goal_id,
                    action.source,
                    action.created_at.isoformat(),
                    None,
                ),
            )
            conn.commit()
        log.debug("karma: created next-action %s for %s", action.id, karma_id)
        return action

    def get_pending_actions(self, limit: int = 50) -> list[KarmaNextAction]:
        """Return pending next-actions ordered by due_date (nulls last), then created_at."""
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT * FROM karma_next_actions
                   WHERE status = 'pending'
                   ORDER BY
                     CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
                     due_date ASC,
                     created_at ASC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
            return [self._row_to_action(r) for r in rows]

    def get_actions_for_karma(self, karma_id: str) -> list[KarmaNextAction]:
        """Return all next-actions linked to a specific karma entry."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM karma_next_actions WHERE karma_id = ? ORDER BY created_at ASC",
                (karma_id,),
            ).fetchall()
            return [self._row_to_action(r) for r in rows]

    def complete_action(self, action_id: str) -> bool:
        """Mark a next-action as done. Returns True if row was updated."""
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE karma_next_actions SET status = 'done', completed_at = ? WHERE id = ? AND status = 'pending'",  # noqa: E501
                (datetime.now(timezone.utc).isoformat(), action_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def dismiss_action(self, action_id: str) -> bool:
        """Dismiss a next-action (no longer relevant). Returns True if row was updated."""
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE karma_next_actions SET status = 'dismissed', completed_at = ? WHERE id = ? AND status = 'pending'",  # noqa: E501
                (datetime.now(timezone.utc).isoformat(), action_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def action_stats(self) -> dict[str, int]:
        """Return counts of next-actions by status."""
        with self._conn() as conn:
            result: dict[str, int] = {"pending": 0, "done": 0, "dismissed": 0}
            for row in conn.execute(
                "SELECT status, COUNT(*) as cnt FROM karma_next_actions GROUP BY status"
            ):
                result[row["status"]] = row["cnt"]
            return result

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any) -> Impression:
        """Process an impulse and return an impression.

        Supported impulse kinds:
        - "execute": create a KarmaEntry from payload and record it.
        - "feedback": attach user feedback to an existing entry.
        - "purify": execute Chittashuddhi (purify old regrets based on recent good karma).
        """
        if impulse.kind == "purify":
            purified = self.chittashuddhi_purify()
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={"purified_occurred": purified},
            )

        if impulse.kind == "execute":
            payload = impulse.payload
            action_id = payload.get("action_id", uuid.uuid4().hex[:16])
            action_type = payload.get("action_type") or payload.get("decision") or "unknown"
            input_summary = (
                payload.get("input_summary") or payload.get("query") or payload.get("content", "")
            )
            output_summary = (
                payload.get("output_summary")
                or payload.get("answer")
                or payload.get("best_next_action")
                or ""
            )
            outcome = payload.get("outcome") or (
                "needs_more_context" if payload.get("decision") == "search_more" else "success"
            )
            lesson = payload.get("lesson")
            entry = KarmaEntry(
                action_id=action_id,
                action_type=action_type,
                input_summary=input_summary,
                output_summary=output_summary,
                outcome=outcome,
                confidence=payload.get("confidence", 0.5),
                regret=bool(payload.get("regret", False)),
                lesson=lesson,
                trace_id=impulse.trace_id,
            )
            self.record(entry)
            prompt_invocation = complete_json_prompt(
                "antahkarana.karma.reflection",
                variables={
                    "action_type": entry.action_type,
                    "input_summary": entry.input_summary,
                    "output_summary": entry.output_summary,
                    "outcome": entry.outcome,
                    "confidence": f"{entry.confidence:.4f}",
                    "user_feedback": payload.get("user_feedback", "") or "",
                },
                ctx=ctx,
            )
            reflection = prompt_invocation.response or {}
            if reflection.get("regret"):
                self.mark_regret(
                    action_id,
                    str(reflection.get("lesson") or reflection.get("regret_reason") or ""),
                )
            # ── Create next-actions from reflection / regret / payload ──
            next_actions: list[dict[str, Any]] = []
            # LLM-suggested next action
            na_text = reflection.get("next_action") or payload.get("next_action")
            reflected_regret = bool(reflection.get("regret") or entry.regret)
            if na_text:
                source = "regret" if reflected_regret else "reflection"
                na = self.create_next_action(
                    action_id,
                    str(na_text),
                    source=source,
                    goal_id=payload.get("goal_id"),
                )
                next_actions.append(
                    {"id": na.id, "description": na.description, "source": na.source}
                )
            # Regret without explicit next_action still gets a corrective action from lesson
            elif reflected_regret and (reflection.get("lesson") or entry.lesson):
                lesson_text = str(reflection.get("lesson") or entry.lesson)
                na = self.create_next_action(
                    action_id,
                    f"Corrective: {lesson_text}",
                    source="regret",
                    goal_id=payload.get("goal_id"),
                )
                next_actions.append(
                    {"id": na.id, "description": na.description, "source": na.source}
                )

            log.debug("karma: recorded action %s", action_id)
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={
                    "action_id": action_id,
                    "action_type": entry.action_type,
                    "output_summary": entry.output_summary,
                    "outcome": entry.outcome,
                    "confidence": entry.confidence,
                    "effects": {
                        "lesson": reflection.get("lesson", entry.lesson),
                        "regret": bool(reflection.get("regret", entry.regret)),
                    },
                    "next_actions": next_actions,
                    "reflection": reflection,
                    "prompt_id": prompt_invocation.prompt_id,
                    "prompt_render_hash": prompt_invocation.render_hash,
                },
                confidence=entry.confidence,
            )

        if impulse.kind == "feedback":
            payload = impulse.payload
            action_id = payload.get("action_id", "")
            feedback = payload.get("feedback", "")
            self.add_feedback(action_id, feedback)
            log.debug("karma: feedback on %s", action_id)
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={"action_id": action_id, "feedback": feedback},
            )

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="deferred",
            residue={"reason": f"unknown impulse kind: {impulse.kind}"},
        )

    def health(self) -> dict[str, Any]:
        """Return health/status information."""
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM karma_ledger").fetchone()[0]
            by_outcome = {}
            for row in conn.execute(
                "SELECT outcome, COUNT(*) as cnt FROM karma_ledger GROUP BY outcome"
            ):
                by_outcome[row["outcome"]] = row["cnt"]
            regret_count = conn.execute(
                "SELECT COUNT(*) FROM karma_ledger WHERE regret = 1"
            ).fetchone()[0]
            try:
                purified_count = conn.execute(
                    "SELECT COUNT(*) FROM karma_ledger WHERE regret = 1 AND purified = 1"
                ).fetchone()[0]
                unpurified_count = conn.execute(
                    "SELECT COUNT(*) FROM karma_ledger WHERE regret = 1 AND purified = 0"
                ).fetchone()[0]
            except sqlite3.OperationalError:
                purified_count = 0
                unpurified_count = regret_count

            try:
                actions = self.action_stats()
            except sqlite3.OperationalError:
                actions = {"pending": 0, "done": 0, "dismissed": 0}

            return {
                "layer": self.layer_id.value,
                "total_entries": total,
                "by_outcome": by_outcome,
                "regret_count": regret_count,
                "purified_regret_count": purified_count,
                "active_regret_count": unpurified_count,
                "next_actions": actions,
                "enabled": self._config.karma_enabled,
            }

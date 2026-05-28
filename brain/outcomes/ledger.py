"""Durable store for outcomes — the primitive that lets the factory compound.

Without a ledger, every ``sb aha`` run starts from zero and the same three
ideas resurface forever. With it:

* re-mining is **idempotent** — an item upserts by ``source_key`` so the row is
  refreshed, not duplicated;
* human lifecycle is **sticky** — once you accept/ship/reject/park an outcome,
  a later mining pass refreshes its evidence and score but never silently
  resets the status you set;
* the factory can later **reflect** on what shipped vs. what was rejected.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.kernel.sqlite_resilience import open_sqlite_with_wal_fallback
from brain.outcomes.schemas import (
    Artifact,
    Evidence,
    Outcome,
    OutcomeStatus,
    ScoreComponents,
    _now_iso,
)

# Statuses a human has deliberately set; a re-mine must not stomp these.
_HUMAN_OWNED: frozenset[str] = frozenset({"accepted", "shipped", "rejected", "parked"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outcomes (
    outcome_id            TEXT PRIMARY KEY,
    source_key            TEXT UNIQUE NOT NULL,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    title                 TEXT NOT NULL,
    category              TEXT NOT NULL,
    status                TEXT NOT NULL,
    why_now               TEXT,
    suggested_action      TEXT,
    next_step             TEXT,
    expected_value        TEXT,
    success_metric        TEXT,
    risk                  TEXT,
    score                 REAL,
    strategic_value       REAL,
    reusability           REAL,
    time_sensitivity      REAL,
    evidence_strength     REAL,
    distribution_potential REAL,
    execution_effort      REAL,
    risk_score            REAL
);
CREATE TABLE IF NOT EXISTS outcome_evidence (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    outcome_id  TEXT NOT NULL,
    ref         TEXT,
    detail      TEXT
);
CREATE TABLE IF NOT EXISTS outcome_artifacts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    outcome_id  TEXT NOT NULL,
    kind        TEXT,
    title       TEXT,
    body        TEXT,
    path        TEXT,
    created_at  TEXT
);
CREATE TABLE IF NOT EXISTS outcome_actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    outcome_id  TEXT NOT NULL,
    action      TEXT,
    status      TEXT,
    note        TEXT,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_outcomes_status ON outcomes(status);
CREATE INDEX IF NOT EXISTS idx_evidence_outcome ON outcome_evidence(outcome_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_outcome ON outcome_artifacts(outcome_id);
"""


class OutcomeLedger:
    """SQLite-backed catalog of proposed → shipped outcomes."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        result = open_sqlite_with_wal_fallback(self.db_path, isolation_level=None)
        self.conn: sqlite3.Connection = result.connection
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)

    # -- write -------------------------------------------------------------

    def upsert(self, outcome: Outcome) -> Outcome:
        """Insert or refresh by ``source_key``; preserve human-set lifecycle."""
        existing = self.get_by_source_key(outcome.source_key)
        now = _now_iso()
        if existing is not None:
            # Keep the human's status + original creation time; refresh the
            # rest from the fresh mining pass.
            status: OutcomeStatus = (
                existing.status if existing.status in _HUMAN_OWNED else outcome.status
            )
            outcome.outcome_id = existing.outcome_id
            outcome.created_at = existing.created_at
            outcome.status = status
        outcome.updated_at = now
        s = outcome.scores
        self.conn.execute(
            """
            INSERT INTO outcomes (
                outcome_id, source_key, created_at, updated_at, title, category,
                status, why_now, suggested_action, next_step, expected_value,
                success_metric, risk, score, strategic_value, reusability,
                time_sensitivity, evidence_strength, distribution_potential,
                execution_effort, risk_score
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(source_key) DO UPDATE SET
                updated_at=excluded.updated_at,
                title=excluded.title,
                category=excluded.category,
                status=excluded.status,
                why_now=excluded.why_now,
                suggested_action=excluded.suggested_action,
                next_step=excluded.next_step,
                expected_value=excluded.expected_value,
                success_metric=excluded.success_metric,
                risk=excluded.risk,
                score=excluded.score,
                strategic_value=excluded.strategic_value,
                reusability=excluded.reusability,
                time_sensitivity=excluded.time_sensitivity,
                evidence_strength=excluded.evidence_strength,
                distribution_potential=excluded.distribution_potential,
                execution_effort=excluded.execution_effort,
                risk_score=excluded.risk_score
            """,
            (
                outcome.outcome_id,
                outcome.source_key,
                outcome.created_at,
                outcome.updated_at,
                outcome.title,
                outcome.category,
                outcome.status,
                outcome.why_now,
                outcome.suggested_action,
                outcome.next_step,
                outcome.expected_value,
                outcome.success_metric,
                outcome.risk,
                outcome.score,
                s.strategic_value,
                s.reusability,
                s.time_sensitivity,
                s.evidence_strength,
                s.distribution_potential,
                s.execution_effort,
                s.risk,
            ),
        )
        # Refresh evidence + artifacts (delete-and-replace keeps them in sync
        # with the latest mining pass).
        self.conn.execute("DELETE FROM outcome_evidence WHERE outcome_id=?", (outcome.outcome_id,))
        for ev in outcome.evidence:
            self.conn.execute(
                "INSERT INTO outcome_evidence (outcome_id, ref, detail) VALUES (?,?,?)",
                (outcome.outcome_id, ev.ref, ev.detail),
            )
        self.conn.execute("DELETE FROM outcome_artifacts WHERE outcome_id=?", (outcome.outcome_id,))
        for art in outcome.artifacts:
            self.conn.execute(
                """INSERT INTO outcome_artifacts
                   (outcome_id, kind, title, body, path, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (outcome.outcome_id, art.kind, art.title, art.body, art.path, now),
            )
        return outcome

    def set_status(self, outcome_id: str, status: OutcomeStatus, note: str = "") -> bool:
        cur = self.conn.execute(
            "UPDATE outcomes SET status=?, updated_at=? WHERE outcome_id=?",
            (status, _now_iso(), outcome_id),
        )
        if cur.rowcount == 0:
            return False
        self.record_action(outcome_id, f"status→{status}", status=status, note=note)
        return True

    def record_action(
        self, outcome_id: str, action: str, *, status: str = "done", note: str = ""
    ) -> None:
        self.conn.execute(
            """INSERT INTO outcome_actions (outcome_id, action, status, note, created_at)
               VALUES (?,?,?,?,?)""",
            (outcome_id, action, status, note, _now_iso()),
        )

    # -- read --------------------------------------------------------------

    def get(self, outcome_id: str) -> Outcome | None:
        row = self.conn.execute(
            "SELECT * FROM outcomes WHERE outcome_id=?", (outcome_id,)
        ).fetchone()
        return self._hydrate(row) if row else None

    def get_by_source_key(self, source_key: str) -> Outcome | None:
        row = self.conn.execute(
            "SELECT * FROM outcomes WHERE source_key=?", (source_key,)
        ).fetchone()
        return self._hydrate(row) if row else None

    def list(self, *, status: OutcomeStatus | None = None, limit: int = 50) -> list[Outcome]:
        if status is not None:
            rows = self.conn.execute(
                "SELECT * FROM outcomes WHERE status=? ORDER BY score DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM outcomes ORDER BY score DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._hydrate(r) for r in rows]

    def _hydrate(self, row: sqlite3.Row) -> Outcome:
        oid = row["outcome_id"]
        evidence = [
            Evidence(ref=e["ref"], detail=e["detail"])
            for e in self.conn.execute(
                "SELECT ref, detail FROM outcome_evidence WHERE outcome_id=?", (oid,)
            ).fetchall()
        ]
        artifacts = [
            Artifact(kind=a["kind"], title=a["title"], body=a["body"], path=a["path"] or "")
            for a in self.conn.execute(
                "SELECT kind, title, body, path FROM outcome_artifacts WHERE outcome_id=?",
                (oid,),
            ).fetchall()
        ]
        scores = ScoreComponents(
            strategic_value=row["strategic_value"] or 0.0,
            reusability=row["reusability"] or 0.0,
            time_sensitivity=row["time_sensitivity"] or 0.0,
            evidence_strength=row["evidence_strength"] or 0.0,
            distribution_potential=row["distribution_potential"] or 0.0,
            execution_effort=row["execution_effort"] or 0.0,
            risk=row["risk_score"] or 0.0,
        )
        return Outcome(
            title=row["title"],
            category=row["category"],
            why_now=row["why_now"] or "",
            suggested_action=row["suggested_action"] or "",
            next_step=row["next_step"] or "",
            source_key=row["source_key"],
            expected_value=row["expected_value"] or "",
            success_metric=row["success_metric"] or "",
            risk=row["risk"] or "",
            evidence=evidence,
            artifacts=artifacts,
            scores=scores,
            status=row["status"],
            outcome_id=oid,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

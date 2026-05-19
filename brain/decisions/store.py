"""SQLite-backed RuntimeDecisionStore."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path

from .namespace import validate_decision_key
from .record import RuntimeDecisionRecord

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _safe_slug(text: str, max_len: int = 48) -> str:
    return _SLUG_RE.sub("_", text.lower()).strip("_")[:max_len]


class RuntimeDecisionStore:
    """Persist and query :class:`RuntimeDecisionRecord` instances."""

    def __init__(self, db_path: str | Path) -> None:
        resolved = resolve_db_path(Path(db_path), StateDatabase.RUNTIME)
        run_migrations(
            resolved,
            migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME),
        )
        self._db_path = str(resolved)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------
    # write
    # ------------------------------------------------------------------
    def emit(
        self,
        record: RuntimeDecisionRecord,
        *,
        event_log: Any | None = None,
        vault_path: str | Path | None = None,
    ) -> str:
        """Persist *record* and optionally append an event-log entry.

        If *vault_path* is provided, also writes a human-readable markdown
        mirror to ``vault_path/03_decisions/``.

        Returns the ``record_id``.
        """
        validate_decision_key(record.decision_key)

        conn = self._conn()
        try:
            conn.execute(
                """INSERT INTO decision_records (
                    record_id, decision_key, decision_version, timestamp,
                    status, subject_ids_json, inputs_refs_json, output_json,
                    confidence, rationale_json, evidence_refs_json,
                    policy_result_json, budget_usage_json, lineage_json,
                    metadata_json,
                    intent_ref, context_snapshot_hash, strategy,
                    alternatives_json, tags_json, regret_check,
                    actor_type, actor_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.record_id,
                    record.decision_key,
                    record.decision_version,
                    record.timestamp,
                    record.status.value,
                    json.dumps(record.subject_ids),
                    json.dumps(record.inputs_refs),
                    json.dumps(record.output),
                    record.confidence,
                    json.dumps(record.rationale),
                    json.dumps(record.evidence_refs),
                    json.dumps(record.policy_result),
                    json.dumps(record.budget_usage),
                    json.dumps(record.lineage),
                    json.dumps(record.storage_metadata()),
                    record.intent_ref,
                    record.context_snapshot_hash,
                    record.strategy,
                    json.dumps(record.alternatives_considered),
                    json.dumps(record.tags),
                    record.regret_check,
                    record.actor_type.value,
                    record.actor_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        if event_log is not None:
            try:
                event_log.log_event(
                    event_type="decisions.runtime.emit",
                    actor="system",
                    inputs={"decision_key": record.decision_key},
                    outputs={"record_id": record.record_id},
                    status="completed",
                )
            except Exception:
                logger.debug("Failed to write event log for decision record", exc_info=True)

        if vault_path is not None:
            try:
                self.vault_mirror(record, vault_path=vault_path)
            except Exception:
                logger.debug("Failed to mirror decision record to vault", exc_info=True)

        _emit_decision_ws(record)
        return record.record_id

    # ------------------------------------------------------------------
    # vault mirror
    # ------------------------------------------------------------------
    def vault_mirror(
        self,
        record: RuntimeDecisionRecord,
        *,
        vault_path: str | Path,
    ) -> Path:
        """Write a human-readable markdown file for *record* into the vault.

        Returns the path of the written file.
        """
        vault = Path(vault_path)
        dest_dir = vault / "03_decisions"
        dest_dir.mkdir(parents=True, exist_ok=True)
        filepath = dest_dir / self._build_vault_filename(record)
        filepath.write_text(self._render_markdown(record), encoding="utf-8")
        return filepath

    @staticmethod
    def _build_vault_filename(record: RuntimeDecisionRecord) -> str:
        slug = _safe_slug(record.decision_key)
        date_str = (
            record.timestamp[:10]
            if len(record.timestamp) >= 10
            else datetime.now(timezone.utc).strftime("%Y-%m-%d")
        )
        stamp = datetime.now(timezone.utc).strftime("%H%M%S")
        return f"{date_str}-{slug}-{stamp}.md"

    @staticmethod
    def _render_frontmatter(record: RuntimeDecisionRecord) -> list[str]:
        lines = [
            "---",
            f"record_id: {record.record_id}",
            f"decision_key: {record.decision_key}",
            f"status: {record.status.value}",
            f"confidence: {record.confidence}",
        ]
        if record.strategy:
            lines.append(f"strategy: {record.strategy}")
        if record.intent_ref:
            lines.append(f"intent_ref: {record.intent_ref}")
        if record.tags:
            lines.append(f"tags: [{', '.join(record.tags)}]")
        lines.append(f"timestamp: {record.timestamp}")
        lines.append("---")
        return lines

    @staticmethod
    def _render_body(record: RuntimeDecisionRecord) -> list[str]:
        lines = [
            "",
            f"# Decision: {record.decision_key}",
            "",
        ]

        if record.rationale:
            lines.append("## Rationale")
            lines.append("")
            for k, v in record.rationale.items():
                lines.append(f"- **{k}**: {v}")
            lines.append("")

        if record.alternatives_considered:
            lines.append("## Alternatives Considered")
            lines.append("")
            for alt in record.alternatives_considered:
                option = alt.get("option", "unnamed")
                reason = alt.get("reason", "")
                lines.append(f"- **{option}**: {reason}")
            lines.append("")

        if record.evidence_refs:
            lines.append("## Evidence")
            lines.append("")
            for ref in record.evidence_refs:
                lines.append(f"- {ref}")
            lines.append("")

        if record.regret_check:
            lines.append("## Regret Check")
            lines.append("")
            lines.append(f"{record.regret_check}")
            lines.append("")

        if record.output:
            lines.append("## Output")
            lines.append("")
            lines.append(f"```json\n{json.dumps(record.output, indent=2)}\n```")
            lines.append("")
        return lines

    @classmethod
    def _render_markdown(cls, record: RuntimeDecisionRecord) -> str:
        return "\n".join(cls._render_frontmatter(record) + cls._render_body(record))

    # ------------------------------------------------------------------
    # read
    # ------------------------------------------------------------------
    def get(self, record_id: str) -> RuntimeDecisionRecord | None:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM decision_records WHERE record_id = ?",
                (record_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return self._row_to_record(row)

    def query(
        self,
        *,
        decision_key: str | None = None,
        subject_id: str | None = None,
        run_id: str | None = None,
        tag: str | None = None,
        intent_ref: str | None = None,
        strategy: str | None = None,
        actor_type: str | None = None,
        actor_id: str | None = None,
        limit: int = 50,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if decision_key:
            clauses.append("decision_key = ?")
            params.append(decision_key)
        if subject_id:
            clauses.append("subject_ids_json LIKE ?")
            params.append(f"%{subject_id}%")
        if run_id:
            clauses.append("lineage_json LIKE ?")
            params.append(f"%{run_id}%")
        if tag:
            clauses.append("tags_json LIKE ?")
            params.append(f"%{tag}%")
        if intent_ref:
            clauses.append("intent_ref = ?")
            params.append(intent_ref)
        if strategy:
            clauses.append("strategy = ?")
            params.append(strategy)
        if actor_type:
            clauses.append("actor_type = ?")
            params.append(actor_type)
        if actor_id:
            clauses.append("actor_id = ?")
            params.append(actor_id)
        if since:
            clauses.append("timestamp >= ?")
            params.append(since)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM decision_records{where} ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)

        conn = self._conn()
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        return [self._row_to_dict(r) for r in rows]

    def list_by_actor(
        self,
        actor_type: str,
        actor_id: str | None = None,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return recent decisions emitted by a given actor.

        If ``actor_id`` is None, returns all decisions of that actor_type.
        """
        return self.query(actor_type=actor_type, actor_id=actor_id, limit=limit)

    def count_by_actor(self) -> list[dict[str, Any]]:
        """Group decision counts by (actor_type, actor_id)."""
        conn = self._conn()
        try:
            rows = conn.execute(
                """SELECT actor_type, actor_id, COUNT(*) AS count
                   FROM decision_records
                   GROUP BY actor_type, actor_id
                   ORDER BY count DESC"""
            ).fetchall()
        finally:
            conn.close()
        return [
            {"actor_type": r["actor_type"], "actor_id": r["actor_id"], "count": r["count"]}
            for r in rows
        ]

    def watchlist(
        self,
        *,
        review_after_days: int = 14,
        at_risk_after_days: int = 30,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return DECIDED/IN_FLIGHT records that may need review.

        Each row gets an ``assessment`` field:
        - ``"at_risk"``       — age > *at_risk_after_days*
        - ``"needs_review"``  — age > *review_after_days*

        Results are ordered oldest-first (most overdue first).
        """
        review_cutoff = (datetime.now(timezone.utc) - timedelta(days=review_after_days)).isoformat()
        at_risk_cutoff = (
            datetime.now(timezone.utc) - timedelta(days=at_risk_after_days)
        ).isoformat()

        conn = self._conn()
        try:
            rows = conn.execute(
                """SELECT * FROM decision_records
                   WHERE status IN ('DECIDED', 'in_flight')
                   AND timestamp < ?
                   ORDER BY timestamp ASC
                   LIMIT ?""",
                (review_cutoff, limit),
            ).fetchall()
        finally:
            conn.close()

        result: list[dict[str, Any]] = []
        for row in rows:
            d = self._row_to_dict(row)
            ts = str(d.get("timestamp") or "")
            d["assessment"] = "at_risk" if ts < at_risk_cutoff else "needs_review"
            d["decision_id"] = d.get("record_id", "")
            result.append(d)
        return result

    def list_keys(self) -> list[str]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT DISTINCT decision_key FROM decision_records ORDER BY decision_key"
            ).fetchall()
        finally:
            conn.close()
        return [r["decision_key"] for r in rows]

    def stats(self, decision_key: str) -> dict[str, Any]:
        conn = self._conn()
        try:
            row = conn.execute(
                """SELECT
                    COUNT(*) AS cnt,
                    AVG(confidence) AS avg_confidence,
                    AVG(CAST(json_extract(budget_usage_json, '$.latency_ms') AS REAL)) AS avg_latency_ms
                FROM decision_records WHERE decision_key = ?""",  # noqa: E501
                (decision_key,),
            ).fetchone()
        finally:
            conn.close()
        if row is None or row["cnt"] == 0:
            return {"count": 0, "avg_confidence": None, "avg_latency_ms": None}
        return {
            "count": row["cnt"],
            "avg_confidence": round(row["avg_confidence"], 4)
            if row["avg_confidence"] is not None
            else None,
            "avg_latency_ms": round(row["avg_latency_ms"], 2)
            if row["avg_latency_ms"] is not None
            else None,
        }

    # ------------------------------------------------------------------
    # internal
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> RuntimeDecisionRecord:
        return RuntimeDecisionRecord(
            record_id=row["record_id"],
            decision_key=row["decision_key"],
            decision_version=row["decision_version"],
            timestamp=row["timestamp"],
            status=row["status"],
            subject_ids=json.loads(row["subject_ids_json"]),
            inputs_refs=json.loads(row["inputs_refs_json"]),
            output=json.loads(row["output_json"]),
            confidence=row["confidence"],
            rationale=json.loads(row["rationale_json"]),
            evidence_refs=json.loads(row["evidence_refs_json"]),
            policy_result=json.loads(row["policy_result_json"]),
            budget_usage=json.loads(row["budget_usage_json"]),
            lineage=json.loads(row["lineage_json"]),
            metadata=json.loads(row["metadata_json"]),
            intent_ref=row["intent_ref"] if "intent_ref" in row.keys() else "",
            context_snapshot_hash=row["context_snapshot_hash"]
            if "context_snapshot_hash" in row.keys()
            else "",
            strategy=row["strategy"] if "strategy" in row.keys() else "",
            alternatives_considered=json.loads(row["alternatives_json"])
            if "alternatives_json" in row.keys()
            else [],
            tags=json.loads(row["tags_json"]) if "tags_json" in row.keys() else [],
            regret_check=row["regret_check"] if "regret_check" in row.keys() else "",
            actor_type=row["actor_type"] if "actor_type" in row.keys() else "user",
            actor_id=row["actor_id"] if "actor_id" in row.keys() else "",
        )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d: dict[str, Any] = {}
        for key in row.keys():
            val = row[key]
            if key.endswith("_json") and isinstance(val, str):
                d[key.removesuffix("_json")] = json.loads(val)
            else:
                d[key] = val
        metadata = d.get("metadata")
        if isinstance(metadata, dict):
            contextos_audit = metadata.pop("contextos_audit", None)
            if isinstance(contextos_audit, dict):
                d.update(contextos_audit)
            governance = metadata.pop("institutional_governance", None)
            if isinstance(governance, dict):
                d.update(governance)
        return d


# ---------------------------------------------------------------------------
# WS broadcast helpers — best-effort, never raise into emit()
# ---------------------------------------------------------------------------


def _emit_decision_ws(record: RuntimeDecisionRecord) -> None:
    try:
        from brain.serve.ws_hub import emit as hub_emit

        hub_emit(
            "decision.emitted",
            {
                "record_id": record.record_id,
                "decision_key": record.decision_key,
                "status": record.status.value,
                "actor_type": record.actor_type.value,
                "actor_id": record.actor_id,
                "timestamp": record.timestamp,
                "confidence": record.confidence,
            },
        )
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass

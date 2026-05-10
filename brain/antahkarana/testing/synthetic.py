"""Synthetic Data Factory for Antahkarana stack testing.

Generates realistic, parameterised test data for every subsystem:
  - Manas salience logs  (AutoTune training data)
  - Chitta memories      (episodic/semantic/procedural, with session IDs)
  - Karma entries        (mix of regrets and lessons, with confidence+age)
  - Impulse queues       (varied priority/content, goal-aligned ratio)
  - Calibration records  (confidence vs outcome, with configurable bias)
  - Decision records     (per-domain, varied outcomes)
  - Goal objects         (active goals, with priorities and progress)

All factories accept a ``seed`` for reproducibility.

Usage::

    from brain.antahkarana.testing.synthetic import SyntheticDataFactory

    factory = SyntheticDataFactory(seed=42)
    memories = factory.chitta_memories(50, session_count=4, topic_count=5)
    regrets  = factory.karma_entries(30, regret_rate=0.4)
    rows     = factory.salience_log_rows(200, accepted_rate=0.6)
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any


# ── Domain vocabulary ─────────────────────────────────────────────────────────

_TOPICS: list[tuple[str, list[str]]] = [
    (
        "kubernetes",
        [
            "kubernetes cluster autoscaling deployment configuration",
            "pod scheduling node affinity kubernetes resources",
            "helm chart kubernetes deployment values override",
            "kubernetes ingress nginx controller SSL termination",
            "kubectl context namespace pod logs monitoring",
        ],
    ),
    (
        "authentication",
        [
            "OAuth2 token refresh authentication service middleware",
            "JWT validation expiry authentication bearer token",
            "session management authentication cookie security",
            "SSO single sign-on authentication identity provider",
            "password hashing bcrypt authentication security policy",
        ],
    ),
    (
        "database",
        [
            "PostgreSQL query optimisation index performance",
            "database migration schema evolution backwards compatibility",
            "connection pool database timeout retry configuration",
            "read replica database primary failover replication lag",
            "database backup restoration point-in-time recovery",
        ],
    ),
    (
        "architecture",
        [
            "microservice architecture service mesh communication",
            "event-driven architecture Kafka consumer group offset",
            "CQRS command query responsibility segregation pattern",
            "hexagonal architecture ports adapters dependency inversion",
            "API gateway rate limiting circuit breaker resilience",
        ],
    ),
    (
        "deployment",
        [
            "CI/CD pipeline GitOps ArgoCD deployment automation",
            "blue-green deployment canary release feature flags",
            "infrastructure as code Terraform state backend plan",
            "container registry image scanning vulnerability policy",
            "rollback strategy deployment health check readiness",
        ],
    ),
    (
        "monitoring",
        [
            "Grafana dashboard Prometheus metrics alerting rules",
            "distributed tracing OpenTelemetry Jaeger spans",
            "log aggregation Elasticsearch Kibana structured logs",
            "SLO SLA error budget availability reliability target",
            "anomaly detection alerting PagerDuty incident response",
        ],
    ),
    (
        "performance",
        [
            "cache invalidation Redis eviction policy memory pressure",
            "query performance EXPLAIN analyze slow query log",
            "horizontal scaling load balancer session affinity",
            "CDN edge caching origin response time optimisation",
            "memory leak profiling heap dump garbage collection",
        ],
    ),
]

_ACTIONS = [
    "deploy_service",
    "migrate_database",
    "refactor_auth",
    "scale_cluster",
    "update_config",
    "run_backup",
    "rotate_secrets",
    "update_dependencies",
    "performance_tune",
    "security_audit",
]

_LESSON_TEMPLATES = [
    "Always run {action} in staging before production",
    "Never skip dry-run for {action}",
    "{action} requires explicit approval from security team",
    "Document rollback plan before {action}",
    "Test {action} with production traffic sample first",
    "Monitor error rate for 30 minutes after {action}",
    "{action} must be coordinated with on-call engineer",
]

_OUTCOMES = ["success", "failure", "deferred"]
_SALIENCE_OUTCOMES = ["accepted", "deferred", "interrupt"]


# ── Dataclass stubs (match real dataclass shapes) ────────────────────────────


@dataclass
class SyntheticMemory:
    id: str
    content: str
    store_type: str
    importance: float
    created_at: datetime
    metadata: dict = field(default_factory=dict)


@dataclass
class SyntheticKarmaEntry:
    id: str
    action_type: str
    lesson: str
    confidence: float
    regret: bool
    created_at: datetime
    outcome: str = "success"


@dataclass
class SyntheticImpulse:
    impulse_id: str
    priority: float
    payload: dict = field(default_factory=dict)
    source: str = "synthetic"


@dataclass
class SyntheticGoal:
    id: str
    title: str
    priority: float
    progress: float
    success_criteria: list[str] = field(default_factory=list)
    status: str = "active"


# ── Factory ───────────────────────────────────────────────────────────────────


class SyntheticDataFactory:
    """Reproducible synthetic data for Antahkarana subsystem testing."""

    def __init__(self, seed: int = 42) -> None:
        self._rng = random.Random(seed)

    # ------------------------------------------------------------------
    # Chitta memories
    # ------------------------------------------------------------------

    def chitta_memories(
        self,
        n: int,
        *,
        session_count: int = 3,
        topic_count: int = 4,
        store_type_weights: dict[str, float] | None = None,
        age_days_range: tuple[int, int] = (0, 90),
        importance_range: tuple[float, float] = (0.2, 1.0),
        include_consolidated: float = 0.1,  # fraction with consolidation metadata
        include_pinned: float = 0.05,
    ) -> list[SyntheticMemory]:
        """Generate N realistic Chitta memories across topics and sessions."""
        weights = store_type_weights or {
            "episodic": 0.55,
            "semantic": 0.25,
            "procedural": 0.10,
            "preference": 0.05,
            "value": 0.05,
        }
        store_types = list(weights.keys())
        store_probs = list(weights.values())

        topics = _TOPICS[:topic_count]
        sessions = [f"session-{uuid.uuid4().hex[:8]}" for _ in range(session_count)]
        now = datetime.now(timezone.utc)

        memories: list[SyntheticMemory] = []
        for i in range(n):
            topic_name, topic_sentences = self._rng.choice(topics)
            content = self._rng.choice(topic_sentences)
            store_type = self._rng.choices(store_types, weights=store_probs, k=1)[0]
            age_days = self._rng.uniform(*age_days_range)
            created_at = now - timedelta(days=age_days)
            importance = round(self._rng.uniform(*importance_range), 3)
            session_id = self._rng.choice(sessions)

            metadata: dict[str, Any] = {"session_id": session_id, "topic": topic_name}
            if self._rng.random() < include_consolidated:
                metadata["consolidation"] = True
                metadata["source_ids"] = [uuid.uuid4().hex[:12] for _ in range(3)]
            if self._rng.random() < include_pinned:
                metadata["pinned"] = True

            memories.append(
                SyntheticMemory(
                    id=uuid.uuid4().hex[:16],
                    content=content,
                    store_type=store_type,
                    importance=importance,
                    created_at=created_at,
                    metadata=metadata,
                )
            )
        return memories

    def multi_session_cluster(
        self,
        topic_idx: int = 0,
        sessions: int = 3,
        memories_per_session: int = 2,
    ) -> list[SyntheticMemory]:
        """Generate a tight cluster of memories about one topic across multiple sessions.

        Useful for testing CrossSessionPatternDetector.
        """
        topic_name, sentences = _TOPICS[topic_idx % len(_TOPICS)]
        session_ids = [f"sess-{chr(65 + i)}" for i in range(sessions)]
        now = datetime.now(timezone.utc)
        mems: list[SyntheticMemory] = []
        for sess_id in session_ids:
            for _ in range(memories_per_session):
                content = self._rng.choice(sentences)
                mems.append(
                    SyntheticMemory(
                        id=uuid.uuid4().hex[:16],
                        content=content,
                        store_type="episodic",
                        importance=round(self._rng.uniform(0.4, 0.8), 3),
                        created_at=now - timedelta(days=self._rng.uniform(1, 30)),
                        metadata={"session_id": sess_id, "topic": topic_name},
                    )
                )
        return mems

    # ------------------------------------------------------------------
    # Karma entries
    # ------------------------------------------------------------------

    def karma_entries(
        self,
        n: int,
        *,
        regret_rate: float = 0.35,
        age_days_range: tuple[int, int] = (0, 60),
        confidence_range: tuple[float, float] = (0.2, 0.95),
    ) -> list[SyntheticKarmaEntry]:
        """Generate N karma entries with realistic regret/lesson distribution."""
        now = datetime.now(timezone.utc)
        entries: list[SyntheticKarmaEntry] = []
        for _ in range(n):
            action = self._rng.choice(_ACTIONS)
            is_regret = self._rng.random() < regret_rate
            lesson_template = self._rng.choice(_LESSON_TEMPLATES)
            lesson = lesson_template.format(action=action)
            confidence = round(self._rng.uniform(*confidence_range), 3)
            # Regrets tend to have been made with higher confidence (overconfidence)
            if is_regret:
                confidence = round(min(0.95, confidence + 0.2), 3)
            age_days = self._rng.uniform(*age_days_range)
            created_at = now - timedelta(days=age_days)
            entries.append(
                SyntheticKarmaEntry(
                    id=uuid.uuid4().hex[:16],
                    action_type=action,
                    lesson=lesson,
                    confidence=confidence,
                    regret=is_regret,
                    created_at=created_at,
                    outcome="failure" if is_regret else "success",
                )
            )
        return entries

    # ------------------------------------------------------------------
    # Salience log rows (for AutoTune)
    # ------------------------------------------------------------------

    def salience_log_rows(
        self,
        n: int,
        *,
        accepted_rate: float = 0.65,
        signal_noise: float = 0.10,  # std of Gaussian noise on signals
    ) -> list[dict[str, Any]]:
        """Generate N manas_salience_log rows.

        accepted items have genuinely higher signal scores (with noise),
        so AutoTune can learn discriminative weights from the data.
        """
        rows: list[dict[str, Any]] = []
        # True discriminative weights (what the "real world" uses)
        true_weights = {
            "recency": 0.30,
            "relevance": 0.35,
            "novelty": 0.10,
            "urgency": 0.10,
            "open_loop": 0.05,
            "goal_align": 0.10,
        }
        for _ in range(n):
            is_accepted = self._rng.random() < accepted_rate
            scores: dict[str, float] = {}
            for key, w in true_weights.items():
                base = w * 1.8 if is_accepted else w * 0.6
                val = base + self._rng.gauss(0, signal_noise)
                scores[key] = round(max(0.0, min(1.0, val)), 4)
            final_score = sum(scores[k] * true_weights[k] for k in true_weights)
            final_score = round(max(0.0, min(1.0, final_score)), 4)
            outcome = "accepted" if is_accepted else self._rng.choice(["deferred", "interrupt"])
            rows.append(
                {
                    "scores": scores,
                    "final_score": final_score,
                    "outcome": outcome,
                }
            )
        return rows

    # ------------------------------------------------------------------
    # Impulse queues (for Load Balancer)
    # ------------------------------------------------------------------

    def impulse_queue(
        self,
        n: int,
        *,
        goal_aligned_ratio: float = 0.25,
        priority_dist: str = "mixed",  # "mixed" | "uniform" | "skewed_low"
        goal_topics: list[str] | None = None,
    ) -> list[SyntheticImpulse]:
        """Generate N impulses with realistic priority/content distribution."""
        topics = goal_topics or ["kubernetes", "authentication"]
        impulses: list[SyntheticImpulse] = []
        for i in range(n):
            is_goal_aligned = self._rng.random() < goal_aligned_ratio
            if priority_dist == "uniform":
                priority = round(self._rng.uniform(0.0, 1.0), 3)
            elif priority_dist == "skewed_low":
                priority = round(self._rng.betavariate(1, 4), 3)  # most are low
            else:  # mixed: bimodal
                if self._rng.random() < 0.3:
                    priority = round(self._rng.uniform(0.7, 1.0), 3)
                else:
                    priority = round(self._rng.uniform(0.1, 0.5), 3)

            if is_goal_aligned:
                topic_name = self._rng.choice(topics)
                topic_sentences = next((s for n2, s in _TOPICS if n2 == topic_name), _TOPICS[0][1])
                content = self._rng.choice(topic_sentences)
            else:
                _, sentences = self._rng.choice(_TOPICS)
                content = self._rng.choice(sentences)

            urgency = priority * self._rng.uniform(0.8, 1.2)
            impulses.append(
                SyntheticImpulse(
                    impulse_id=f"imp-{i:04d}-{uuid.uuid4().hex[:6]}",
                    priority=priority,
                    payload={"content": content, "urgency": round(min(1.0, urgency), 3)},
                )
            )
        return impulses

    # ------------------------------------------------------------------
    # Calibration records
    # ------------------------------------------------------------------

    def calibration_records(
        self,
        n: int,
        *,
        overconfidence_bias: float = 0.1,  # how much to inflate confidence vs accuracy
        strategies: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Generate N confidence-vs-outcome calibration records.

        overconfidence_bias > 0 → model is overconfident (calibration ECE > 0).
        """
        strats = strategies or ["direct_answer", "synthesize", "search_more"]
        records: list[dict[str, Any]] = []
        for _ in range(n):
            strategy = self._rng.choice(strats)
            true_prob = self._rng.uniform(0.2, 0.9)
            # Reported confidence inflated by bias
            confidence = min(1.0, true_prob + overconfidence_bias + self._rng.gauss(0, 0.05))
            confidence = round(max(0.0, confidence), 4)
            # Actual outcome drawn from true probability
            outcome_val = self._rng.random()
            if outcome_val < true_prob:
                outcome = "accepted"
            elif outcome_val < true_prob + 0.15:
                outcome = "deferred"
            else:
                outcome = "rejected"
            records.append(
                {
                    "confidence": confidence,
                    "outcome": outcome,
                    "strategy": strategy,
                    "trace_id": uuid.uuid4().hex[:16],
                }
            )
        return records

    # ------------------------------------------------------------------
    # Domain decision records (for Capability Tracker)
    # ------------------------------------------------------------------

    def domain_decisions(
        self,
        n: int,
        *,
        domains: list[str] | None = None,
        domain_accuracies: dict[str, float] | None = None,
        confidence_range: tuple[float, float] = (0.3, 0.9),
    ) -> list[dict[str, Any]]:
        """Generate N per-domain decision records.

        domain_accuracies maps domain → true success rate.
        Useful for testing DomainCapabilityTracker.
        """
        doms = domains or ["architecture", "security", "data", "deployment", "finance"]
        accs = domain_accuracies or {
            "architecture": 0.80,
            "security": 0.65,
            "data": 0.72,
            "deployment": 0.55,
            "finance": 0.40,
        }
        records: list[dict[str, Any]] = []
        for _ in range(n):
            domain = self._rng.choice(doms)
            true_acc = accs.get(domain, 0.6)
            confidence = round(self._rng.uniform(*confidence_range), 3)
            outcome = "success" if self._rng.random() < true_acc else "failure"
            records.append(
                {
                    "domain": domain,
                    "confidence": confidence,
                    "outcome": outcome,
                }
            )
        return records

    # ------------------------------------------------------------------
    # Goals
    # ------------------------------------------------------------------

    def goals(
        self,
        n: int,
        *,
        topics: list[str] | None = None,
        priority_range: tuple[float, float] = (0.3, 1.0),
        progress_range: tuple[float, float] = (0.0, 0.7),
    ) -> list[SyntheticGoal]:
        """Generate N realistic active goals."""
        topic_names = topics or [t[0] for t in _TOPICS[:n]]
        result: list[SyntheticGoal] = []
        for i in range(n):
            topic = topic_names[i % len(topic_names)]
            title = f"Improve {topic} reliability and performance"
            criteria = [
                f"Reduce {topic} error rate below 0.1%",
                f"Document {topic} runbook",
                f"Automate {topic} monitoring",
            ]
            result.append(
                SyntheticGoal(
                    id=uuid.uuid4().hex[:12],
                    title=title,
                    priority=round(self._rng.uniform(*priority_range), 3),
                    progress=round(self._rng.uniform(*progress_range), 3),
                    success_criteria=criteria,
                )
            )
        return result

    # ------------------------------------------------------------------
    # Scenario builders (higher-level composites)
    # ------------------------------------------------------------------

    def autotune_scenario(self, n_rows: int = 200) -> dict[str, Any]:
        """Complete AutoTune test scenario with enough data to calibrate."""
        return {
            "salience_rows": self.salience_log_rows(n_rows, accepted_rate=0.62),
            "karma_entries": self.karma_entries(40, regret_rate=0.3),
            "calibration_records": self.calibration_records(100, overconfidence_bias=0.08),
        }

    def consolidation_scenario(
        self,
        n_episodes: int = 60,
        n_topics: int = 4,
        n_sessions: int = 3,
    ) -> dict[str, Any]:
        """Complete consolidation test scenario with clusterable memories."""
        memories = []
        # Dense clusters (should be promoted)
        for topic_idx in range(n_topics):
            cluster = self.multi_session_cluster(
                topic_idx=topic_idx,
                sessions=n_sessions,
                memories_per_session=4,
            )
            memories.extend(cluster)
        # Noise memories (unique, should not cluster)
        noise = self.chitta_memories(
            n_episodes,
            session_count=1,
            topic_count=7,
            importance_range=(0.2, 0.6),
        )
        return {"memories": memories + noise, "n_clusterable": n_topics}

    def load_balance_scenario(
        self,
        queue_size: int = 80,
        goal_count: int = 3,
    ) -> dict[str, Any]:
        """Load balancer test: overloaded queue with mixed-priority impulses."""
        goals = self.goals(goal_count)
        goal_topics = [g.title.split()[1] for g in goals]  # extract topic word
        impulses = self.impulse_queue(
            queue_size,
            goal_aligned_ratio=0.20,
            priority_dist="mixed",
            goal_topics=goal_topics,
        )
        return {"impulses": impulses, "goals": goals}

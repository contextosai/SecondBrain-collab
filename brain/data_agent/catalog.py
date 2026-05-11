"""First-class semantic catalog for the Data Agent."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

try:
    import yaml as _yaml
except ImportError:  # pragma: no cover - optional dependency
    _yaml = None  # type: ignore[assignment]


_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_STATUS_FILTER_RE = re.compile(r"status\s*=\s*'([^']+)'", re.IGNORECASE)


@dataclass(frozen=True)
class PolicySpec:
    policy_id: str
    dataset_id: str
    title: str
    description: str
    severity: str = "warn"
    rule_type: str = "advisory"
    required_filter: str | None = None
    apply_by_default: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class JoinSpec:
    join_id: str
    left_dataset: str
    right_dataset: str
    left_key: str
    right_key: str
    cardinality: str = "unknown"
    description: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class MetricSpec:
    metric_id: str
    title: str
    dataset_id: str
    expression: str
    description: str = ""
    grain: str = ""
    semantic_aliases: list[str] = field(default_factory=list)
    default_filters: list[str] = field(default_factory=list)
    owners: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class EntitySpec:
    entity_id: str
    title: str
    description: str = ""
    datasets: list[str] = field(default_factory=list)
    natural_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class DatasetSpec:
    dataset_id: str
    title: str
    description: str = ""
    grain: str = ""
    source: str = ""
    caveats: str = ""
    owners: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    default_filters: list[str] = field(default_factory=list)
    policies: list[PolicySpec] = field(default_factory=list)
    joins: list[JoinSpec] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["policies"] = [policy.to_dict() for policy in self.policies]
        payload["joins"] = [join.to_dict() for join in self.joins]
        return payload


@dataclass(frozen=True)
class SemanticCatalog:
    datasets: dict[str, DatasetSpec] = field(default_factory=dict)
    metrics: dict[str, MetricSpec] = field(default_factory=dict)
    entities: dict[str, EntitySpec] = field(default_factory=dict)
    joins: dict[str, JoinSpec] = field(default_factory=dict)

    def dataset(self, dataset_id: str) -> DatasetSpec | None:
        return self.datasets.get(str(dataset_id or "").strip())

    def match_datasets(self, question: str) -> list[DatasetSpec]:
        lower = str(question or "").lower()
        matches: list[tuple[int, DatasetSpec]] = []
        for dataset in self.datasets.values():
            score = 0
            if dataset.dataset_id.lower() in lower:
                score += 5
            if dataset.title.lower() in lower:
                score += 4
            for keyword in dataset.keywords:
                token = str(keyword or "").lower()
                if token and token in lower:
                    score += 1
            if score:
                matches.append((score, dataset))
        matches.sort(key=lambda item: (-item[0], item[1].dataset_id))
        return [dataset for _, dataset in matches[:4]]

    def match_metrics(self, question: str) -> list[MetricSpec]:
        lower = str(question or "").lower()
        matches: list[tuple[int, MetricSpec]] = []
        for metric in self.metrics.values():
            score = 0
            if metric.metric_id.lower() in lower:
                score += 5
            if metric.title.lower() in lower:
                score += 4
            for alias in metric.semantic_aliases:
                token = str(alias or "").lower()
                if token and token in lower:
                    score += 1
            if score:
                matches.append((score, metric))
        matches.sort(key=lambda item: (-item[0], item[1].metric_id))
        return [metric for _, metric in matches[:4]]

    def dataset_policies(self, dataset_id: str) -> list[PolicySpec]:
        dataset = self.dataset(dataset_id)
        return list(dataset.policies) if dataset is not None else []

    def default_filters(self, dataset_id: str) -> list[str]:
        dataset = self.dataset(dataset_id)
        return list(dataset.default_filters) if dataset is not None else []

    def joins_for_datasets(self, dataset_ids: list[str]) -> list[JoinSpec]:
        requested = set(str(item or "").strip() for item in dataset_ids if item)
        found: list[JoinSpec] = []
        for join in self.joins.values():
            if join.left_dataset in requested and join.right_dataset in requested:
                found.append(join)
        return found

    def to_dict(self) -> dict[str, object]:
        return {
            "datasets": {key: value.to_dict() for key, value in self.datasets.items()},
            "metrics": {key: value.to_dict() for key, value in self.metrics.items()},
            "entities": {key: value.to_dict() for key, value in self.entities.items()},
            "joins": {key: value.to_dict() for key, value in self.joins.items()},
        }


def build_semantic_catalog(
    *,
    cards_dir: Path,
    available_sources: list[str],
) -> SemanticCatalog:
    datasets = _load_dataset_specs(cards_dir=cards_dir, available_sources=available_sources)
    metrics = _seed_metric_specs(datasets)
    entities = _seed_entity_specs(datasets)
    joins = _seed_join_specs(datasets, available_sources)
    datasets = {
        dataset_id: DatasetSpec(
            dataset_id=dataset.dataset_id,
            title=dataset.title,
            description=dataset.description,
            grain=dataset.grain,
            source=dataset.source,
            caveats=dataset.caveats,
            owners=list(dataset.owners),
            keywords=list(dataset.keywords),
            default_filters=list(dataset.default_filters),
            policies=list(dataset.policies),
            joins=[
                join
                for join in joins.values()
                if join.left_dataset == dataset_id or join.right_dataset == dataset_id
            ],
        )
        for dataset_id, dataset in datasets.items()
    }
    return SemanticCatalog(
        datasets=datasets,
        metrics=metrics,
        entities=entities,
        joins=joins,
    )


def _load_dataset_specs(
    *,
    cards_dir: Path,
    available_sources: list[str],
) -> dict[str, DatasetSpec]:
    datasets: dict[str, DatasetSpec] = {}
    if cards_dir.exists():
        for path in sorted(cards_dir.glob("*.y*ml")):
            spec = _load_dataset_card(path)
            if spec is None:
                continue
            datasets[spec.dataset_id] = spec

    for source in available_sources:
        dataset_id = str(source or "").strip()
        if not dataset_id or dataset_id in datasets:
            continue
        datasets[dataset_id] = DatasetSpec(
            dataset_id=dataset_id,
            title=dataset_id.replace("_", " ").title(),
            description=f"Queryable local dataset `{dataset_id}`.",
            keywords=[dataset_id],
        )
    return datasets


def _load_dataset_card(path: Path) -> DatasetSpec | None:
    if _yaml is None:
        return None
    try:
        raw = _yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None

    source = str(raw.get("source") or "").strip()
    dataset_id = _dataset_id_from_source(source) or str(raw.get("id") or path.stem).strip()
    caveats = str(raw.get("caveats") or "").strip()
    policies, default_filters = _policies_from_caveats(dataset_id, caveats)

    keywords = raw.get("keywords") or []
    if not isinstance(keywords, list):
        keywords = [str(keywords)]

    return DatasetSpec(
        dataset_id=dataset_id,
        title=str(raw.get("title") or dataset_id.replace("_", " ").title()),
        description=str(raw.get("description") or "").strip(),
        grain=str(raw.get("grain") or "").strip(),
        source=source,
        caveats=caveats,
        owners=[str(raw.get("owner"))] if raw.get("owner") else [],
        keywords=[str(item) for item in keywords if str(item).strip()],
        default_filters=default_filters,
        policies=policies,
    )


def _policies_from_caveats(dataset_id: str, caveats: str) -> tuple[list[PolicySpec], list[str]]:
    policies: list[PolicySpec] = []
    default_filters: list[str] = []
    if not caveats:
        return policies, default_filters

    match = _STATUS_FILTER_RE.search(caveats)
    if match:
        value = match.group(1)
        required_filter = f"status = '{value}'"
        default_filters.append(required_filter)
        policies.append(
            PolicySpec(
                policy_id=f"{dataset_id}.default_status_filter",
                dataset_id=dataset_id,
                title="Default status filter",
                description=f"Apply `{required_filter}` for clean analyses.",
                severity="warn",
                rule_type="filter",
                required_filter=required_filter,
                apply_by_default=True,
            )
        )
    if "pii" in caveats.lower() or "personal data" in caveats.lower():
        policies.append(
            PolicySpec(
                policy_id=f"{dataset_id}.privacy",
                dataset_id=dataset_id,
                title="Privacy review",
                description="Contains privacy-sensitive fields; redact or aggregate for broad audiences.",  # noqa: E501
                severity="warn",
                rule_type="privacy",
            )
        )
    return policies, default_filters


def _seed_metric_specs(datasets: dict[str, DatasetSpec]) -> dict[str, MetricSpec]:
    metrics: dict[str, MetricSpec] = {}
    for dataset_id, dataset in datasets.items():
        metrics[f"{dataset_id}.count"] = MetricSpec(
            metric_id=f"{dataset_id}.count",
            title=f"{dataset.title} Count",
            dataset_id=dataset_id,
            expression="COUNT(*)",
            description=f"Count rows from `{dataset_id}`.",
            grain=dataset.grain,
            semantic_aliases=[dataset_id, dataset.title.lower(), "count", "volume"],
            default_filters=list(dataset.default_filters),
            owners=list(dataset.owners),
        )

    if "events" in datasets:
        metrics["events.error_rate"] = MetricSpec(
            metric_id="events.error_rate",
            title="Event Error Rate",
            dataset_id="events",
            expression="SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) * 1.0 / COUNT(*)",
            description="Share of event rows ending in error status.",
            grain=datasets["events"].grain,
            semantic_aliases=["error rate", "failure rate", "error ratio", "failures"],
        )
    if "workflow_runs" in datasets:
        metrics["workflow_runs.completed_count"] = MetricSpec(
            metric_id="workflow_runs.completed_count",
            title="Completed Workflow Runs",
            dataset_id="workflow_runs",
            expression="SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END)",
            description="Completed workflow executions.",
            grain=datasets["workflow_runs"].grain,
            semantic_aliases=["workflow runs", "workflow volume", "completed workflows"],
        )
    return metrics


def _seed_entity_specs(datasets: dict[str, DatasetSpec]) -> dict[str, EntitySpec]:
    entities: dict[str, EntitySpec] = {}
    for dataset_id, dataset in datasets.items():
        entity_id = dataset_id.rstrip("s") or dataset_id
        entities[entity_id] = EntitySpec(
            entity_id=entity_id,
            title=dataset.title,
            description=dataset.description,
            datasets=[dataset_id],
            natural_keys=_guess_natural_keys(dataset),
        )
    return entities


def _seed_join_specs(
    datasets: dict[str, DatasetSpec],
    available_sources: list[str],
) -> dict[str, JoinSpec]:
    joins: dict[str, JoinSpec] = {}
    sources = set(available_sources)
    if "workflow_runs" in datasets and "workflow_run_events" in sources:
        joins["workflow_runs.workflow_run_events"] = JoinSpec(
            join_id="workflow_runs.workflow_run_events",
            left_dataset="workflow_runs",
            right_dataset="workflow_run_events",
            left_key="run_id",
            right_key="run_id",
            cardinality="one_to_many",
            description="Join workflow runs to their step-level events on run_id.",
        )
    return joins


def _guess_natural_keys(dataset: DatasetSpec) -> list[str]:
    text = " ".join([dataset.grain, dataset.description, dataset.caveats])
    keys: list[str] = []
    for token in ("event_id", "run_id", "session_id", "trace_id", "memory_id"):
        if token in text and token not in keys:
            keys.append(token)
    return keys


def _dataset_id_from_source(source: str) -> str:
    source = str(source or "").strip()
    if source.startswith("sqlite://"):
        return source.split("sqlite://", 1)[1].strip().strip("/") or ""
    if "#" in source:
        return source.rsplit("#", 1)[-1].strip()
    tokens = [token for token in _TOKEN_RE.findall(source.lower()) if token != "sqlite"]
    return tokens[-1] if tokens else ""


__all__ = [
    "DatasetSpec",
    "EntitySpec",
    "JoinSpec",
    "MetricSpec",
    "PolicySpec",
    "SemanticCatalog",
    "build_semantic_catalog",
]

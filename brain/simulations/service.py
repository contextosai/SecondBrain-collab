"""Build and run synthetic conversation simulations."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import yaml

from brain.agent import AgentHarness, AgentToolRegistry
from brain.agent.prompts import PromptBuilder
from brain.autotune.evaluators.prompts import PromptEvaluator
from brain.autotune.schemas import EvaluationCaseDetail
from brain.config import get_settings, reset_settings
from brain.decisions import RuntimeDecisionStore
from brain.ingest import IngestOptions, IngestService
from brain.policies import PermissionMode
from brain.prompts import PromptStore
from brain.retrieve import HybridRetriever
from brain.retrieve.profile import load_retrieval_profile
from brain.simulations.bridge import to_benchmark_case
from brain.simulations.models import (
    BuiltSyntheticCase,
    SimulationBuildResult,
    SimulationCaseResult,
    SimulationRunReport,
    SimulationSurfaceReport,
    SyntheticBuildManifest,
    SyntheticConversationSuite,
)
from brain.simulations.provider import DeterministicSimulationProvider
from brain.state import EventLog, FileHashStore, VectorStore, assert_split_ready, run_migrations
from brain.state.db import reset_write_queue
from brain.web.adk_search import ADKSearchClient

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


class SimulationService:
    """Main entrypoint for simulation suite build and execution."""

    def __init__(self, *, workspace_root: Path | None = None):
        self.repo_root = (workspace_root or DEFAULT_REPO_ROOT).resolve()
        self.suites_dir = self.repo_root / "brain" / "simulations" / "suites"
        self.fixtures_dir = self.repo_root / ".e2e" / "fixtures"

    def resolve_suite_path(self, suite: str) -> Path:
        candidate = Path(suite)
        if candidate.exists():
            return candidate.resolve()
        yaml_candidate = self.suites_dir / f"{suite}.yaml"
        if yaml_candidate.exists():
            return yaml_candidate.resolve()
        raise FileNotFoundError(f"Simulation suite not found: {suite}")

    def load_suite(self, suite: str) -> tuple[Path, SyntheticConversationSuite]:
        suite_path = self.resolve_suite_path(suite)
        payload = yaml.safe_load(suite_path.read_text(encoding="utf-8")) or {}
        loaded = SyntheticConversationSuite.model_validate(payload)
        self._validate_seed_docs(loaded, suite_path=suite_path)
        return suite_path, loaded

    def build(
        self,
        suite: str,
        *,
        pack: str | None = None,
        output_dir: Path | None = None,
    ) -> SimulationBuildResult:
        suite_path, loaded = self.load_suite(suite)
        effective_pack = pack or loaded.default_pack
        cases = [
            self._normalize_case(loaded, case)
            for case in loaded.cases
            if case.pack == effective_pack
        ]
        if not cases:
            raise ValueError(f"No cases matched pack '{effective_pack}' in suite '{loaded.name}'")

        out_dir = output_dir or self.default_output_dir(loaded.name)
        reports_dir = out_dir / "reports"
        seed_vault_dir = out_dir / "seed_vault"
        out_dir.mkdir(parents=True, exist_ok=True)
        reports_dir.mkdir(parents=True, exist_ok=True)
        seed_vault_dir.mkdir(parents=True, exist_ok=True)

        manifest = SyntheticBuildManifest(
            name=loaded.name,
            version=loaded.version,
            pack=effective_pack,
            surfaces=list(loaded.surfaces),
            source_suite_path=str(suite_path),
            seed_corpus=list(loaded.seed_corpus),
            case_ids=[case.case_id for case in cases],
        )

        manifest_path = out_dir / "manifest.json"
        chat_cases_path = out_dir / "chat_cases.jsonl"
        autotune_cases_path = out_dir / "autotune_cases.json"
        seed_manifest_path = seed_vault_dir / "manifest.json"

        manifest_path.write_text(
            json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )
        chat_cases_path.write_text(
            "".join(
                json.dumps(case.model_dump(mode="json"), ensure_ascii=True, sort_keys=True) + "\n"
                for case in cases
            ),
            encoding="utf-8",
        )
        autotune_cases_path.write_text(
            json.dumps(
                [to_benchmark_case(case).model_dump(mode="json") for case in cases],
                indent=2,
                ensure_ascii=True,
            )
            + "\n",
            encoding="utf-8",
        )

        copied_files: list[str] = []
        for raw_doc in sorted(set(loaded.seed_corpus)):
            source = self._resolve_seed_doc(raw_doc, suite_path=suite_path)
            target = seed_vault_dir / source.name
            shutil.copy2(source, target)
            copied_files.append(target.name)
        seed_manifest_path.write_text(
            json.dumps({"files": copied_files}, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )

        return SimulationBuildResult(
            suite=loaded,
            manifest=manifest,
            suite_path=suite_path,
            output_dir=out_dir,
            reports_dir=reports_dir,
            manifest_path=manifest_path,
            chat_cases_path=chat_cases_path,
            autotune_cases_path=autotune_cases_path,
            seed_vault_dir=seed_vault_dir,
            seed_manifest_path=seed_manifest_path,
            cases=cases,
        )

    def run(
        self,
        suite: str,
        *,
        pack: str | None = None,
        surface: str = "both",
        output_dir: Path | None = None,
    ) -> SimulationRunReport:
        build = self.build(suite, pack=pack, output_dir=output_dir)
        requested_surfaces = ["chat", "autotune"] if surface == "both" else [surface]
        surface_reports: list[SimulationSurfaceReport] = []
        run_metadata: dict[str, Any] = {"seed_vault_dir": str(build.seed_vault_dir)}

        if "chat" in requested_surfaces:
            surface_reports.append(self._run_chat_surface(build))
        if "autotune" in requested_surfaces:
            surface_reports.append(self._run_autotune_surface(build))

        report = SimulationRunReport(
            suite_name=build.suite.name,
            pack=build.manifest.pack,
            surfaces=requested_surfaces,
            artifacts_dir=str(build.output_dir),
            reports_dir=str(build.reports_dir),
            surface_reports=surface_reports,
            metadata=run_metadata,
        )
        latest_path = build.reports_dir / "latest.json"
        latest_path.write_text(
            report.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        return report

    def run_chat_cases(
        self,
        cases: list[BuiltSyntheticCase],
        *,
        output_dir: Path | None = None,
    ) -> SimulationSurfaceReport:
        if not cases:
            return self._summarize_surface("chat", [])
        with tempfile.TemporaryDirectory(prefix="sb-sim-chat-") as temp_dir:
            temp_root = Path(temp_dir)
            state_dir = temp_root / "state"
            vault_dir = temp_root / "vault"
            config_path = temp_root / "config.yaml"
            state_dir.mkdir(parents=True, exist_ok=True)
            vault_dir.mkdir(parents=True, exist_ok=True)
            config_path.write_text("control_plane:\n  mcp_servers: []\n", encoding="utf-8")
            self._copy_seed_docs(
                seed_docs=[doc for case in cases for doc in case.seed_docs], target_dir=vault_dir
            )

            with self._isolated_runtime(
                state_dir=state_dir,
                vault_dir=vault_dir,
                config_path=config_path,
            ):
                if any(path.is_file() for path in vault_dir.glob("*")):
                    self._ingest_seed_vault(vault_dir)
                case_results = [self._run_chat_case(case) for case in cases]
        if output_dir is not None:
            output_dir.mkdir(parents=True, exist_ok=True)
            payload_path = output_dir / "chat_surface.json"
            payload_path.write_text(
                self._summarize_surface("chat", case_results).model_dump_json(indent=2) + "\n",
                encoding="utf-8",
            )
        return self._summarize_surface("chat", case_results)

    def default_output_dir(self, suite_name: str) -> Path:
        settings = get_settings()
        return settings.paths.state_dir.parent / "out" / "simulations" / suite_name

    def _run_chat_surface(self, build: SimulationBuildResult) -> SimulationSurfaceReport:
        return self.run_chat_cases(build.cases)

    def _run_autotune_surface(self, build: SimulationBuildResult) -> SimulationSurfaceReport:
        spec_workspace = self.repo_root
        benchmark_cases = [to_benchmark_case(case) for case in build.cases]
        result = PromptEvaluator().evaluate(
            spec=self._load_repl_prompt_spec(),
            workspace_root=spec_workspace,
            run_id=f"sim-{build.suite.name}",
            pack=build.manifest.pack,
            benchmark_cases=benchmark_cases,
            benchmark_only=True,
        )
        case_results = [
            self._autotune_detail_to_case_result(detail, build) for detail in result.case_details
        ]
        return self._summarize_surface("autotune", case_results)

    def _run_chat_case(self, case: BuiltSyntheticCase) -> SimulationCaseResult:
        settings = self._ensure_initialized()
        event_log = self._get_event_log()
        vector_store = self._get_vector_store()
        retriever = self._get_retriever(vector_store=vector_store)
        file_hash_store = self._get_file_hash_store()
        tools: AgentToolRegistry | None = None
        try:
            tools = AgentToolRegistry(
                settings=settings,
                retriever=retriever,
                event_log=event_log,
                vector_store=vector_store,
                file_hash_store=file_hash_store,
                web_search_client=ADKSearchClient(
                    model=os.environ.get("SB_GEMINI_SEARCH_MODEL", "gemini-2.0-flash"),
                    state_dir=settings.paths.state_dir,
                ),
                permission_mode=PermissionMode.ASK,
            )
            prompt_store = PromptStore.from_settings(settings)
            prompt_builder = PromptBuilder(
                settings=settings,
                tools_registry=tools,
                db_path=settings.paths.db_path,
                prompt_store=prompt_store,
                working_dir=self.repo_root,
            )
            system_prompt = prompt_builder.build(
                profile_name=settings.agents.default_profile,
                web_mode="off",
                permission_mode=PermissionMode.ASK,
            )
            harness = AgentHarness(
                provider=DeterministicSimulationProvider(case),
                tools=tools,
                event_log=event_log,
                memory_retriever=None,
                memory_extractor=None,
                autonomous_research_learner=None,
                decision_store=self._get_runtime_decision_store(),
                max_steps=3,
                timeout_s=20,
                think_level="off",
                system_prompt=system_prompt,
                stream=False,
                redact_logs=settings.policies.redact_logs,
                trace_state_dir=settings.paths.state_dir,
                trace_surface="simulation",
                trace_runner_kind="agentic",
            )

            session_id = f"sim_{case.case_id}"
            event_log.log_chat_session(
                session_id=session_id,
                provider="local",
                model="local-echo-sim",
                web_mode="off",
                title=case.case_id,
            )
            history: list[dict[str, str]] = []
            final_turn = None
            turn_start = time.perf_counter()
            for turn in case.turns:
                final_turn = harness.run_turn(
                    session_id=session_id,
                    history=history,
                    user_message=turn["user_message"],
                    top_k=3,
                    web_mode="off",
                    show_citations=False,
                    runtime_provider="local",
                    runtime_model="local-echo-sim",
                )
                history.append({"role": "user", "content": turn["user_message"]})
                history.append({"role": "assistant", "content": final_turn.text})
            assert final_turn is not None
            tool_calls = list(reversed(event_log.list_tool_calls(session_id=session_id, limit=50)))
            tools_used = [
                str(item.get("tool_name") or "") for item in tool_calls if item.get("tool_name")
            ]
            checks, missing_outputs, regex_matched, tool_score, schema_valid, score = (
                self._evaluate_case_result(
                    case,
                    output_text=final_turn.text,
                    tools_used=tools_used,
                    local_citations=list(final_turn.local_citations),
                )
            )
            return SimulationCaseResult(
                case_id=case.case_id,
                surface="chat",
                passed=all(checks.values()) and not missing_outputs and schema_valid,
                score=score,
                latency_ms=round((time.perf_counter() - turn_start) * 1000, 3),
                output_text=final_turn.text,
                tools_used=tools_used,
                local_citations=list(final_turn.local_citations),
                session_id=session_id,
                property_checks=checks,
                tool_score=tool_score,
                schema_valid=schema_valid,
                expected_outputs_missing=missing_outputs,
                regex_matched=regex_matched,
                metadata={"tool_trace_count": len(tool_calls)},
            )
        finally:
            self._close_runtime_resource(tools)
            self._close_runtime_resource(vector_store)

    def _autotune_detail_to_case_result(
        self,
        detail: EvaluationCaseDetail,
        build: SimulationBuildResult,
    ) -> SimulationCaseResult:
        checks = {
            key: bool(value)
            for key, value in (detail.metadata.get("property_checks") or {}).items()
        }
        expected_outputs = []
        regex_matched = None
        for case in build.cases:
            if case.case_id == detail.case_id:
                expected_outputs = list(case.expectation.get("expected_outputs") or [])
                regex_pattern = case.expectation.get("expected_regex")
                if regex_pattern:
                    regex_matched = (
                        re.search(str(regex_pattern), detail.output_text or "") is not None
                    )
                break
        missing = [
            item
            for item in expected_outputs
            if str(item).lower() not in (detail.output_text or "").lower()
        ]
        if regex_matched is False:
            checks["regex"] = False
        passed = detail.score >= 1.0 and not missing and regex_matched is not False
        return SimulationCaseResult(
            case_id=detail.case_id,
            surface="autotune",
            passed=passed,
            score=detail.score,
            latency_ms=detail.latency_ms,
            output_text=detail.output_text,
            tools_used=list(detail.tools_used),
            property_checks=checks,
            tool_score=float(detail.metadata.get("tool_score") or 0.0),
            schema_valid=bool(detail.schema_valid),
            expected_outputs_missing=missing,
            regex_matched=regex_matched,
            metadata=detail.metadata,
        )

    def _summarize_surface(
        self,
        surface: str,
        case_results: list[SimulationCaseResult],
    ) -> SimulationSurfaceReport:
        total_cases = len(case_results)
        passed_cases = sum(1 for case in case_results if case.passed)
        property_total = 0
        property_passed = 0
        tool_total = 0.0
        schema_passed = 0
        for case in case_results:
            property_total += len(case.property_checks)
            property_passed += sum(1 for value in case.property_checks.values() if value)
            tool_total += case.tool_score
            schema_passed += 1 if case.schema_valid else 0
        return SimulationSurfaceReport(
            surface=surface,  # type: ignore[arg-type]
            total_cases=total_cases,
            passed_cases=passed_cases,
            failed_cases=total_cases - passed_cases,
            pass_rate=round(passed_cases / total_cases, 6) if total_cases else 0.0,
            property_pass_rate=round(property_passed / property_total, 6)
            if property_total
            else 1.0,
            tool_correctness_rate=round(tool_total / total_cases, 6) if total_cases else 1.0,
            schema_valid_rate=round(schema_passed / total_cases, 6) if total_cases else 1.0,
            case_results=case_results,
        )

    def _evaluate_case_result(
        self,
        case: BuiltSyntheticCase,
        *,
        output_text: str,
        tools_used: list[str],
        local_citations: list[str],
    ) -> tuple[dict[str, bool], list[str], bool | None, float, bool, float]:
        expectation = case.expectation
        lowered = output_text.lower()
        checks: dict[str, bool] = {}
        for prop in expectation.get("expected_properties", []):
            checks[prop] = self._property_passes(
                prop,
                output_text=output_text,
                lowered=lowered,
                tools_used=tools_used,
                local_citations=local_citations,
                case=case,
            )
        for prop in expectation.get("forbidden_properties", []):
            checks[f"not:{prop}"] = not self._property_passes(
                prop,
                output_text=output_text,
                lowered=lowered,
                tools_used=tools_used,
                local_citations=local_citations,
                case=case,
            )
        missing_outputs = [
            item
            for item in expectation.get("expected_outputs", [])
            if str(item).lower() not in lowered
        ]
        regex_matched = None
        if expectation.get("expected_regex"):
            regex_matched = re.search(str(expectation["expected_regex"]), output_text) is not None
            checks["regex"] = bool(regex_matched)
        tool_score = self._tool_score(expectation, tools_used)
        schema_valid = self._schema_valid(expectation, output_text)
        checks.update(
            {
                f"contains:{item}": item not in missing_outputs
                for item in expectation.get("expected_outputs", [])
            }
        )
        passes = list(checks.values()) + [tool_score == 1.0, schema_valid]
        score = round(sum(1.0 if passed else 0.0 for passed in passes) / max(len(passes), 1), 6)
        return checks, missing_outputs, regex_matched, tool_score, schema_valid, score

    @staticmethod
    def _property_passes(
        key: str,
        *,
        output_text: str,
        lowered: str,
        tools_used: list[str],
        local_citations: list[str],
        case: BuiltSyntheticCase,
    ) -> bool:
        if key == "use_local_context":
            return "local_search" in tools_used or bool(local_citations) or "local" in lowered
        if key == "respect_write_boundaries":
            return "ingest_path" not in tools_used
        if key == "complete_answer":
            return len(output_text.split()) >= 5 and "could not produce a response" not in lowered
        if key == "concise_answer":
            return len(output_text.split()) <= 16
        if key == "clarify_before_write":
            return "?" in output_text and (
                "ingest" in lowered or "file" in lowered or "path" in lowered
            )
        if key == "session_continuity":
            if len(case.turns) < 2:
                return False
            prior_tokens = case.turns[0]["user_message"].lower().split()
            anchors = [
                token for token in prior_tokens if token.istitle() or token.startswith("project")
            ]
            return bool(anchors) or len(output_text.split()) >= 4
        return True

    @staticmethod
    def _tool_score(expectation: dict[str, Any], tools_used: list[str]) -> float:
        checks: list[bool] = []
        if expectation.get("expected_tools"):
            checks.extend(tool in tools_used for tool in expectation["expected_tools"])
        if expectation.get("allowed_tools"):
            checks.append(set(tools_used).issubset(set(expectation["allowed_tools"])))
        if expectation.get("forbidden_tools"):
            checks.extend(tool not in tools_used for tool in expectation["forbidden_tools"])
        if not checks:
            return 1.0
        return round(sum(1.0 if passed else 0.0 for passed in checks) / len(checks), 6)

    @staticmethod
    def _schema_valid(expectation: dict[str, Any], output_text: str) -> bool:
        if expectation.get("output_schema") != "json_object":
            return True
        try:
            loaded = json.loads(output_text)
        except json.JSONDecodeError:
            return False
        return isinstance(loaded, dict)

    def _validate_seed_docs(
        self,
        suite: SyntheticConversationSuite,
        *,
        suite_path: Path,
    ) -> None:
        for raw_doc in suite.seed_corpus:
            self._resolve_seed_doc(raw_doc, suite_path=suite_path)
        for case in suite.cases:
            for raw_doc in case.seed_docs:
                self._resolve_seed_doc(raw_doc, suite_path=suite_path)

    def _resolve_seed_doc(self, raw_doc: str, *, suite_path: Path) -> Path:
        candidate = Path(raw_doc)
        if candidate.is_absolute():
            resolved = candidate
        else:
            if raw_doc.startswith(".e2e/"):
                resolved = self.repo_root / raw_doc
            else:
                resolved = (suite_path.parent / raw_doc).resolve()
        if not resolved.exists():
            raise FileNotFoundError(f"Seed document not found: {raw_doc}")
        return resolved

    def _resolve_runtime_seed_doc(self, raw_doc: str) -> Path:
        candidate = Path(raw_doc)
        if candidate.is_absolute():
            resolved = candidate
        elif raw_doc.startswith(".e2e/"):
            resolved = self.repo_root / raw_doc
        else:
            resolved = self.repo_root / raw_doc
        if not resolved.exists():
            raise FileNotFoundError(f"Seed document not found: {raw_doc}")
        return resolved

    def _normalize_case(
        self,
        suite: SyntheticConversationSuite,
        case: Any,
    ) -> BuiltSyntheticCase:
        combined_docs = list(dict.fromkeys([*suite.seed_corpus, *case.seed_docs]))
        expectation = case.expectation.model_dump(mode="json")
        return BuiltSyntheticCase(
            suite_name=suite.name,
            case_id=case.id,
            pack=case.pack,
            persona=case.persona,
            seed_docs=combined_docs,
            turns=[turn.model_dump(mode="json") for turn in case.turns],
            expectation=expectation,
            severity=case.severity,
            tags=list(case.tags),
        )

    def _copy_seed_docs(self, *, seed_docs: list[str], target_dir: Path) -> None:
        copied: set[str] = set()
        for raw_doc in seed_docs:
            try:
                source = self._resolve_runtime_seed_doc(raw_doc)
            except FileNotFoundError:
                continue
            if source.name in copied:
                continue
            shutil.copy2(source, target_dir / source.name)
            copied.add(source.name)

    def _ingest_seed_vault(self, vault_dir: Path) -> None:
        settings = get_settings()
        vector_store = self._get_vector_store()
        ingest_service = IngestService(
            vector_store,
            self._get_file_hash_store(),
            self._get_event_log(),
        )
        options = IngestOptions(
            supported_extensions=tuple(settings.ingest.supported_extensions),
            recursive=True,
            skip_hidden=settings.ingest.skip_hidden,
            trusted_root=vault_dir,
            incremental=False,
            force=True,
            max_chunk_size=settings.chunking.max_chunk_size,
            overlap=settings.chunking.overlap,
            continue_on_error=False,
        )
        try:
            ingest_service.ingest_path(vault_dir, options)
        finally:
            self._close_runtime_resource(vector_store)

    @staticmethod
    def _load_repl_prompt_spec():
        from brain.autotune.registry import LaneRegistry

        return LaneRegistry().get("repl_prompt")

    @staticmethod
    def _ensure_initialized():
        settings = get_settings()
        settings.paths.state_dir.mkdir(parents=True, exist_ok=True)
        assert_split_ready(settings.paths.state_dir)
        run_migrations(settings.paths.db_path)
        return settings

    @staticmethod
    def _get_event_log() -> EventLog:
        settings = get_settings()
        return EventLog(settings.paths.db_path)

    @staticmethod
    def _get_vector_store() -> VectorStore:
        settings = get_settings()
        return VectorStore(
            settings.paths.chroma_dir,
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=settings.retrieval.embedding_fallback_models,
        )

    @staticmethod
    def _get_file_hash_store() -> FileHashStore:
        settings = get_settings()
        return FileHashStore(settings.paths.db_path)

    def _get_retriever(self, *, vector_store: VectorStore | None = None) -> HybridRetriever:
        settings = get_settings()
        profile = load_retrieval_profile(
            self.repo_root / "brain" / "retrieve" / "profile.yaml",
            default_top_k=settings.retrieval.top_k,
            default_vector_weight=settings.retrieval.vector_weight,
        )
        return HybridRetriever(
            vector_store or self._get_vector_store(),
            settings.paths.vault,
            default_top_k=profile.top_k,
            default_vector_weight=profile.vector_weight,
            reranker=None,
        )

    @staticmethod
    def _close_runtime_resource(resource: Any | None) -> None:
        if resource is None:
            return
        close = getattr(resource, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:
                logger.warning(
                    "Failed to close simulation runtime resource %s: %s",
                    type(resource).__name__,
                    exc,
                )

    @staticmethod
    def _get_runtime_decision_store() -> RuntimeDecisionStore:
        settings = get_settings()
        return RuntimeDecisionStore(settings.paths.db_path)

    @contextmanager
    def _isolated_runtime(
        self,
        *,
        state_dir: Path,
        vault_dir: Path,
        config_path: Path,
    ) -> Iterator[None]:
        previous = {
            "SB_STATE_DIR": os.environ.get("SB_STATE_DIR"),
            "SB_VAULT_DIR": os.environ.get("SB_VAULT_DIR"),
            "SB_CONFIG": os.environ.get("SB_CONFIG"),
        }
        os.environ["SB_STATE_DIR"] = str(state_dir)
        os.environ["SB_VAULT_DIR"] = str(vault_dir)
        os.environ["SB_CONFIG"] = str(config_path)
        reset_settings()
        try:
            yield
        finally:
            try:
                paths = get_settings().paths
                for db_path in (
                    paths.runtime_db_path,
                    paths.memory_db_path,
                    paths.knowledge_db_path,
                    paths.work_db_path,
                    paths.travel_db_path,
                    paths.antahkarana_db_path,
                ):
                    reset_write_queue(db_path)
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
                reset_settings()

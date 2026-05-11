"""High-level MCP orchestration facade for CLI and agent integrations."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.config import Settings
from brain.ingest import IngestService
from brain.orchestrator.approvals import ApprovalStore

from .approval_memory import MCPApprovalMemoryStore
from .approvals import MCPApprovalManager
from .auth import auth_readiness
from .client import stdio_launch_error
from .context import MCPContextIngestor, resource_payload_to_text
from .context_compiler import MCPContextCompiler
from .discovery import MCPDiscoveryService
from .evals import MCPEvalRunner, load_scenarios
from .executor import MCPExecutor
from .feedback import MCPFeedbackService
from .governance import MCPGovernanceStore
from .health import MCPHealthMonitor
from .models import (
    CapabilityExposureResult,
    CompiledContextArtifact,
    DiscoveryResult,
    McpEvalRun,
    McpIntelligenceSnapshot,
    McpOutcomeFeedback,
    PromptTemplateResult,
    ResourceReadResult,
)
from .registry import MCPServerRegistry
from .reports import MCPReportService
from .router import MCPCapabilityRouter
from .scoring import MCPScoringService
from .stats import MCPStatsService
from .traces import MCPTracer


class MCPService:
    """Governed MCP facade over registry, discovery, execution, and ingestion."""

    def __init__(
        self,
        settings: Settings,
        *,
        event_log: Any | None = None,
        vector_store: Any | None = None,
        file_hash_store: Any | None = None,
    ) -> None:
        self.settings = settings
        self.event_log = event_log
        self.registry = MCPServerRegistry.from_settings(settings)
        self.discovery = MCPDiscoveryService(settings)
        self.executor = MCPExecutor(settings, event_log=event_log)
        self.tracer = MCPTracer(event_log)
        self.router = MCPCapabilityRouter()
        self.health = MCPHealthMonitor()
        self.approval_store = ApprovalStore(settings.paths.db_path)
        self.approval_memory = MCPApprovalMemoryStore(settings.paths.db_path)
        self.governance = MCPGovernanceStore(settings.paths.db_path)
        self.stats = MCPStatsService(settings.paths.db_path)
        self.scoring = MCPScoringService()
        self.evals = MCPEvalRunner(db_path=settings.paths.db_path, service=self)
        self.feedback = MCPFeedbackService(db_path=settings.paths.db_path, event_log=event_log)
        self.reports = MCPReportService(state_dir=settings.paths.state_dir)
        self.approvals = MCPApprovalManager(
            service=self,
            approval_store=self.approval_store,
            memory_store=self.approval_memory,
        )
        self._context_ingestor: MCPContextIngestor | None = None
        self._context_compiler: MCPContextCompiler | None = None
        if event_log is not None and vector_store is not None and file_hash_store is not None:
            self._context_ingestor = MCPContextIngestor(
                settings=settings,
                ingest_service=IngestService(vector_store, file_hash_store, event_log),
            )
            self._context_compiler = MCPContextCompiler(self._context_ingestor)

    def list_servers(self) -> list[dict[str, Any]]:
        host_statuses = {row.server: row for row in self.executor.client.list_server_statuses()}
        reputation = {row.server_id: row for row in self.server_scores()}
        payload: list[dict[str, Any]] = []
        for server in self.registry.list_servers():
            status = host_statuses.get(server.server_id)
            auth_ok, auth_source = auth_readiness(server)
            runtime = self.health.snapshot(server)
            score = reputation.get(server.server_id)
            payload.append(
                {
                    **server.to_dict(),
                    "compatible": bool(status.compatible) if status else False,
                    "status_reason": status.reason if status else "unavailable",
                    "auth_ready": auth_ok,
                    "auth_source": auth_source,
                    "runtime_state": runtime.to_dict(),
                    "reputation": score.to_dict() if score is not None else None,
                    "quarantined": self.governance.is_quarantined(server.server_id),
                }
            )
        return payload

    def discover(
        self,
        *,
        server_id: str | None = None,
        refresh: bool = False,
    ) -> list[DiscoveryResult]:
        results = self.discovery.discover_results(server=server_id, refresh=refresh)
        for result in results:
            self.tracer.discovery_completed(result)
        return results

    def expose_capabilities(
        self,
        *,
        intent: str,
        agent_profile: str,
        enabled_tool_sets: tuple[str, ...] = (),
        server_id: str | None = None,
        kind: str | None = None,
        limit: int = 12,
        refresh: bool = False,
        session_id: str | None = None,
    ) -> CapabilityExposureResult:
        capabilities = self.discovery.discover(server=server_id, refresh=refresh)
        if kind:
            capabilities = [
                capability for capability in capabilities if capability.kind.value == kind
            ]
        quality_scores = {row.qualified_name: row for row in self.capability_scores()}
        server_scores = {row.server_id: row for row in self.server_scores()}
        approval_memory = self._approval_memory_map()
        exposure = self.router.expose(
            capabilities=capabilities,
            intent=intent,
            agent_profile=agent_profile,
            enabled_tool_sets=enabled_tool_sets,
            limit=limit,
            quality_scores=quality_scores,
            server_scores=server_scores,
            pinned=self.governance.pinned_capabilities(),
            banned=self.governance.banned_capabilities(),
            approval_memory=approval_memory,
        )
        self.tracer.exposure_selected(exposure, session_id=session_id)
        return exposure

    def call_tool(
        self,
        *,
        server_id: str,
        capability_name: str,
        arguments: dict[str, Any],
        confirm: bool = False,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        blocked = self._governance_block(server_id=server_id, capability_name=capability_name)
        if blocked is not None:
            return blocked
        result = self.executor.call_tool(
            server=server_id,
            tool_name=capability_name,
            arguments=arguments,
            confirm=confirm,
            session_id=session_id,
            trace_id=trace_id,
        )
        self._emit_score_updates(server_id=server_id, capability_name=capability_name)
        return result.to_dict()

    def read_resource(
        self,
        *,
        server_id: str,
        resource_name: str,
        confirm: bool = False,
        session_id: str | None = None,
        trace_id: str | None = None,
        store: bool = False,
    ) -> ResourceReadResult:
        blocked = self._governance_block(server_id=server_id, capability_name=resource_name)
        if blocked is not None:
            return ResourceReadResult(
                server_id=server_id,
                resource_name=resource_name,
                payload={"error": blocked["error_message"], "error_code": blocked["error_code"]},
            )
        execution = self.executor.read_resource(
            server=server_id,
            uri=resource_name,
            confirm=confirm,
            session_id=session_id,
            trace_id=trace_id,
        )
        if not execution.success:
            return ResourceReadResult(
                server_id=server_id,
                resource_name=resource_name,
                payload={"error": execution.error_message, "error_code": execution.error_code},
                trace_id=execution.trace_id,
            )
        payload = dict(execution.output or {})
        text = resource_payload_to_text(server=server_id, uri=resource_name, payload=payload)
        server = self.registry.get(server_id)
        should_store = store or bool(server and server.compile_on_read)
        if should_store and self._context_ingestor is not None and server is not None:
            stored = self._context_ingestor.ingest_resource(
                server=server_id,
                uri=resource_name,
                payload=payload,
            )
            self._emit_score_updates(server_id=server_id, capability_name=resource_name)
            return ResourceReadResult(
                server_id=stored.server_id,
                resource_name=stored.resource_name,
                payload=payload,
                text=stored.text,
                trace_id=execution.trace_id,
                stored_path=stored.stored_path,
                ingest_summary=stored.ingest_summary,
            )
        self._emit_score_updates(server_id=server_id, capability_name=resource_name)
        return ResourceReadResult(
            server_id=server_id,
            resource_name=resource_name,
            payload=payload,
            text=text,
            trace_id=execution.trace_id,
        )

    def get_prompt(
        self,
        *,
        server_id: str,
        prompt_name: str,
        arguments: dict[str, Any],
        confirm: bool = False,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> PromptTemplateResult:
        blocked = self._governance_block(server_id=server_id, capability_name=prompt_name)
        if blocked is not None:
            return PromptTemplateResult(
                server_id=server_id,
                prompt_name=prompt_name,
                payload={"error": blocked["error_message"], "error_code": blocked["error_code"]},
                trace_id=trace_id,
            )
        execution = self.executor.get_prompt(
            server=server_id,
            name=prompt_name,
            arguments=arguments,
            confirm=confirm,
            session_id=session_id,
            trace_id=trace_id,
        )
        payload = dict(execution.output or {})
        if not execution.success:
            payload = {"error": execution.error_message, "error_code": execution.error_code}
        self._emit_score_updates(server_id=server_id, capability_name=prompt_name)
        return PromptTemplateResult(
            server_id=server_id,
            prompt_name=prompt_name,
            payload=payload,
            trace_id=execution.trace_id,
        )

    def compile_resource(
        self,
        *,
        server_id: str,
        resource_name: str,
        session_id: str | None = None,
        store: bool = True,
    ) -> CompiledContextArtifact | dict[str, Any]:
        server = self.registry.get(server_id)
        if server is None:
            return {"error": f"Unknown MCP server: {server_id}"}
        if not server.durable_ingestion_allowed:
            return {"error": f"Durable ingestion is disabled for server: {server_id}"}
        if self._context_compiler is None:
            return {"error": "Context compiler is unavailable in this process"}
        read_result = self.read_resource(
            server_id=server_id,
            resource_name=resource_name,
            session_id=session_id,
            store=False,
        )
        if "error" in read_result.payload:
            return {
                "error": read_result.payload.get("error"),
                "error_code": read_result.payload.get("error_code"),
            }
        artifact = self._context_compiler.compile_resource(
            server=server,
            resource_uri=resource_name,
            payload=read_result.payload,
        )
        self.tracer.resource_compiled(artifact, session_id=session_id)
        self._emit_score_updates(server_id=server_id, capability_name=resource_name)
        return artifact

    def warmup(self, *, refresh: bool = True) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        ok = True
        for server in self.registry.list_servers(enabled_only=True):
            probe_ok, probe_reason = self.executor.client.probe_server(server=server.server_id)
            discovery = self.discover(server_id=server.server_id, refresh=refresh)
            errors = discovery[0].errors if discovery else ("warmup_failed",)
            merged_errors = list(errors)
            if not probe_ok:
                merged_errors.append(f"probe:{probe_reason}")
            if merged_errors:
                ok = False
            rows.append(
                {
                    "server_id": server.server_id,
                    "errors": merged_errors,
                    "capability_count": len(discovery[0].capabilities) if discovery else 0,
                }
            )
        return {"ok": ok, "servers": rows}

    def capability_scores(self) -> list[Any]:
        usage = self.stats.capability_usage()
        return self.scoring.capability_scores(usage)

    def server_scores(self) -> list[Any]:
        usage = self.stats.capability_usage()
        return self.scoring.server_scores(
            usage,
            servers=self.registry.list_servers(),
            quarantined_servers={
                row.target_id
                for row in self.governance.list_active(target_type="server", action="quarantine")
            },
        )

    def explain(
        self,
        *,
        server_id: str,
        capability_name: str,
        kind: str,
        intent: str,
        agent_profile: str,
        enabled_tool_sets: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        capability = self.discovery.find_capability(
            server=server_id, name=capability_name, kind=kind
        )
        server = self.registry.get(server_id)
        if capability is None or server is None:
            return {"error": "capability_not_found"}
        policy = self.executor._policy_decision(  # noqa: SLF001 - explain path intentionally reuses runtime policy evaluation
            server,
            capability,
            self.executor._build_request_for_explain(
                server_id=server_id, capability_name=capability_name, kind=kind
            ),
        )
        exposure = self.expose_capabilities(
            intent=intent or capability.description or capability.name,
            agent_profile=agent_profile,
            enabled_tool_sets=enabled_tool_sets,
            server_id=server_id,
            kind=kind,
            limit=12,
            refresh=False,
        )
        preview = "{}"
        quality = next(
            (
                item
                for item in self.capability_scores()
                if item.qualified_name == capability.qualified_name
            ),
            None,
        )
        server_score = next(
            (item for item in self.server_scores() if item.server_id == server_id), None
        )
        remembered = [
            row.to_dict()
            for row in self.approval_memory.list_records(
                active_only=True, server_id=server_id, capability_name=capability_name
            )
        ]
        return {
            "server_id": server_id,
            "name": capability.name,
            "qualified_name": capability.qualified_name,
            "kind": capability.kind.value,
            "description": capability.description,
            "safety": capability.safety.to_dict(),
            "auth": capability.auth.to_dict(),
            "cost": capability.cost.to_dict(),
            "policy": policy.to_dict(),
            "exposed_for_intent": any(item.name == capability.name for item in exposure.selected),
            "argument_preview": preview,
            "quality_score": quality.to_dict() if quality is not None else None,
            "server_reputation": server_score.to_dict() if server_score is not None else None,
            "remembered_approvals": remembered,
            "governance": {
                "quarantined": self.governance.is_quarantined(server_id),
                "pinned": capability.qualified_name in self.governance.pinned_capabilities(),
                "banned": capability.qualified_name in self.governance.banned_capabilities(),
            },
        }

    def list_approvals(self, *, session_id: str | None = None) -> list[dict[str, Any]]:
        if session_id:
            return self.approvals.list_session(session_id)
        return self.approvals.list_memory()

    def explain_approval(self, memory_id: str) -> dict[str, Any] | None:
        return self.approvals.explain_memory(memory_id)

    def revoke_approval(self, memory_id: str, *, reason: str) -> dict[str, Any] | None:
        return self.approvals.revoke_memory(memory_id, reason=reason)

    def quarantine_server(self, server_id: str, *, rationale: str) -> dict[str, Any]:
        record = self.governance.set_override(
            target_type="server",
            target_id=server_id,
            action="quarantine",
            rationale=rationale,
        )
        self.tracer.governance_decision(record)
        return record.to_dict()

    def unquarantine_server(self, server_id: str) -> dict[str, Any] | None:
        active = [
            row
            for row in self.governance.list_active(target_type="server", action="quarantine")
            if row.target_id == server_id
        ]
        if not active:
            return None
        revoked = self.governance.revoke(active[0].record_id)
        if revoked is None:
            return None
        decision = type(active[0])(
            record_id=active[0].record_id,
            decision_type=active[0].decision_type,
            target_id=active[0].target_id,
            action="unquarantine",
            rationale=active[0].rationale,
            created_at=active[0].created_at,
            revoked_at=revoked.revoked_at,
            metadata=active[0].metadata,
        )
        self.tracer.governance_decision(decision)
        return revoked.to_dict()

    def pin_capability(
        self, server_id: str, capability_name: str, *, rationale: str
    ) -> dict[str, Any]:
        record = self.governance.set_override(
            target_type="capability",
            target_id=f"{server_id}:{capability_name}",
            action="pin",
            rationale=rationale,
        )
        self.tracer.governance_decision(record)
        return record.to_dict()

    def ban_capability(
        self, server_id: str, capability_name: str, *, rationale: str
    ) -> dict[str, Any]:
        record = self.governance.set_override(
            target_type="capability",
            target_id=f"{server_id}:{capability_name}",
            action="ban",
            rationale=rationale,
        )
        self.tracer.governance_decision(record)
        return record.to_dict()

    def unban_capability(self, server_id: str, capability_name: str) -> dict[str, Any] | None:
        target_id = f"{server_id}:{capability_name}"
        active = [
            row
            for row in self.governance.list_active(target_type="capability", action="ban")
            if row.target_id == target_id
        ]
        if not active:
            return None
        revoked = self.governance.revoke(active[0].record_id)
        if revoked is None:
            return None
        return revoked.to_dict()

    def run_eval(
        self,
        *,
        suite: str,
        scenario_path: str | None = None,
        ablate_capability: str | None = None,
        ablate_server: str | None = None,
        approval_memory_enabled: bool = True,
    ) -> McpEvalRun:
        scenarios = load_scenarios(Path(scenario_path) if scenario_path else None)
        eval_run_id = f"mcpeval_{uuid4().hex[:12]}"
        self.tracer.eval_started(eval_run_id=eval_run_id, suite=suite)
        run = self.evals.run(
            suite=suite,
            scenarios=scenarios,
            eval_run_id=eval_run_id,
            ablate_capability=ablate_capability,
            ablate_server=ablate_server,
            approval_memory_enabled=approval_memory_enabled,
        )
        self.tracer.eval_completed(run)
        return run

    def eval_report(self, *, suite: str | None = None) -> dict[str, Any] | None:
        return self.evals.latest_report(suite=suite)

    def record_feedback(
        self,
        *,
        session_id: str,
        task: str,
        success: bool,
        notes: str = "",
        used_capabilities: tuple[str, ...] = (),
    ) -> McpOutcomeFeedback:
        payload = self.feedback.record(
            session_id=session_id,
            task=task,
            success=success,
            notes=notes,
            used_capabilities=used_capabilities,
        )
        for qualified_name in payload.used_capabilities:
            if ":" not in qualified_name:
                continue
            server_id, capability_name = qualified_name.split(":", 1)
            self._emit_score_updates(server_id=server_id, capability_name=capability_name)
        return payload

    def recent_feedback(self, *, limit: int = 20) -> list[dict[str, Any]]:
        return [row.to_dict() for row in self.feedback.list_recent(limit=limit)]

    def snapshot_report(self, *, write: bool = True) -> McpIntelligenceSnapshot:
        snapshot = self.reports.build_snapshot(
            capability_scores=self.capability_scores(),
            server_scores=self.server_scores(),
            approval_stats=self.stats.approval_memory_stats(),
            feedback_summary=self.feedback.summary(),
        )
        return self.reports.write_snapshot(snapshot) if write else snapshot

    def latest_snapshot(self) -> dict[str, str] | None:
        return self.reports.latest_snapshot()

    def doctor(self, *, deep: bool = False) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        overall_ok = True
        server_scores = {row.server_id: row for row in self.server_scores()}
        for server in self.registry.list_servers():
            row = {
                "server_id": server.server_id,
                "enabled": server.enabled,
                "transport": server.transport,
                "status": "ok",
                "checks": [],
            }
            auth_ok, auth_source = auth_readiness(server)
            row["auth_ready"] = auth_ok
            row["auth_source"] = auth_source
            if server.transport == "stdio":
                zero_trust_error = stdio_launch_error(self.settings, server)
                if zero_trust_error:
                    row["status"] = "error"
                    row["checks"].append(f"zero_trust:{zero_trust_error}")
                elif not server.command:
                    row["status"] = "error"
                    row["checks"].append("missing_stdio_command")
                elif "/" not in server.command and shutil.which(server.command) is None:
                    row["status"] = "error"
                    row["checks"].append("command_not_found")
            if server.transport == "remote_http" and not server.url:
                row["status"] = "error"
                row["checks"].append("missing_url")
            if not auth_ok:
                row["status"] = "warn" if row["status"] == "ok" else row["status"]
                row["checks"].append(auth_source)
            if self.governance.is_quarantined(server.server_id):
                row["status"] = "warn" if row["status"] == "ok" else row["status"]
                row["checks"].append("manual_quarantine")
            if not server.enabled:
                row["status"] = "disabled"
                row["checks"].append("server_disabled")
                checks.append(row)
                continue
            discovery = self.discovery.discover_results(server=server.server_id, refresh=True)
            if discovery and discovery[0].errors:
                row["status"] = "warn" if row["status"] != "error" else row["status"]
                row["checks"].extend(discovery[0].errors)
            probe_ok, probe_reason = self.executor.client.probe_server(server=server.server_id)
            if not probe_ok:
                row["status"] = "warn" if row["status"] == "ok" else row["status"]
                row["checks"].append(f"probe:{probe_reason}")
            row["runtime_state"] = self.health.snapshot(server).to_dict()
            if deep:
                score = server_scores.get(server.server_id)
                row["reputation"] = score.to_dict() if score is not None else None
            if row["status"] == "error":
                overall_ok = False
            checks.append(row)
        payload = {
            "ok": overall_ok and all(item["status"] in {"ok", "disabled"} for item in checks),
            "servers": checks,
        }
        if deep:
            payload["approval_memory"] = self.stats.approval_memory_stats()
            payload["top_capabilities"] = [row.to_dict() for row in self.capability_scores()[:10]]
            payload["feedback"] = self.feedback.summary()
            payload["latest_snapshot"] = self.latest_snapshot()
        return payload

    def _approval_memory_map(self) -> dict[str, str]:
        decisions: dict[str, str] = {}
        for row in self.approval_memory.list_records(active_only=True):
            key = f"{row.server_id}:{row.capability_name}"
            if row.capability_name:
                decisions[key] = row.decision
        return decisions

    def _emit_score_updates(self, *, server_id: str, capability_name: str) -> None:
        quality = next(
            (
                item
                for item in self.capability_scores()
                if item.qualified_name == f"{server_id}:{capability_name}"
            ),
            None,
        )
        if quality is not None:
            self.tracer.capability_score_updated(quality)
        server_score = next(
            (item for item in self.server_scores() if item.server_id == server_id), None
        )
        if server_score is not None:
            self.tracer.server_reputation_changed(server_score)

    def _governance_block(self, *, server_id: str, capability_name: str) -> dict[str, Any] | None:
        qualified_name = f"{server_id}:{capability_name}"
        if self.governance.is_quarantined(server_id):
            return {
                "success": False,
                "server_id": server_id,
                "capability_name": capability_name,
                "error_code": "MCP_SERVER_QUARANTINED",
                "error_message": f"MCP server is quarantined: {server_id}",
            }
        if qualified_name in self.governance.banned_capabilities():
            return {
                "success": False,
                "server_id": server_id,
                "capability_name": capability_name,
                "error_code": "MCP_CAPABILITY_BANNED",
                "error_message": f"MCP capability is banned: {qualified_name}",
            }
        return None

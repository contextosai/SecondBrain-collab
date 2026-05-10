import { useEffect, useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { DeepLinkButton } from "../components/DeepLinkButton";
import { EntityInspector } from "../components/EntityInspector";
import { EntityList } from "../components/EntityList";
import { StatusBadge } from "../components/StatusBadge";
import { StatusFilterBar } from "../components/StatusFilterBar";
import { useToast } from "../components/Toast";
import { BackgroundAgentLauncher } from "../components/BackgroundAgentLauncher";
import type { AgentHealthSnapshot, BackgroundSessionRecord } from "../types";

const STATUS_OPTIONS = [
  { value: "all", label: "All" },
  { value: "running", label: "Running" },
  { value: "awaiting_approval", label: "Awaiting approval" },
  { value: "failed", label: "Failed" },
  { value: "completed", label: "Completed" },
];

export default function AgentsPage() {
  const [params, setParams] = useSearchParams();
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const status = params.get("status") || "all";
  const selectedId = params.get("session")?.trim() || null;
  const sessionsQ = useQuery({ queryKey: ["background-sessions"], queryFn: api.backgroundSessions, refetchInterval: 5000 });
  const qualityQ = useQuery({ queryKey: ["quality-runs", "agents"], queryFn: api.qualityRuns, refetchInterval: 15000 });
  const detailQ = useQuery({
    queryKey: ["background-session", selectedId],
    queryFn: () => api.backgroundSession(selectedId!),
    enabled: Boolean(selectedId),
    refetchInterval: query => {
      const data = query.state.data as Awaited<ReturnType<typeof api.backgroundSession>> | undefined;
      return data?.session && ["queued", "running", "recovering", "awaiting_approval"].includes(data.session.status) ? 3000 : false;
    },
  });

  const rows = useMemo(() => {
    const all = sessionsQ.data?.sessions ?? [];
    return status === "all" ? all : all.filter(row => row.status === status);
  }, [sessionsQ.data, status]);

  useEffect(() => {
    if (selectedId || !rows.length) return;
    const next = new URLSearchParams(params);
    next.set("session", rows[0].session_id);
    setParams(next, { replace: true });
  }, [params, rows, selectedId, setParams]);

  useEffect(() => {
    if (!selectedId) return;
    const controller = new AbortController();
    void api.streamBackgroundSessionHealth(
      selectedId,
      event => {
        if (event.type !== "health_snapshot") return;
        const { health, session } = event.payload;
        queryClient.setQueryData<Awaited<ReturnType<typeof api.backgroundSession>> | undefined>(
          ["background-session", selectedId],
          old => old ? {
            ...old,
            health,
            session: {
              ...old.session,
              ...(session ?? {}),
              health,
            },
          } : old,
        );
        queryClient.setQueryData<{ sessions: BackgroundSessionRecord[] } | undefined>(
          ["background-sessions"],
          old => old ? {
            sessions: old.sessions.map(row =>
              row.session_id === selectedId ? { ...row, ...(session ?? {}), health } : row,
            ),
          } : old,
        );
      },
      { signal: controller.signal },
    ).catch(error => {
      if (!controller.signal.aborted) {
        console.warn("Agent health stream failed", error);
      }
    });
    return () => controller.abort();
  }, [queryClient, selectedId]);

  const resumeMut = useMutation({
    mutationFn: (sessionId: string) => api.resumeBackgroundSession(sessionId, { detach: true }),
    onSuccess: () => {
      addToast("Agent session resumed", "success");
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
      queryClient.invalidateQueries({ queryKey: ["background-session", selectedId] });
    },
  });
  const pauseMut = useMutation({
    mutationFn: (sessionId: string) => api.pauseBackgroundSession(sessionId),
    onSuccess: () => {
      addToast("Agent session paused", "info");
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
      queryClient.invalidateQueries({ queryKey: ["background-session", selectedId] });
    },
  });
  const cancelMut = useMutation({
    mutationFn: (sessionId: string) => api.cancelBackgroundSession(sessionId),
    onSuccess: () => {
      addToast("Agent session cancelled", "info");
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
      queryClient.invalidateQueries({ queryKey: ["background-session", selectedId] });
    },
  });
  const branchMut = useMutation({
    mutationFn: ({ sessionId, eventId, resumeCursor }: { sessionId: string; eventId?: number; resumeCursor?: string }) =>
      api.resumeBackgroundSession(sessionId, {
        detach: true,
        from_event_id: eventId,
        resume_cursor: resumeCursor,
      }),
    onSuccess: (payload) => {
      const nextSessionId = String(payload.session.session_id ?? "");
      addToast(payload.branched ? "Agent branch launched" : "Agent session resumed", "success");
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
      if (nextSessionId) update({ session: nextSessionId });
    },
  });

  function update(next: { status?: string; session?: string | null }) {
    const nextParams = new URLSearchParams(params);
    if (next.status) nextParams.set("status", next.status);
    if ("session" in next) {
      const value = next.session?.trim();
      if (value) nextParams.set("session", value);
      else nextParams.delete("session");
    }
    setParams(nextParams, { replace: true });
  }

  const activeCount = (sessionsQ.data?.sessions ?? []).filter(row =>
    ["queued", "running", "recovering", "awaiting_approval", "paused"].includes(row.status),
  ).length;
  const failedCount = (sessionsQ.data?.sessions ?? []).filter(row => row.status === "failed").length;
  const atRiskCount = (sessionsQ.data?.sessions ?? []).filter(hasHealthRisk).length;

  return (
    <div className="page-grid">
      <div className="hero-card cockpit-hero" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Agent Run Observability
          </div>
          <h1>Durable agent sessions, checkpoints, delegated work, and quality receipts.</h1>
          <p>Use this surface to supervise active background work, recover failed sessions, and jump from an agent run into quality evidence.</p>
        </div>
        <div className="metrics-grid">
          {[
            { label: "Sessions", value: sessionsQ.data?.sessions.length ?? 0 },
            { label: "Active", value: activeCount },
            { label: "At risk", value: atRiskCount },
            { label: "Failed", value: failedCount },
            { label: "Quality runs", value: qualityQ.data?.runs.length ?? 0 },
          ].map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{metric.value}</div>
            </div>
          ))}
        </div>
      </div>

      <div style={{ gridColumn: "1 / -1" }}>
        <BackgroundAgentLauncher compact />
      </div>

      <div className="work-layout" style={{ gridColumn: "1 / -1" }}>
        <section className="card work-rail">
          <div className="card-header">
            <h2>Agent Runs</h2>
          </div>
          <div className="work-filters">
            <StatusFilterBar value={status} options={STATUS_OPTIONS} onChange={(value) => update({ status: value, session: null })} />
          </div>
          <div className="card-body work-list">
            <EntityList
              rows={rows.map(sessionRow)}
              selectedId={selectedId}
              empty="No agent sessions match this filter."
              onSelect={(id) => update({ session: id })}
            />
          </div>
        </section>

        <EntityInspector
          title="Run Detail"
          subtitle={selectedId ?? "Select a session to inspect runtime state."}
          actions={selectedId ? <DeepLinkButton href={`${window.location.origin}/agents?session=${encodeURIComponent(selectedId)}`} /> : null}
        >
          {detailQ.isLoading && selectedId ? (
            <div className="empty">Loading session...</div>
          ) : detailQ.data ? (
            <AgentSessionDetail
              detail={detailQ.data}
              resumePending={resumeMut.isPending}
              pausePending={pauseMut.isPending}
              cancelPending={cancelMut.isPending}
              branchPending={branchMut.isPending}
              onResume={() => resumeMut.mutate(detailQ.data.session.session_id)}
              onPause={() => pauseMut.mutate(detailQ.data.session.session_id)}
              onCancel={() => cancelMut.mutate(detailQ.data.session.session_id)}
              onBranch={(eventId, resumeCursor) => branchMut.mutate({
                sessionId: detailQ.data.session.session_id,
                eventId,
                resumeCursor,
              })}
            />
          ) : (
            <div className="empty">Select an agent session.</div>
          )}
        </EntityInspector>
      </div>
    </div>
  );
}

function sessionRow(row: BackgroundSessionRecord) {
  const health = row.health;
  return {
    id: row.session_id,
    title: row.title || row.goal || row.session_id,
    subtitle: `${row.engine} · ${row.runner_kind} · ${health?.label ?? (row.provider || "provider")}`,
    status: row.status,
    meta: health ? `${health.summary} · ${row.goal}` : row.goal,
  };
}

function AgentSessionDetail({
  detail,
  onResume,
  onPause,
  onCancel,
  resumePending,
  pausePending,
  cancelPending,
  branchPending,
  onBranch,
}: {
  detail: Awaited<ReturnType<typeof api.backgroundSession>>;
  onResume: () => void;
  onPause: () => void;
  onCancel: () => void;
  onBranch: (eventId?: number, resumeCursor?: string) => void;
  resumePending: boolean;
  pausePending: boolean;
  cancelPending: boolean;
  branchPending: boolean;
}) {
  const session = detail.session;
  const checkpoints = detail.checkpoints ?? [];
  const artifacts = detail.artifacts ?? detail.chat?.background_artifacts ?? [];
  const subagents = detail.chat?.subagents ?? [];
  const toolCalls = detail.chat?.tool_calls ?? [];
  const resumePoints = detail.chat?.resume_points ?? [];
  const health = detail.health ?? detail.chat?.health ?? session.health;
  const bridgeEngine = session.engine === "claude" || session.engine === "codex";
  return (
    <div className="detail-stack">
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{session.title || session.session_id}</div>
          <div className="list-item-sub">{session.goal || "No goal recorded."}</div>
        </div>
        <StatusBadge value={session.status} />
      </div>
      {bridgeEngine && (
        <div className="bridge-notice">
          Bridge session fidelity is limited for {session.engine}: state, checkpoints, policy, sandbox, approvals, completion, and errors are reliable; native per-tool callbacks and step progress may be unavailable.
        </div>
      )}
      <HealthSnapshotPanel
        health={health}
        branchPending={branchPending}
        onBranch={onBranch}
      />
      <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
        {["queued", "paused", "recovering", "failed", "awaiting_approval"].includes(session.status) && (
          <button className="btn btn-primary btn-sm" disabled={resumePending} onClick={onResume}>Resume</button>
        )}
        {["queued", "running", "recovering", "awaiting_approval"].includes(session.status) && (
          <button className="btn btn-ghost btn-sm" disabled={pausePending} onClick={onPause}>Pause</button>
        )}
        {["queued", "running", "recovering", "awaiting_approval"].includes(session.status) && (
          <button className="btn btn-danger btn-sm" disabled={cancelPending} onClick={onCancel}>Cancel</button>
        )}
        <Link className="btn btn-ghost btn-sm" to={`/conversations/${session.session_id}`}>Open chat trace</Link>
      </div>
      <div className="metrics-grid compact">
        <div className="metric"><div className="metric-label">Engine</div><div className="metric-value">{session.engine}</div></div>
        <div className="metric"><div className="metric-label">Runner</div><div className="metric-value">{session.runner_kind}</div></div>
        <div className="metric"><div className="metric-label">Attempts</div><div className="metric-value">{session.attempt_count ?? 0}/{session.max_retries ?? 0}</div></div>
        <div className="metric"><div className="metric-label">Checkpoints</div><div className="metric-value">{checkpoints.length}</div></div>
        <div className="metric"><div className="metric-label">Artifacts</div><div className="metric-value">{artifacts.length}</div></div>
        <div className="metric"><div className="metric-label">Tool calls</div><div className="metric-value">{toolCalls.length}</div></div>
      </div>
      <section className="detail-section">
        <h3>Contract</h3>
        <div className="kv-grid">
          <KV label="goal">{session.goal || "—"}</KV>
          <KV label="cwd">{session.cwd || "—"}</KV>
          <KV label="provider">{session.provider || "—"}{session.model ? ` · ${session.model}` : ""}</KV>
          <KV label="profile">{session.agent_profile || "—"}</KV>
          <KV label="permission">{session.permission_mode || "—"}</KV>
          <KV label="approval">{session.approval_mode || "—"}</KV>
        </div>
      </section>
      <section className="detail-section">
        <h3>State</h3>
        <div className="kv-grid">
          <KV label="heartbeat">{session.last_heartbeat_at || "—"}</KV>
          <KV label="workspace">{session.workspace_id || "—"}</KV>
          <KV label="task graph">{session.task_graph_id || "—"}</KV>
          <KV label="approval request">{session.approval_request_id || "—"}</KV>
          <KV label="process">{session.process_id != null ? String(session.process_id) : "—"}</KV>
          <KV label="expires">{session.expires_at || "—"}</KV>
          <KV label="parent">{session.parent_session_id || "—"}</KV>
          <KV label="branch cursor">{session.branch_resume_cursor || "—"}</KV>
          <KV label="updated">{session.updated_at || "—"}</KV>
        </div>
        {session.last_output && <pre className="console-out compact">{session.last_output}</pre>}
        {session.last_error && <div className="agent-inline-error">{session.last_error}</div>}
      </section>
      <section className="detail-section">
        <h3>Artifacts</h3>
        <div className="list-stack">
          {artifacts.length ? artifacts.map(artifact => (
            <div key={artifact.artifact_id} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{artifact.title || artifact.artifact_type}</div>
                <div className="list-item-sub">{artifact.artifact_type} · {artifact.role || "artifact"} · {artifact.uri}</div>
              </div>
            </div>
          )) : <div className="empty small">No artifacts yet.</div>}
        </div>
      </section>
      <section className="detail-section">
        <h3>Checkpoints</h3>
        <div className="list-stack">
          {checkpoints.length ? checkpoints.map(checkpoint => (
            <div key={String(checkpoint.checkpoint_id ?? `${checkpoint.session_id}:${checkpoint.sequence}`)} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{checkpoint.summary_text || checkpoint.checkpoint_type}</div>
                <div className="list-item-sub">{checkpoint.checkpoint_type} · {checkpoint.created_at}</div>
              </div>
              <StatusBadge value={checkpoint.status} />
            </div>
          )) : <div className="empty small">No checkpoints yet.</div>}
        </div>
      </section>
      <section className="detail-section">
        <h3>Resume Points</h3>
        <div className="list-stack">
          {resumePoints.length ? resumePoints.map((point, index) => {
            const eventId = Number(point.event_id);
            const normalizedEventId = Number.isFinite(eventId) ? eventId : undefined;
            const resumeCursor = typeof point.resume_cursor === "string" ? point.resume_cursor : undefined;
            return (
              <div key={`${String(point.event_id ?? index)}:${String(point.resume_cursor ?? "")}`} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{String(point.summary_text ?? point.checkpoint_type ?? "Resume point")}</div>
                  <div className="list-item-sub">
                    event {String(point.event_id ?? "—")} · {String(point.status ?? "ready")}
                  </div>
                </div>
                <button
                  className="btn btn-ghost btn-sm"
                  disabled={branchPending}
                  onClick={() => onBranch(normalizedEventId, resumeCursor)}
                >
                  Branch from this point
                </button>
              </div>
            );
          }) : <div className="empty small">No resume points recorded.</div>}
        </div>
      </section>
      <section className="detail-section">
        <h3>Delegated Work</h3>
        <div className="list-stack">
          {subagents.length ? subagents.map((row, index) => (
            <div key={String(row.agent_id ?? index)} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{String(row.agent_id ?? "subagent")}</div>
                <div className="list-item-sub">{String(row.status ?? row.event_type ?? "updated")}</div>
              </div>
            </div>
          )) : <div className="empty small">No delegated work recorded.</div>}
        </div>
      </section>
      <section className="detail-section">
        <h3>Tool Calls</h3>
        <div className="list-stack">
          {toolCalls.length ? toolCalls.slice(0, 12).map((tool, index) => (
            <div key={String(tool.id ?? index)} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{tool.tool_name}</div>
                <div className="list-item-sub">{tool.status} · {tool.latency_ms ?? "—"}ms</div>
              </div>
              <StatusBadge value={tool.status} />
            </div>
          )) : <div className="empty small">No tool calls recorded.</div>}
        </div>
      </section>
      <details className="diagnostic-details">
        <summary>Raw session diagnostics</summary>
        <pre className="json-block">{JSON.stringify(detail, null, 2)}</pre>
      </details>
    </div>
  );
}

function hasHealthRisk(row: BackgroundSessionRecord) {
  return (row.health?.risk_flags ?? []).some(flag => flag.severity === "critical" || flag.severity === "warning");
}

function HealthSnapshotPanel({
  health,
  branchPending,
  onBranch,
}: {
  health?: AgentHealthSnapshot | null;
  branchPending: boolean;
  onBranch: (eventId?: number, resumeCursor?: string) => void;
}) {
  if (!health) {
    return (
      <section className="agent-health-card tone-neutral">
        <div className="agent-health-head">
          <div>
            <span>Agent Health</span>
            <strong>Unknown</strong>
            <p>No health snapshot has been computed for this session yet.</p>
          </div>
          <div className="agent-health-score">—</div>
        </div>
      </section>
    );
  }
  const flags = health.risk_flags ?? [];
  const warnings = health.warnings ?? [];
  const approvals = health.approvals ?? { waiting: false, policy_decision_count: 0 };
  const evidencePayload: Partial<AgentHealthSnapshot["evidence"]> = health.evidence ?? {};
  const memoryPayload: Partial<AgentHealthSnapshot["memory"]> = health.memory ?? {};
  const lastTool = health.last_tool
    ? `${health.last_tool.name || "tool"} · ${health.last_tool.status || "unknown"}`
    : "—";
  const lastEvent = health.last_event
    ? `${health.last_event.type || "event"} · ${health.last_event.summary || ""}`.trim()
    : "—";
  const safePoint = health.recovery.safe_point?.summary || "—";
  const safePointEventId = Number(health.recovery.safe_point?.source_event_id);
  const branchEventId = Number.isFinite(safePointEventId) ? safePointEventId : undefined;
  const branchCursor = typeof health.recovery.safe_point?.resume_cursor === "string"
    ? health.recovery.safe_point.resume_cursor
    : undefined;
  const approvalState = approvals.waiting
    ? `waiting${approvals.pending_request_id ? ` · ${approvals.pending_request_id}` : ""}`
    : `${approvals.policy_decision_count} policy decisions`;
  const policyState = health.policy?.health?.enabled === false
    ? "observe only"
    : `${health.policy?.health?.action ?? "approval"} · ${health.policy?.enforcement?.status ?? "ready"}`;
  const evidence = evidencePayload.latest_artifact?.title
    || evidencePayload.latest_checkpoint?.summary
    || evidencePayload.recent_tool_outcome?.summary
    || evidencePayload.last_output
    || "—";
  const memory = [
    `${memoryPayload.proposals ?? 0} proposals`,
    memoryPayload.scope ?? "session",
    memoryPayload.provenance?.store,
    memoryPayload.provenance?.timestamp,
  ].filter(Boolean).join(" · ");

  return (
    <section className={`agent-health-card tone-${health.tone}`}>
      <div className="agent-health-head">
        <div>
          <span>Agent Health</span>
          <strong>{health.label}</strong>
          <p>{health.summary}</p>
        </div>
        <div className="agent-health-score">
          {health.score}
          <span>/100</span>
        </div>
      </div>
      <div className="agent-health-flags">
        {flags.length ? flags.map(flag => (
          <span key={flag.code} className={`agent-health-flag flag-${flag.severity}`} title={flag.detail || flag.label}>
            {flag.label}
          </span>
        )) : (
          <span className="agent-health-flag flag-info">No active risk flags</span>
        )}
      </div>
      <div className="kv-grid">
        <KV label="last tool">{lastTool}</KV>
        <KV label="last event">{lastEvent}</KV>
        <KV label="budget">{`${health.budget.tool_calls} tools · ${health.budget.loop_warnings} loops`}</KV>
        <KV label="warnings">{`${warnings.length} active · ${health.audit.warning_events ?? 0} events`}</KV>
        <KV label="approval">{approvalState}</KV>
        <KV label="policy">{policyState}</KV>
        <KV label="evidence">{evidence}</KV>
        <KV label="memory">{memory}</KV>
        <KV label="audit">{`${health.audit.policy_decisions} policy · ${health.audit.checkpoints} checkpoints`}</KV>
        <KV label="safe point">{safePoint}</KV>
        <KV label="recovery">{health.recovery.hint || "—"}</KV>
      </div>
      {health.recovery.can_branch && (branchEventId != null || branchCursor) && (
        <div className="agent-session-actions">
          <button
            className="btn btn-primary btn-sm"
            disabled={branchPending}
            onClick={() => onBranch(branchEventId, branchCursor)}
          >
            Branch latest safe point
          </button>
        </div>
      )}
    </section>
  );
}

function KV({ label, children }: { label: string; children: string }) {
  return (
    <div className="kv-item">
      <span>{label}</span>
      <strong>{children}</strong>
    </div>
  );
}

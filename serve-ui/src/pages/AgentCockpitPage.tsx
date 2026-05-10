import { useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, isAuthError } from "../lib/api";
import { useWsEvents } from "../lib/ws-provider";
import { BackgroundAgentLauncher } from "../components/BackgroundAgentLauncher";
import { StatusBadge } from "../components/StatusBadge";
import { WorkspaceNotice } from "../components/WorkspaceNotice";
import { useToast } from "../components/Toast";
import type { AgentHealthSnapshot, BackgroundSessionRecord, PermissionExplanation, PrivacyAudit } from "../types";

type Row = Record<string, unknown>;

const ACTIVE_SESSION_STATES = new Set(["queued", "running", "recovering", "awaiting_approval", "paused"]);

function text(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === "string" && value.trim()) return value.trim();
    if (typeof value === "number" && Number.isFinite(value)) return String(value);
  }
  return "";
}

function shortTime(value?: string | null) {
  if (!value) return "";
  try {
    return new Date(value).toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return value;
  }
}

function commandHref(command: string) {
  return command ? `/runner?command=${encodeURIComponent(command)}` : "/runner";
}

function workHref(row: Row) {
  const type = text(row.entity_type, row.type).toLowerCase();
  const id = text(row.entity_id, row.id, row.task_ref, row.project_id, row.decision_ref);
  if (type.includes("task")) return `/work?tab=tasks&id=${encodeURIComponent(id)}`;
  if (type.includes("decision")) return `/work?tab=decisions&id=${encodeURIComponent(id)}`;
  if (type.includes("project")) return `/work?tab=projects&id=${encodeURIComponent(id)}`;
  if (type.includes("approval")) return `/approvals?id=${encodeURIComponent(id)}`;
  return "/work?tab=graph";
}

function sessionTone(status: string) {
  if (status === "failed" || status === "cancelled") return "bad";
  if (status === "awaiting_approval" || status === "recovering" || status === "paused") return "warn";
  if (status === "running" || status === "queued") return "live";
  return "good";
}

function sessionHealthTone(session: BackgroundSessionRecord) {
  return session.health?.tone ?? sessionTone(session.status);
}

function trustTone(posture?: string) {
  if (posture === "attention_required") return "bad";
  if (posture === "guarded_with_warnings") return "warn";
  if (posture === "guarded") return "good";
  return "neutral";
}

function findingTone(severity?: string) {
  if (severity === "risk") return "bad";
  if (severity === "warn") return "warn";
  return "neutral";
}

function humanize(value?: string | number | null) {
  const raw = text(value);
  return raw ? raw.replaceAll("_", " ") : "unknown";
}

function healthNeedsAttention(session: BackgroundSessionRecord) {
  return (session.health?.risk_flags ?? []).some(flag => flag.severity === "critical" || flag.severity === "warning");
}

function healthSummary(health?: AgentHealthSnapshot) {
  if (!health) return "";
  const warning = (health.warnings ?? []).find(item => item.severity === "critical" || item.severity === "warning");
  const flag = health.risk_flags.find(item => item.severity === "critical" || item.severity === "warning");
  return warning?.summary || flag?.detail || health.summary || health.label;
}

export default function AgentCockpitPage() {
  const queryClient = useQueryClient();
  const { addToast } = useToast();

  const bootstrapQ = useQuery({ queryKey: ["bootstrap"], queryFn: api.bootstrap, refetchInterval: 15000 });
  const homeQ = useQuery({ queryKey: ["home-summary", "agent"], queryFn: api.homeSummary, refetchInterval: 15000 });
  const workQ = useQuery({ queryKey: ["work-summary", "agent"], queryFn: api.workSummary, refetchInterval: 15000 });
  const sessionsQ = useQuery({
    queryKey: ["background-sessions", "agent"],
    queryFn: api.backgroundSessions,
    refetchInterval: 5000,
  });
  const approvalsQ = useQuery({
    queryKey: ["approvals", "agent"],
    queryFn: () => api.approvals("pending"),
    refetchInterval: 10000,
  });
  const trustQ = useQuery({ queryKey: ["trust-audit", "agent"], queryFn: api.trustAudit, refetchInterval: 30000 });
  const permissionsQ = useQuery({
    queryKey: ["trust-permissions", "agent"],
    queryFn: api.trustPermissions,
    refetchInterval: 60000,
  });
  const gateQ = useQuery({ queryKey: ["quality-gate", "agent"], queryFn: () => api.qualityGate("all"), refetchInterval: 30000 });
  const qualityRunsQ = useQuery({ queryKey: ["quality-runs", "agent"], queryFn: api.qualityRuns, refetchInterval: 30000 });

  useWsEvents({
    types: [
      "approval.created",
      "approval.resolved",
      "session.created",
      "session.status",
      "session.completed",
      "session.failed",
      "notification.new",
      "decision.emitted",
    ],
    onEvent: () => {
      queryClient.invalidateQueries({ queryKey: ["bootstrap"] });
      queryClient.invalidateQueries({ queryKey: ["home-summary", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["work-summary", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["background-sessions", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["approvals", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["trust-audit", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["quality-gate", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["quality-runs", "agent"] });
    },
  });

  const sessions = sessionsQ.data?.sessions ?? [];
  const approvals = approvalsQ.data?.approvals ?? homeQ.data?.recent.approvals ?? [];
  const activeSessions = sessions.filter(session => ACTIVE_SESSION_STATES.has(session.status));
  const failedSessions = sessions.filter(session => session.status === "failed");
  const atRiskSessions = useMemo(() => sessions.filter(healthNeedsAttention), [sessions]);
  const recentSessions = homeQ.data?.recent.sessions ?? [];
  const recentRuns = qualityRunsQ.data?.runs ?? [];
  const recommended = workQ.data?.recommended_actions ?? [];
  const topWork = workQ.data?.top_items ?? [];
  const staleCommitments = workQ.data?.stale_commitments ?? [];
  const dormantProjects = workQ.data?.dormant_projects ?? [];
  const defaultProfile = bootstrapQ.data?.runtime.default_profile ?? "default";
  const defaultProvider = bootstrapQ.data?.runtime.default_provider ?? "provider";
  const authUnavailable = [bootstrapQ.error, homeQ.error, workQ.error].some(isAuthError);
  const daemonStatus = bootstrapQ.isError ? (authUnavailable ? "auth" : "offline") : "ready";
  const trustPosture = trustQ.data?.posture ?? (trustQ.isError ? "unavailable" : "loading");

  const posture = [
    { label: "Daemon", value: daemonStatus, tone: daemonStatus === "ready" ? "good" : "warn" },
    { label: "Trust", value: humanize(trustPosture), tone: trustTone(trustQ.data?.posture) },
    { label: "Provider", value: defaultProvider, tone: "neutral" },
    { label: "Profile", value: defaultProfile, tone: "neutral" },
    { label: "Approvals", value: approvals.length, tone: approvals.length ? "warn" : "good" },
    { label: "Active agents", value: activeSessions.length, tone: activeSessions.length ? "live" : "neutral" },
    { label: "At risk", value: atRiskSessions.length, tone: atRiskSessions.length ? "warn" : "good" },
    { label: "Failed", value: failedSessions.length, tone: failedSessions.length ? "bad" : "good" },
    { label: "Gate", value: gateQ.data?.gate ?? "unknown", tone: gateQ.data?.gate === "PASS" ? "good" : "warn" },
  ];

  const needsMe = useMemo(() => {
    const items: Array<{ id: string; title: string; subtitle: string; href: string; status: string }> = [];
    for (const approval of approvals.slice(0, 5)) {
      items.push({
        id: `approval:${approval.request_id}`,
        title: approval.display || approval.tool_name || "Approval required",
        subtitle: approval.reason || approval.subject || approval.command_display || "Waiting for operator decision.",
        href: `/approvals?id=${encodeURIComponent(approval.request_id)}`,
        status: approval.status || "pending",
      });
    }
    for (const finding of (trustQ.data?.findings ?? []).filter(item => item.severity === "risk" || item.severity === "warn").slice(0, 3)) {
      items.push({
        id: `trust:${finding.code}`,
        title: `Trust: ${humanize(finding.code)}`,
        subtitle: finding.message,
        href: "/agent#trust-privacy",
        status: finding.severity,
      });
    }
    for (const session of failedSessions.slice(0, 4)) {
      items.push({
        id: `failed:${session.session_id}`,
        title: session.title || session.goal || session.session_id,
        subtitle: session.last_error || "Background session failed.",
        href: `/agents?session=${encodeURIComponent(session.session_id)}`,
        status: session.status,
      });
    }
    for (const session of atRiskSessions.filter(session => session.status !== "failed").slice(0, 4)) {
      items.push({
        id: `risk:${session.session_id}`,
        title: session.title || session.goal || session.session_id,
        subtitle: healthSummary(session.health) || "Health snapshot needs operator review.",
        href: `/agents?session=${encodeURIComponent(session.session_id)}`,
        status: session.health?.label || session.status,
      });
    }
    for (const action of recommended.slice(0, 4)) {
      items.push({
        id: `rec:${action.command}`,
        title: action.why || "Recommended command",
        subtitle: action.command || "Open Command Runner.",
        href: commandHref(action.command),
        status: "recommended",
      });
    }
    for (const row of staleCommitments.slice(0, 3) as Row[]) {
      items.push({
        id: `stale:${text(row.entity_id, row.id, row.title)}`,
        title: text(row.title, row.summary, row.entity_id) || "Stale commitment",
        subtitle: text(row.why, row.description, row.status) || "Needs follow-through.",
        href: workHref(row),
        status: text(row.status) || "stale",
      });
    }
    return items.slice(0, 10);
  }, [approvals, atRiskSessions, failedSessions, recommended, staleCommitments, trustQ.data?.findings]);

  const resumeMut = useMutation({
    mutationFn: (sessionId: string) => api.resumeBackgroundSession(sessionId, { detach: true }),
    onSuccess: () => {
      addToast("Agent session resumed", "success");
      queryClient.invalidateQueries({ queryKey: ["background-sessions", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
    },
    onError: () => addToast("Resume failed", "error"),
  });

  const pauseMut = useMutation({
    mutationFn: (sessionId: string) => api.pauseBackgroundSession(sessionId),
    onSuccess: () => {
      addToast("Agent session paused", "info");
      queryClient.invalidateQueries({ queryKey: ["background-sessions", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
    },
    onError: () => addToast("Pause failed", "error"),
  });

  const cancelMut = useMutation({
    mutationFn: (sessionId: string) => api.cancelBackgroundSession(sessionId),
    onSuccess: () => {
      addToast("Agent session cancelled", "info");
      queryClient.invalidateQueries({ queryKey: ["background-sessions", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
    },
    onError: () => addToast("Cancel failed", "error"),
  });

  return (
    <div className="agent-cockpit">
      <section className="agent-strip" aria-label="Operator posture">
        <div>
          <div className="section-eyebrow">Agent Cockpit</div>
          <h1>Supervise active work, approvals, recovery, and launch paths.</h1>
        </div>
        <div className="agent-posture-grid">
          {posture.map(item => (
            <div key={item.label} className={`agent-posture-card tone-${item.tone}`}>
              <span>{item.label}</span>
              <strong>{String(item.value)}</strong>
            </div>
          ))}
        </div>
      </section>

      {(bootstrapQ.isError || homeQ.isError || workQ.isError) && (
        <WorkspaceNotice
          title={authUnavailable ? "Serve token needs sign-in" : "Some cockpit data is unavailable"}
          tone="warning"
        >
          {authUnavailable
            ? "Sign in with the local serve token to unlock daemon-backed cockpit data."
            : "The launcher and direct surfaces remain usable while the daemon settles."}
        </WorkspaceNotice>
      )}

      <div className="agent-cockpit-grid">
        <div className="agent-column wide">
          <section className="agent-panel">
            <div className="agent-panel-head">
              <div>
                <h2>Needs Me</h2>
                <p>Approvals, failed sessions, and work that needs operator action.</p>
              </div>
              <Link className="btn btn-ghost btn-sm" to="/approvals">Open approvals</Link>
            </div>
            <div className="agent-list">
              {needsMe.length ? needsMe.map(item => (
                <Link key={item.id} className="agent-row interactive" to={item.href}>
                  <div>
                    <strong>{item.title}</strong>
                    <span>{item.subtitle}</span>
                  </div>
                  <StatusBadge value={item.status} />
                </Link>
              )) : (
                <div className="empty small">No blocked agent work right now.</div>
              )}
            </div>
          </section>

          <section className="agent-panel">
            <div className="agent-panel-head">
              <div>
                <h2>Active Sessions</h2>
                <p>Durable agent work that is queued, running, paused, or awaiting approval.</p>
              </div>
              <Link className="btn btn-ghost btn-sm" to="/agents">Open agent runs</Link>
            </div>
            <div className="agent-session-grid">
              {activeSessions.length ? activeSessions.slice(0, 8).map(session => (
                <SessionCard
                  key={session.session_id}
                  session={session}
                  onResume={() => resumeMut.mutate(session.session_id)}
                  onPause={() => pauseMut.mutate(session.session_id)}
                  onCancel={() => cancelMut.mutate(session.session_id)}
                  busy={resumeMut.isPending || pauseMut.isPending || cancelMut.isPending}
                />
              )) : (
                <div className="empty small">No active background agents.</div>
              )}
            </div>
          </section>

          <section className="agent-panel">
            <div className="agent-panel-head">
              <div>
                <h2>Recent Useful Outputs</h2>
                <p>Recent sessions, quality runs, and high-rank work objects worth reopening.</p>
              </div>
            </div>
            <div className="agent-output-grid">
              <OutputList
                title="Chats"
                empty="No recent chats."
                items={recentSessions.slice(0, 5).map(session => ({
                  id: session.session_id,
                  title: session.title || session.session_id,
                  subtitle: session.last_message_preview || `${session.provider} · ${session.model}`,
                  href: `/conversations/${encodeURIComponent(session.session_id)}`,
                }))}
              />
              <OutputList
                title="Quality"
                empty="No quality runs."
                items={recentRuns.slice(0, 5).map(run => ({
                  id: run.quality_run_id,
                  title: run.title,
                  subtitle: `${run.status} · score ${run.overall_score?.toFixed?.(2) ?? "—"}`,
                  href: `/quality?run=${encodeURIComponent(run.quality_run_id)}`,
                }))}
              />
              <OutputList
                title="Work"
                empty="No ranked work items."
                items={[...topWork.slice(0, 3), ...dormantProjects.slice(0, 2)].map((row: Row, index) => ({
                  id: text(row.entity_id, row.id, row.project_id, index),
                  title: text(row.title, row.name, row.entity_id, row.project_id) || "Work item",
                  subtitle: text(row.why, row.status, row.description) || "Tracked in work graph.",
                  href: workHref(row),
                }))}
              />
            </div>
          </section>
        </div>

        <aside className="agent-column">
          <TrustPrivacyPanel
            audit={trustQ.data}
            explanation={permissionsQ.data}
            loading={trustQ.isLoading}
            errored={trustQ.isError || permissionsQ.isError}
          />

          <section className="agent-panel">
            <div className="agent-panel-head">
              <div>
                <h2>Start Work</h2>
                <p>Capture intent, launch an agent, or drop to the command runner.</p>
              </div>
            </div>
            <div className="agent-action-grid">
              <Link className="agent-action" to="/conversations">
                <strong>New chat</strong>
                <span>Ask, plan, decide, or execute in a supervised thread.</span>
              </Link>
              <Link className="agent-action" to="/runner">
                <strong>Command runner</strong>
                <span>Run any schema-backed or raw `sb` command.</span>
              </Link>
              <Link className="agent-action" to="/superpowers">
                <strong>Bridge superpowers</strong>
                <span>Launch Claude Code or Codex with vault context and bridge sessions.</span>
              </Link>
            </div>
          </section>
          <BackgroundAgentLauncher compact />
        </aside>
      </div>
    </div>
  );
}

function TrustPrivacyPanel({
  audit,
  explanation,
  loading,
  errored,
}: {
  audit?: PrivacyAudit;
  explanation?: PermissionExplanation;
  loading: boolean;
  errored: boolean;
}) {
  const findings = audit?.findings ?? [];
  const enabledConnectors = (audit?.network.connectors ?? [])
    .filter(row => Boolean(row.enabled))
    .map(row => text(row.name))
    .filter(Boolean);
  const enabledMcp = (audit?.network.mcp_servers ?? [])
    .filter(row => Boolean(row.enabled))
    .map(row => text(row.name))
    .filter(Boolean);
  const findingCounts = audit?.summary.finding_counts ?? {};
  const actionClasses = explanation?.action_classes ?? [];
  const topRecommendations = audit?.recommendations.slice(0, 3) ?? [];

  return (
    <section className="agent-panel trust-panel" id="trust-privacy">
      <div className="agent-panel-head">
        <div>
          <h2>Trust & Privacy</h2>
          <p>Effective permissions, local data roots, network surface, and audit findings.</p>
        </div>
        <div className="trust-command-actions">
          <Link className="btn btn-ghost btn-sm" to={commandHref("sb privacy audit --json")}>Audit</Link>
          <Link className="btn btn-ghost btn-sm" to={commandHref("sb explain-permissions")}>Explain</Link>
        </div>
      </div>
      <div className="trust-panel-body">
        {loading && !audit ? (
          <div className="empty small">Loading trust posture.</div>
        ) : errored && !audit ? (
          <div className="agent-inline-error">Trust audit is unavailable from the daemon.</div>
        ) : audit ? (
          <>
            <div className="trust-summary-grid" aria-label="Trust audit summary">
              <TrustMetric label="Posture" value={humanize(audit.posture)} tone={trustTone(audit.posture)} />
              <TrustMetric
                label="Mode"
                value={`${audit.summary.permission_mode} / ${audit.summary.approval_mode}`}
                tone={audit.permissions.bypass_enabled ? "bad" : audit.summary.approval_mode === "full" ? "warn" : "good"}
              />
              <TrustMetric label="Findings" value={`risk ${findingCounts.risk ?? 0} · warn ${findingCounts.warn ?? 0}`} tone={findings.some(item => item.severity === "risk") ? "bad" : findings.some(item => item.severity === "warn") ? "warn" : "good"} />
              <TrustMetric label="Approvals" value={`${audit.summary.pending_approval_requests} requests · ${audit.summary.pending_governed_actions} actions`} tone={audit.summary.pending_approval_requests || audit.summary.pending_governed_actions ? "warn" : "good"} />
              <TrustMetric label="Provider Keys" value={`${audit.summary.provider_keys_in_keychain} keychain · ${audit.summary.provider_keys_from_env} env`} tone={audit.summary.provider_keys_from_env ? "warn" : "neutral"} />
              <TrustMetric label="Network" value={`${audit.network.enabled_connector_count} connectors · ${audit.network.enabled_mcp_server_count} MCP`} tone={audit.network.network_enabled ? "warn" : "good"} />
            </div>

            <div className="trust-section">
              <h3>Findings</h3>
              {findings.length ? (
                <ul className="trust-finding-list">
                  {findings.slice(0, 5).map(finding => (
                    <li key={finding.code} className={`trust-finding tone-${findingTone(finding.severity)}`}>
                      <span className={`trust-severity severity-${finding.severity}`}>{finding.severity}</span>
                      <div>
                        <strong>{humanize(finding.code)}</strong>
                        <p>{finding.message}</p>
                      </div>
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="empty small">No trust findings.</div>
              )}
            </div>

            <div className="trust-section">
              <h3>Recommendations</h3>
              <ul className="trust-recommendations">
                {topRecommendations.map(item => <li key={item}>{item}</li>)}
              </ul>
            </div>

            <details className="trust-details">
              <summary>Data Roots & Tool Surface</summary>
              <div className="trust-detail-grid">
                <TrustDetail label="Vault" value={audit.paths.vault} />
                <TrustDetail label="State" value={audit.paths.state_dir} />
                <TrustDetail label="Allowed roots" value={audit.paths.allowed_file_roots.slice(0, 3).join(", ") || "none"} />
                <TrustDetail label="Plain env files" value={String(audit.paths.plaintext_env_files.filter(row => row.exists).length)} />
                <TrustDetail label="Tool sets" value={audit.tool_surface.configured_tool_sets.join(", ") || "none"} />
                <TrustDetail label="Web modes" value={Object.entries(audit.tool_surface.profile_web_modes).map(([mode, count]) => `${mode}:${count}`).join(", ") || "none"} />
                <TrustDetail label="Connectors" value={enabledConnectors.join(", ") || "none"} />
                <TrustDetail label="MCP servers" value={enabledMcp.join(", ") || "none"} />
              </div>
            </details>

            {explanation && (
              <details className="trust-details">
                <summary>Permission Explanation</summary>
                <div className="trust-action-classes">
                  {actionClasses.map(row => (
                    <div key={row.class} className="trust-action-class">
                      <strong>{humanize(row.class)}</strong>
                      <span>{row.effective_default}</span>
                      <p>{row.description}</p>
                    </div>
                  ))}
                </div>
                <div className="trust-mode-line">
                  Effective: {explanation.effective.permission_mode} / {explanation.effective.approval_mode}
                </div>
              </details>
            )}
          </>
        ) : null}
      </div>
    </section>
  );
}

function TrustMetric({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone: "good" | "warn" | "bad" | "live" | "neutral";
}) {
  return (
    <div className={`trust-metric tone-${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function TrustDetail({ label, value }: { label: string; value: string }) {
  return (
    <div className="trust-detail">
      <span>{label}</span>
      <strong>{value || "none"}</strong>
    </div>
  );
}

function SessionCard({
  session,
  onResume,
  onPause,
  onCancel,
  busy,
}: {
  session: BackgroundSessionRecord;
  onResume: () => void;
  onPause: () => void;
  onCancel: () => void;
  busy: boolean;
}) {
  const canResume = ["queued", "paused", "recovering", "failed", "awaiting_approval"].includes(session.status);
  const canPause = ["queued", "running", "recovering", "awaiting_approval"].includes(session.status);
  const canCancel = ["queued", "running", "recovering", "awaiting_approval"].includes(session.status);
  return (
    <article className={`agent-session-card tone-${sessionHealthTone(session)}`}>
      <div className="agent-session-top">
        <div>
          <h3>{session.title || session.goal || session.session_id}</h3>
          <p>{session.goal || "No goal recorded."}</p>
        </div>
        <StatusBadge value={session.status} />
      </div>
      <div className="agent-session-meta">
        <span>{session.engine}/{session.runner_kind}</span>
        <span>{session.provider}{session.model ? ` · ${session.model}` : ""}</span>
        <span>{shortTime(session.updated_at)}</span>
      </div>
      {session.last_error && <div className="agent-inline-error">{session.last_error}</div>}
      {session.health && (
        <div className="agent-health-mini">
          <strong>{session.health.label} · {session.health.score}/100</strong>
          <span>{healthSummary(session.health)}</span>
        </div>
      )}
      <div className="agent-session-actions">
        <Link className="btn btn-ghost btn-sm" to={`/agents?session=${encodeURIComponent(session.session_id)}`}>Inspect</Link>
        <Link className="btn btn-ghost btn-sm" to={`/conversations/${encodeURIComponent(session.session_id)}`}>Trace</Link>
        {canResume && <button className="btn btn-primary btn-sm" disabled={busy} onClick={onResume}>Resume</button>}
        {canPause && <button className="btn btn-ghost btn-sm" disabled={busy} onClick={onPause}>Pause</button>}
        {canCancel && <button className="btn btn-danger btn-sm" disabled={busy} onClick={onCancel}>Cancel</button>}
      </div>
    </article>
  );
}

function OutputList({
  title,
  empty,
  items,
}: {
  title: string;
  empty: string;
  items: Array<{ id: string | number; title: string; subtitle: string; href: string }>;
}) {
  return (
    <div className="agent-output-list">
      <h3>{title}</h3>
      <div className="agent-list compact">
        {items.length ? items.map(item => (
          <Link key={String(item.id)} className="agent-row interactive" to={item.href}>
            <div>
              <strong>{item.title}</strong>
              <span>{item.subtitle}</span>
            </div>
          </Link>
        )) : <div className="empty small">{empty}</div>}
      </div>
    </div>
  );
}

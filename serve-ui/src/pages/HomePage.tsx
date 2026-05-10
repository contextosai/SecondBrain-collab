import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { StatusBadge } from "../components/StatusBadge";
import { useWsEvents } from "../lib/ws-provider";

type Row = Record<string, unknown>;

interface MissionItem {
  id: string;
  title: string;
  subtitle: string;
  status: string;
  href: string;
  tone: "alert" | "active" | "steady";
}

function readText(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === "string" && value.trim()) return value.trim();
    if (typeof value === "number" && Number.isFinite(value)) return String(value);
  }
  return "";
}

function readMetaLine(parts: Array<string | null | undefined>): string {
  return parts.map(part => part?.trim()).filter(Boolean).join(" · ");
}

function formatDateLabel(): string {
  return new Intl.DateTimeFormat(undefined, {
    weekday: "long",
    month: "long",
    day: "numeric",
  }).format(new Date());
}

function formatGoalMeta(row: Row): string {
  return readMetaLine([
    readText(row.priority) ? `priority ${readText(row.priority)}` : "",
    readText(row.progress) ? `progress ${readText(row.progress)}` : "",
    readText(row.owner) ? `owner ${readText(row.owner)}` : "",
  ]) || "Tracked in active working memory.";
}

function formatTensionText(row: Row): string {
  return (
    readText(row.description, row.summary, row.input_summary, row.lesson) ||
    "Recent contradiction or unresolved regret."
  );
}

function formatLoopLocation(row: Row): string {
  const path = readText(row.path);
  const line = readText(row.line);
  if (path && line) return `${path}:${line}`;
  return path || line || "Vault marker";
}

function formatReviewDetail(row: Row): string {
  return readText(row.summary, row.path, row.request_id) || "Needs operator review.";
}

function formatMemorySummary(row: Row): string {
  return readText(row.summary, row.snippet, row.excerpt) || "Recent durable memory update.";
}

function formatInterventionSummary(row: Row): string {
  return readText(row.summary, row.reason, row.status) || "Automation surfaced for attention.";
}

function commandHref(command: string): string {
  return command ? `/runner?command=${encodeURIComponent(command)}` : "/runner";
}

function workEntityHref(row: Row): string {
  const entityType = readText(row.entity_type, row.type).toLowerCase();
  const entityId = readText(row.entity_id, row.id);
  if (entityType.includes("project")) return `/work?tab=projects&id=${encodeURIComponent(entityId)}`;
  if (entityType.includes("task")) return `/work?tab=tasks&id=${encodeURIComponent(entityId)}`;
  if (entityType.includes("decision")) return `/work?tab=decisions&id=${encodeURIComponent(entityId)}`;
  if (entityType.includes("approval")) return `/work?tab=approvals&id=${encodeURIComponent(entityId)}`;
  return "/work?tab=graph";
}

function buildMissionItems({
  workSummary,
  approvals,
  openLoops,
  interventions,
}: {
  workSummary?: Awaited<ReturnType<typeof api.workSummary>>;
  approvals: Row[];
  openLoops: Row[];
  interventions: Row[];
}): MissionItem[] {
  const items: MissionItem[] = [];

  for (const row of approvals.slice(0, 3)) {
    const requestId = readText(row.request_id);
    items.push({
      id: `approval:${requestId}`,
      title: readText(row.tool_name, row.display) || "Approval required",
      subtitle: readText(row.reason, row.subject, row.request_id) || "Waiting for operator decision.",
      status: readText(row.status) || "pending",
      href: requestId ? `/work?tab=approvals&id=${encodeURIComponent(requestId)}` : "/work?tab=approvals",
      tone: "alert",
    });
  }

  for (const row of (workSummary?.pending_governed_actions ?? []).slice(0, 3) as Row[]) {
    const requestId = readText(row.request_id, row.id);
    items.push({
      id: `governed:${requestId || items.length}`,
      title: readText(row.display, row.tool_name, row.title) || "Governed action",
      subtitle: readText(row.reason, row.command_display, row.subject) || "Approval-backed action is pending.",
      status: readText(row.status) || "pending",
      href: requestId ? `/work?tab=approvals&id=${encodeURIComponent(requestId)}` : "/work?tab=approvals",
      tone: "alert",
    });
  }

  for (const row of (workSummary?.recommended_actions ?? []).slice(0, 4)) {
    items.push({
      id: `recommendation:${items.length}`,
      title: row.why || "Recommended action",
      subtitle: row.command || "Open command runner.",
      status: "recommended",
      href: commandHref(row.command),
      tone: "active",
    });
  }

  for (const row of openLoops.slice(0, 3)) {
    items.push({
      id: `loop:${readText(row.path, row.line) || items.length}`,
      title: readText(row.text, row.title) || "Open loop",
      subtitle: formatLoopLocation(row),
      status: readText(row.kind) || "todo",
      href: "/runner",
      tone: "steady",
    });
  }

  for (const row of (workSummary?.dormant_projects ?? []).slice(0, 3) as Row[]) {
    const projectId = readText(row.project_id, row.id);
    items.push({
      id: `dormant:${projectId || items.length}`,
      title: readText(row.name, row.title, row.project_id) || "Dormant project",
      subtitle: `${readText(row.open_commitment_count) || "0"} open commitments`,
      status: "dormant",
      href: projectId ? `/work?tab=projects&id=${encodeURIComponent(projectId)}` : "/work?tab=projects",
      tone: "steady",
    });
  }

  for (const row of (workSummary?.decision_watchlist ?? []).slice(0, 3) as Row[]) {
    const ref = readText(row.decision_ref, row.record_id, row.decision_id);
    items.push({
      id: `decision:${ref || items.length}`,
      title: readText(row.title, row.decision_key) || "Decision watch",
      subtitle: readText(row.rationale, row.status) || "Decision needs follow-up.",
      status: readText(row.status) || "watch",
      href: ref ? `/work?tab=decisions&id=${encodeURIComponent(ref.includes(":") ? ref : `runtime:${ref}`)}` : "/work?tab=decisions",
      tone: "steady",
    });
  }

  for (const row of interventions.slice(0, 2)) {
    const id = readText(row.automation_id, row.integration_id, row.id);
    items.push({
      id: `intervention:${id || items.length}`,
      title: readText(row.name, row.title) || "Autopilot intervention",
      subtitle: formatInterventionSummary(row),
      status: readText(row.status) || "attention",
      href: "/autopilot",
      tone: "active",
    });
  }

  return items;
}

export default function HomePage() {
  const queryClient = useQueryClient();
  const q = useQuery({ queryKey: ["home-summary"], queryFn: api.homeSummary });
  const workQ = useQuery({
    queryKey: ["work-summary", "today"],
    queryFn: api.workSummary,
    refetchInterval: 15000,
  });
  const agentsQ = useQuery({
    queryKey: ["background-sessions", "today"],
    queryFn: api.backgroundSessions,
    refetchInterval: 5000,
  });
  const gateQ = useQuery({
    queryKey: ["quality-gate", "today"],
    queryFn: () => api.qualityGate("all"),
    refetchInterval: 30000,
  });
  // Realtime: push-driven invalidation. Approvals, decisions, and
  // notifications all feed the Today view — invalidate on any of them.
  useWsEvents({
    types: [
      "approval.created",
      "approval.resolved",
      "decision.emitted",
      "notification.new",
      "session.completed",
      "session.failed",
    ],
    onEvent: () => {
      queryClient.invalidateQueries({ queryKey: ["home-summary"] });
      queryClient.invalidateQueries({ queryKey: ["work-summary", "today"] });
      queryClient.invalidateQueries({ queryKey: ["background-sessions", "today"] });
      queryClient.invalidateQueries({ queryKey: ["quality-gate", "today"] });
    },
  });
  const d = q.data;
  const today = d?.today;

  const recommendedActions = (today?.recommended_actions ?? []).slice(0, 4);
  const activeGoals = (today?.active_goals ?? []).slice(0, 4) as Row[];
  const tensions = (today?.tensions ?? []).slice(0, 3) as Row[];
  const openLoops = (today?.open_loops ?? []).slice(0, 5) as Row[];
  const approvals = (d?.recent.approvals ?? []).slice(0, 4);
  const captures = (today?.fresh_captures ?? []).slice(0, 3) as Row[];
  const memoryUpdates = (today?.memory_updates ?? []).slice(0, 4) as Row[];
  const interventions = (today?.interventions ?? []).slice(0, 4) as Row[];
  const workSummary = workQ.data;
  const agentSessions = agentsQ.data?.sessions ?? [];
  const activeAgentSessions = agentSessions.filter(session =>
    ["queued", "running", "recovering", "awaiting_approval"].includes(session.status),
  );
  const failedAgentSessions = agentSessions.filter(session => session.status === "failed");
  const missionItems = buildMissionItems({
    workSummary,
    approvals: approvals as unknown as Row[],
    openLoops,
    interventions,
  }).slice(0, 7);

  const metrics = [
    { label: "Active goals", value: activeGoals.length, tone: "steady" },
    { label: "Open loops", value: openLoops.length, tone: openLoops.length ? "alert" : "calm" },
    { label: "Review queue", value: approvals.length + captures.length, tone: approvals.length ? "alert" : "steady" },
    { label: "Interventions", value: interventions.length, tone: interventions.length ? "alert" : "calm" },
  ];

  const readinessSignals = [
    { label: "Vault docs", value: d?.readiness.vault_doc_count ?? 0 },
    { label: "Promoted", value: d?.readiness.promoted_knowledge_count ?? 0 },
    { label: "Context items", value: d?.readiness.context_item_count ?? 0 },
    { label: "Workflow autos", value: d?.counts.workflow_automations ?? 0 },
    { label: "Sessions", value: d?.counts.sessions ?? 0 },
  ];

  return (
    <div className="today-page">
      <section className="today-hero">
        <div className="today-hero-main">
          <div className="today-kicker-row">
            <span className="today-kicker">Daily cockpit</span>
            <span className="today-date">{formatDateLabel()}</span>
          </div>
          <h1>{today?.daily_brief.headline ?? "Your cognitive operating system for today."}</h1>
          <p className="today-summary">
            {today?.daily_brief.summary || "Capture what matters, decide with context, act safely, and improve over time."}
          </p>

          <div className="today-hero-actions">
            <Link className="btn btn-primary" to="/conversations">Open focus chat</Link>
            <Link className="btn btn-ghost" to="/work?tab=approvals">Review approvals</Link>
            <Link className="btn btn-ghost" to="/memory">Inspect memory</Link>
          </div>

          <div className="today-signal-strip">
            {readinessSignals.map(signal => (
              <div key={signal.label} className="today-signal">
                <span>{signal.label}</span>
                <strong>{signal.value}</strong>
              </div>
            ))}
          </div>
        </div>

        <div className="today-metrics-card">
          <div className="today-section-topline">
            <span>Operational pulse</span>
            <StatusBadge value={q.isError ? "error" : "ready"} />
          </div>
          <div className="today-metrics-grid">
            {metrics.map(metric => (
              <div key={metric.label} className={`today-metric today-metric-${metric.tone}`}>
                <div className="today-metric-label">{metric.label}</div>
                <div className="today-metric-value">{metric.value}</div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="card mission-control">
        <div className="mission-head">
          <div>
            <div className="today-card-kicker">Mission Control</div>
            <h2>Active Operator Board</h2>
          </div>
          <div className="mission-actions">
            <Link className="btn btn-primary btn-sm" to="/work?tab=graph">Work graph</Link>
            <Link className="btn btn-ghost btn-sm" to="/agents">Agents</Link>
            <Link className="btn btn-ghost btn-sm" to="/quality">Quality</Link>
          </div>
        </div>

        <div className="mission-lanes">
          <Link className="mission-lane" to="/work?tab=approvals">
            <span>Approvals</span>
            <strong>{d?.counts.pending_approvals ?? approvals.length}</strong>
            <small>{workSummary?.pending_governed_actions.length ?? 0} governed</small>
          </Link>
          <Link className="mission-lane" to="/agents">
            <span>Agents</span>
            <strong>{activeAgentSessions.length}</strong>
            <small>{failedAgentSessions.length} failed</small>
          </Link>
          <Link className="mission-lane" to="/autopilot">
            <span>Autopilot</span>
            <strong>{interventions.length}</strong>
            <small>{d?.counts.workflow_automations ?? 0} workflows</small>
          </Link>
          <Link className="mission-lane" to="/quality">
            <span>Gate</span>
            <strong>{gateQ.data?.gate ?? "unknown"}</strong>
            <small>{gateQ.data?.reasons?.[0] ?? "latest quality"}</small>
          </Link>
        </div>

        <div className="mission-grid">
          <div className="mission-panel">
            <div className="mission-panel-head">
              <h3>Next Actions</h3>
              <span>{missionItems.length}</span>
            </div>
            <div className="mission-list">
              {missionItems.length ? missionItems.map(item => (
                <Link key={item.id} className="mission-item" to={item.href}>
                  <span className={`mission-dot mission-dot-${item.tone}`} />
                  <span className="mission-item-main">
                    <strong>{item.title}</strong>
                    <small>{item.subtitle}</small>
                  </span>
                  <StatusBadge value={item.status} />
                </Link>
              )) : (
                <div className="empty small">No active operator actions.</div>
              )}
            </div>
          </div>

          <div className="mission-panel">
            <div className="mission-panel-head">
              <h3>Work Graph</h3>
              <Link className="today-inline-link" to="/work?tab=graph">Open</Link>
            </div>
            <div className="mission-list">
              {(workSummary?.top_items ?? []).slice(0, 4).map((item, index) => (
                <Link
                  key={`${readText(item.entity_id, item.id) || index}`}
                  className="mission-item"
                  to={workEntityHref(item)}
                >
                  <span className="mission-rank">{index + 1}</span>
                  <span className="mission-item-main">
                    <strong>{readText(item.title, item.entity_id, item.id) || "Work item"}</strong>
                    <small>{readText(item.why, item.entity_type) || "ranked"}</small>
                  </span>
                  <span className="badge badge-info">{readText(item.score) || "rank"}</span>
                </Link>
              ))}
              {!(workSummary?.top_items ?? []).length && (
                <div className="empty small">No ranked work items yet.</div>
              )}
            </div>
          </div>
        </div>
      </section>

      <div className="today-board">
        <div className="today-main-column">
          <section className="card today-card today-card-priority">
            <div className="card-header today-card-header">
              <div>
                <div className="today-card-kicker">Focus lane</div>
                <h2>Priority Actions</h2>
              </div>
              <span className="badge badge-info">{recommendedActions.length || 0} queued</span>
            </div>
            <div className="card-body">
              {recommendedActions.length ? (
                <ol className="today-priority-list">
                  {recommendedActions.map((action, index) => (
                    <li key={`${action}-${index}`} className="today-priority-item">
                      <div className="today-priority-index">0{index + 1}</div>
                      <div className="today-priority-body">
                        <div className="today-priority-title">{action}</div>
                        <div className="today-priority-sub">Suggested from current goals, open loops, and recent activity.</div>
                      </div>
                    </li>
                  ))}
                </ol>
              ) : (
                <div className="empty"><span className="empty-icon">▷</span>No suggested actions yet.</div>
              )}
            </div>
          </section>

          <section className="card today-card">
            <div className="card-header today-card-header">
              <div>
                <div className="today-card-kicker">Alignment</div>
                <h2>Goals and Tensions</h2>
              </div>
            </div>
            <div className="card-body">
              <div className="today-split-panels">
                <div className="today-panel">
                  <div className="today-panel-title">Active goals</div>
                  <div className="list-stack">
                    {activeGoals.map((row, index) => (
                      <div key={readText(row.id) || `goal-${index}`} className="list-item today-list-item">
                        <div className="list-item-main">
                          <div className="list-item-title">{readText(row.title, row.id) || "Goal"}</div>
                          <div className="list-item-sub">{formatGoalMeta(row)}</div>
                        </div>
                        <StatusBadge value={readText(row.status) || "active"} />
                      </div>
                    ))}
                    {!activeGoals.length && (
                      <div className="empty"><span className="empty-icon">◎</span>No active goals right now.</div>
                    )}
                  </div>
                </div>

                <div className="today-panel">
                  <div className="today-panel-title">Tensions</div>
                  <div className="list-stack">
                    {tensions.map((row, index) => (
                      <div key={`tension-${index}`} className="list-item today-list-item">
                        <div className="list-item-main">
                          <div className="list-item-title">{readText(row.lesson, row.title) || "Tension detected"}</div>
                          <div className="list-item-sub">{formatTensionText(row)}</div>
                        </div>
                        <span className="badge badge-pending">watch</span>
                      </div>
                    ))}
                    {!tensions.length && (
                      <div className="empty"><span className="empty-icon">✓</span>No tensions flagged.</div>
                    )}
                  </div>
                </div>
              </div>
            </div>
          </section>

          <section className="card today-card">
            <div className="card-header today-card-header">
              <div>
                <div className="today-card-kicker">Execution debt</div>
                <h2>Open Loops</h2>
              </div>
              <Link className="today-inline-link" to="/runner">Open CLI runner</Link>
            </div>
            <div className="card-body">
              <div className="list-stack">
                {openLoops.map((row, index) => (
                  <div key={readText(row.path) || `loop-${index}`} className="list-item today-loop-item">
                    <div className="list-item-main">
                      <div className="list-item-title">{readText(row.text, row.title) || "Open loop"}</div>
                      <div className="list-item-sub mono">{formatLoopLocation(row)}</div>
                    </div>
                    <span className="badge badge-pending">{readText(row.kind) || "todo"}</span>
                  </div>
                ))}
                {!openLoops.length && (
                  <div className="empty"><span className="empty-icon">✓</span>No open loops detected.</div>
                )}
              </div>
            </div>
          </section>
        </div>

        <div className="today-side-column">
          <section className="card today-card today-side-card">
            <div className="card-header today-card-header">
              <div>
                <div className="today-card-kicker">Queue</div>
                <h2>Review and Approvals</h2>
              </div>
              <Link className="today-inline-link" to="/work?tab=approvals">Open approvals</Link>
            </div>
            <div className="card-body">
              <div className="list-stack">
                {approvals.map(approval => (
                  <div key={approval.request_id} className="list-item today-list-item">
                    <div className="list-item-main">
                      <div className="list-item-title">{approval.tool_name}</div>
                      <div className="list-item-sub">{readText(approval.payload.display, approval.request_id) || "Approval request"}</div>
                    </div>
                    <StatusBadge value={approval.status} />
                  </div>
                ))}
                {captures.map((row, index) => (
                  <div key={`capture-${index}`} className="list-item today-list-item">
                    <div className="list-item-main">
                      <div className="list-item-title">{readText(row.event_type, row.title) || "Capture"}</div>
                      <div className="list-item-sub">{formatReviewDetail(row)}</div>
                    </div>
                    <span className="badge badge-info">review</span>
                  </div>
                ))}
                {!approvals.length && !captures.length && (
                  <div className="empty"><span className="empty-icon">✓</span>Nothing waiting for review.</div>
                )}
              </div>
            </div>
          </section>

          <section className="card today-card today-side-card">
            <div className="card-header today-card-header">
              <div>
                <div className="today-card-kicker">Memory</div>
                <h2>Recent Memory Updates</h2>
              </div>
              <Link className="today-inline-link" to="/memory">Open memory</Link>
            </div>
            <div className="card-body">
              <div className="list-stack">
                {memoryUpdates.map((row, index) => (
                  <div key={readText(row.memory_id) || `memory-${index}`} className="list-item today-list-item">
                    <div className="list-item-main">
                      <div className="list-item-title">{readText(row.title) || "Memory"}</div>
                      <div className="list-item-sub">{formatMemorySummary(row)}</div>
                    </div>
                    <StatusBadge value={readText(row.status) || "active"} />
                  </div>
                ))}
                {!memoryUpdates.length && (
                  <div className="empty"><span className="empty-icon">M</span>No recent memory updates.</div>
                )}
              </div>
            </div>
          </section>

          <section className="card today-card today-side-card">
            <div className="card-header today-card-header">
              <div>
                <div className="today-card-kicker">Maintenance</div>
                <h2>Interventions</h2>
              </div>
              <Link className="today-inline-link" to="/autopilot">Open autopilot</Link>
            </div>
            <div className="card-body">
              <div className="list-stack">
                {interventions.map((row, index) => (
                  <div
                    key={readText(row.automation_id, row.integration_id) || readText(row.name) || `intervention-${index}`}
                    className="list-item today-list-item"
                  >
                    <div className="list-item-main">
                      <div className="list-item-title">
                        {readText(row.name, row.automation_id, row.integration_id) || "Automation"}
                      </div>
                      <div className="list-item-sub">{formatInterventionSummary(row)}</div>
                    </div>
                    <StatusBadge value={readText(row.status) || "attention"} />
                  </div>
                ))}
                {!interventions.length && (
                  <div className="empty"><span className="empty-icon">O</span>No interventions needed right now.</div>
                )}
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}

import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { DeepLinkButton } from "../components/DeepLinkButton";
import { EntityInspector } from "../components/EntityInspector";
import { EntityList, type EntityListRow } from "../components/EntityList";
import { StatusBadge } from "../components/StatusBadge";
import { StatusFilterBar } from "../components/StatusFilterBar";
import { useToast } from "../components/Toast";
import { WorkspaceNotice } from "../components/WorkspaceNotice";
import type {
  DecisionSummary,
  ProjectSummary,
  TaskSummary,
  WorkPlanProject,
  WorkPlanSummary,
  WorkSummary,
} from "../types";

type WorkTab =
  | "projects"
  | "tasks"
  | "commitments"
  | "decisions"
  | "people"
  | "conversations"
  | "events"
  | "openLoops"
  | "approvals"
  | "graph";
type LocalWorkTab = "commitments" | "people" | "conversations" | "events" | "openLoops";
type EntityPerspective = "plan" | "followThrough" | "relationships" | "review";
type Row = Record<string, unknown>;

interface LocalEntityRow extends EntityListRow {
  payload: Row;
}

const ENTITY_META: Record<WorkTab, { label: string; perspective: EntityPerspective }> = {
  projects: { label: "Projects", perspective: "plan" },
  tasks: { label: "Tasks", perspective: "plan" },
  decisions: { label: "Decisions", perspective: "plan" },
  commitments: { label: "Commitments", perspective: "followThrough" },
  events: { label: "Events", perspective: "followThrough" },
  openLoops: { label: "Open Loops", perspective: "followThrough" },
  people: { label: "People Graph", perspective: "relationships" },
  conversations: { label: "Conversations", perspective: "relationships" },
  approvals: { label: "Approvals", perspective: "review" },
  graph: { label: "Work Graph", perspective: "review" },
};

const ENTITY_TYPES = Object.keys(ENTITY_META) as WorkTab[];

const PERSPECTIVES: Array<{ value: EntityPerspective; label: string; types: WorkTab[] }> = [
  { value: "plan", label: "Work Plan", types: ["projects", "tasks", "decisions"] },
  { value: "followThrough", label: "Follow-through", types: ["commitments", "events", "openLoops"] },
  { value: "relationships", label: "People & Threads", types: ["people", "conversations"] },
  { value: "review", label: "Review Queue", types: ["approvals", "graph"] },
];

const TASK_STATUS_OPTIONS = [
  { value: "all", label: "All" },
  { value: "pending", label: "Scheduled pending" },
  { value: "open", label: "Agent open" },
  { value: "in_progress", label: "In progress" },
  { value: "blocked", label: "Blocked" },
  { value: "done", label: "Done" },
];

const DECISION_SOURCE_OPTIONS = [
  { value: "all", label: "All" },
  { value: "runtime", label: "Runtime" },
  { value: "catalog", label: "Catalog" },
];

function isWorkTab(value: string | null): value is WorkTab {
  return ENTITY_TYPES.some(tab => tab === value);
}

function text(value: unknown, fallback = "") {
  return typeof value === "string" && value.trim() ? value : fallback;
}

function asRows(value: unknown): Row[] {
  return Array.isArray(value) ? value.filter((item): item is Row => Boolean(item) && typeof item === "object" && !Array.isArray(item)) : [];
}

function asStringList(value: unknown): string[] {
  return Array.isArray(value) ? value.map(item => String(item ?? "").trim()).filter(Boolean) : [];
}

function uniqById(rows: LocalEntityRow[]) {
  const seen = new Set<string>();
  return rows.filter(row => {
    if (seen.has(row.id)) return false;
    seen.add(row.id);
    return true;
  });
}

function isLocalTab(tab: WorkTab): tab is LocalWorkTab {
  return ["commitments", "people", "conversations", "events", "openLoops"].includes(tab);
}

function perspectiveForTab(tab: WorkTab) {
  return ENTITY_META[tab].perspective;
}

function defaultTabForPerspective(perspective: EntityPerspective) {
  return PERSPECTIVES.find(item => item.value === perspective)?.types[0] ?? "projects";
}

export default function WorkPage() {
  const [params, setParams] = useSearchParams();
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const requestedTab = params.get("tab");
  const tab: WorkTab = isWorkTab(requestedTab) ? requestedTab : "projects";
  const selectedId = params.get("id")?.trim() || null;
  const [taskStatus, setTaskStatus] = useState("all");
  const [decisionSource, setDecisionSource] = useState("all");
  const [entitySearch, setEntitySearch] = useState("");

  const summaryQ = useQuery({ queryKey: ["work-summary"], queryFn: api.workSummary, refetchInterval: 15000 });
  const projectsQ = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const tasksQ = useQuery({
    queryKey: ["tasks", taskStatus],
    queryFn: () => api.tasks({ status: taskStatus === "all" ? undefined : taskStatus }),
  });
  const decisionsQ = useQuery({
    queryKey: ["decisions", decisionSource],
    queryFn: () => api.decisions({ source: decisionSource === "all" ? undefined : decisionSource }),
  });
  const approvalsQ = useQuery({ queryKey: ["approvals"], queryFn: () => api.approvals("pending") });

  const workSummary = summaryQ.data;
  const workGraph = (workSummary?.work_graph ?? {}) as Row;
  const workGraphSummary = (workGraph.summary ?? {}) as Row;
  const workPlan = workSummary?.work_plan;
  const localRowsByTab = useMemo(() => ({
    commitments: commitmentRows(workSummary),
    people: peopleRows(workSummary),
    conversations: conversationRows(workSummary),
    events: eventRows(workSummary),
    openLoops: openLoopRows(workSummary),
  }), [workSummary]);

  const entityRows: EntityListRow[] = useMemo(() => {
    if (tab === "projects") return (projectsQ.data?.projects ?? []).map(projectRow);
    if (tab === "tasks") return (tasksQ.data?.tasks ?? []).map(taskRow);
    if (tab === "commitments") return localRowsByTab.commitments;
    if (tab === "decisions") return (decisionsQ.data?.decisions ?? []).map(decisionRow);
    if (tab === "people") return localRowsByTab.people;
    if (tab === "conversations") return localRowsByTab.conversations;
    if (tab === "events") return localRowsByTab.events;
    if (tab === "openLoops") return localRowsByTab.openLoops;
    if (tab === "approvals") {
      return (approvalsQ.data?.approvals ?? []).map(row => ({
        id: row.request_id,
        title: row.display || row.tool_name || row.request_id,
        subtitle: row.reason || row.subject || row.command_display,
        status: row.status,
        meta: row.created_at,
      }));
    }
    return (workSummary?.top_items ?? []).map((item, index) => ({
      id: String(item.entity_id ?? item.id ?? index),
      title: text(item.title, "Work item"),
      subtitle: `${text(item.entity_type, "entity")} · score ${String(item.score ?? "—")}`,
      status: text(item.status, "ranked"),
      meta: text(item.why),
    }));
  }, [approvalsQ.data, decisionsQ.data, localRowsByTab, projectsQ.data, tab, tasksQ.data, workSummary]);
  const visibleRows = useMemo(() => {
    const needle = entitySearch.trim().toLowerCase();
    if (!needle) return entityRows;
    return entityRows.filter(row => [
      row.id,
      row.title,
      row.subtitle,
      row.status,
      row.meta,
    ].some(value => String(value ?? "").toLowerCase().includes(needle)));
  }, [entityRows, entitySearch]);
  const entityCounts: Record<WorkTab, number> = {
    projects: projectsQ.data?.projects.length ?? Number(workGraphSummary.active_project_count ?? 0),
    tasks: tasksQ.data?.tasks.length ?? Number(workGraphSummary.open_task_count ?? 0),
    commitments: localRowsByTab.commitments.length || Number(workGraphSummary.open_commitment_count ?? 0),
    decisions: decisionsQ.data?.decisions.length ?? (workSummary?.decision_watchlist?.length ?? 0),
    people: localRowsByTab.people.length || Number(workGraphSummary.waiting_on_count ?? 0),
    conversations: localRowsByTab.conversations.length || Number(workGraphSummary.conversation_count ?? 0),
    events: localRowsByTab.events.length,
    openLoops: localRowsByTab.openLoops.length || Number(workGraphSummary.open_loop_count ?? 0),
    approvals: approvalsQ.data?.approvals.length ?? 0,
    graph: workSummary?.top_items?.length ?? 0,
  };
  const activePerspective = perspectiveForTab(tab);
  const visibleTypes = PERSPECTIVES.find(item => item.value === activePerspective)?.types ?? ["projects"];
  const selectedLocalEntity = isLocalTab(tab)
    ? localRowsByTab[tab].find(row => row.id === selectedId) ?? null
    : null;

  useEffect(() => {
    if (selectedId || !visibleRows.length || tab === "graph") return;
    updateRoute(tab, visibleRows[0].id, true);
  }, [selectedId, tab, visibleRows]);

  const detailQ = useQuery({
    queryKey: ["work-detail", tab, selectedId],
    queryFn: async () => {
      if (!selectedId) return null;
      if (tab === "projects") return api.project(selectedId);
      if (tab === "tasks") return api.task(selectedId);
      if (tab === "decisions") return api.decision(selectedId);
      if (tab === "approvals") return (await api.approval(selectedId)).approval;
      return null;
    },
    enabled: Boolean(selectedId && !isLocalTab(tab) && tab !== "graph"),
  });

  const updateTaskMut = useMutation({
    mutationFn: ({ taskRef, status }: { taskRef: string; status: string }) =>
      api.updateTask(taskRef, { status }),
    onSuccess: () => {
      addToast("Task updated", "success");
      queryClient.invalidateQueries({ queryKey: ["tasks"] });
      queryClient.invalidateQueries({ queryKey: ["work-summary"] });
      queryClient.invalidateQueries({ queryKey: ["work-detail", tab, selectedId] });
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Task update failed", "error"),
  });

  const approveMut = useMutation({
    mutationFn: ({ persist }: { persist: boolean }) => api.approve(String(selectedId), { persistRule: persist }),
    onSuccess: () => {
      addToast("Approved", "success");
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
      queryClient.invalidateQueries({ queryKey: ["work-summary"] });
      updateRoute("approvals", null);
    },
  });
  const denyMut = useMutation({
    mutationFn: () => api.deny(String(selectedId)),
    onSuccess: () => {
      addToast("Denied", "info");
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
      queryClient.invalidateQueries({ queryKey: ["work-summary"] });
      updateRoute("approvals", null);
    },
  });

  function updateRoute(nextTab: WorkTab, nextId?: string | null, replace = false) {
    if (nextTab !== tab) setEntitySearch("");
    const next = new URLSearchParams(params);
    next.set("tab", nextTab);
    const normalized = nextId?.trim();
    if (normalized) next.set("id", normalized);
    else next.delete("id");
    setParams(next, { replace });
  }

  function updatePerspective(nextPerspective: EntityPerspective) {
    updateRoute(defaultTabForPerspective(nextPerspective), null);
  }

  const selectedTask = tab === "tasks" ? ((detailQ.data as { task?: TaskSummary } | null)?.task ?? null) : null;

  return (
    <div className="page-grid">
      <section className="card entity-header" style={{ gridColumn: "1 / -1" }}>
        <div className="entity-title-block">
          <div>
            <div className="muted" style={{ fontSize: "0.76rem", textTransform: "uppercase", letterSpacing: 0, marginBottom: 4 }}>
              Entity Graph
            </div>
            <h1>Entities</h1>
          </div>
          <div className="entity-active-type">
            <span>{ENTITY_META[tab].label}</span>
            <strong>{String(entityCounts[tab] ?? 0)}</strong>
          </div>
        </div>
        <div className="entity-metrics">
          {[
            { label: "Plan", value: entityCounts.projects + entityCounts.tasks + entityCounts.decisions },
            { label: "Follow-through", value: entityCounts.commitments + entityCounts.events + entityCounts.openLoops },
            { label: "Relationships", value: entityCounts.people + entityCounts.conversations },
            { label: "Review", value: entityCounts.approvals + entityCounts.graph },
          ].map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{String(metric.value)}</div>
            </div>
          ))}
        </div>
      </section>

      {summaryQ.isError && (
        <div style={{ gridColumn: "1 / -1" }}>
          <WorkspaceNotice title="Work summary is unavailable" tone="error">
            The entity tabs can still load from their direct stores. Retry after the daemon settles.
          </WorkspaceNotice>
        </div>
      )}

      {activePerspective === "plan" && (
        <PlanningBoard
          plan={workPlan}
          selectedTaskRef={tab === "tasks" ? selectedId : null}
          onTaskSelect={(taskRef) => updateRoute("tasks", taskRef)}
          onProjectSelect={(projectId) => updateRoute("projects", projectId)}
        />
      )}

      <div className="work-layout" style={{ gridColumn: "1 / -1" }}>
        <section className="card work-rail">
          <div className="card-header">
            <h2>Entities</h2>
          </div>
          <div className="entity-perspectives">
            {PERSPECTIVES.map(item => {
              const count = item.types.reduce((total, type) => total + (entityCounts[type] ?? 0), 0);
              return (
                <button
                  key={item.value}
                  type="button"
                  className={activePerspective === item.value ? "active" : ""}
                  onClick={() => updatePerspective(item.value)}
                >
                  <span>{item.label}</span>
                  <strong>{String(count)}</strong>
                </button>
              );
            })}
          </div>
          <div className="entity-type-strip">
            {visibleTypes.map(entityType => (
              <button
                key={entityType}
                type="button"
                className={tab === entityType ? "active" : ""}
                onClick={() => updateRoute(entityType, null)}
              >
                <span>{ENTITY_META[entityType].label}</span>
                <span>{String(entityCounts[entityType] ?? 0)}</span>
              </button>
            ))}
          </div>
          <div className="entity-toolbar">
            <input
              type="search"
              value={entitySearch}
              onChange={(event) => setEntitySearch(event.currentTarget.value)}
              placeholder={`Filter ${ENTITY_META[tab].label.toLowerCase()}`}
              aria-label={`Filter ${ENTITY_META[tab].label}`}
            />
            <div className="work-filters">
              {tab === "tasks" && (
                <StatusFilterBar value={taskStatus} options={TASK_STATUS_OPTIONS} onChange={setTaskStatus} />
              )}
              {tab === "decisions" && (
                <StatusFilterBar value={decisionSource} options={DECISION_SOURCE_OPTIONS} onChange={setDecisionSource} />
              )}
            </div>
          </div>
          <div className="card-body work-list">
            <EntityList
              rows={visibleRows}
              selectedId={tab === "graph" ? null : selectedId}
              empty={emptyForTab(tab)}
              onSelect={(id) => tab === "graph" ? undefined : updateRoute(tab, id)}
            />
          </div>
        </section>

        <EntityInspector
          title={tab === "graph" ? "Work Graph" : `${ENTITY_META[tab].label} Detail`}
          subtitle={selectedId ? selectedId : "Select an entity to inspect detail, provenance, and controls."}
          actions={selectedId ? <DeepLinkButton href={`${window.location.origin}/entities?tab=${tab}&id=${encodeURIComponent(selectedId)}`} /> : null}
        >
          {tab === "graph" ? (
            <WorkGraphDetail summary={summaryQ.data} />
          ) : selectedLocalEntity ? (
            <LocalEntityDetailView tab={tab} row={selectedLocalEntity} />
          ) : detailQ.isLoading && selectedId ? (
            <div className="empty">Loading detail...</div>
          ) : detailQ.error ? (
            <WorkspaceNotice title="Unable to load detail" tone="error">
              {String((detailQ.error as Error).message || "The selected entity could not be loaded.")}
            </WorkspaceNotice>
          ) : tab === "projects" && detailQ.data ? (
            <ProjectDetailView detail={detailQ.data as Awaited<ReturnType<typeof api.project>>} />
          ) : selectedTask ? (
            <TaskDetailView
              task={selectedTask}
              pending={updateTaskMut.isPending}
              onStatus={(status) => updateTaskMut.mutate({ taskRef: selectedTask.task_ref, status })}
            />
          ) : tab === "decisions" && detailQ.data ? (
            <DecisionDetailView detail={detailQ.data as Awaited<ReturnType<typeof api.decision>>} />
          ) : tab === "approvals" && detailQ.data ? (
            <ApprovalDetailView
              approval={detailQ.data as Record<string, unknown>}
              approvePending={approveMut.isPending}
              denyPending={denyMut.isPending}
              onApprove={(persist) => approveMut.mutate({ persist })}
              onDeny={() => denyMut.mutate()}
            />
          ) : (
            <div className="empty">Select an entity to inspect.</div>
          )}
        </EntityInspector>
      </div>
    </div>
  );
}

const DEFAULT_PLAN_LANES: WorkPlanSummary["lanes"] = [
  { id: "backlog", label: "Backlog", count: 0, tasks: [] },
  { id: "todo", label: "Todo", count: 0, tasks: [] },
  { id: "doing", label: "Doing", count: 0, tasks: [] },
  { id: "blocked", label: "Blocked", count: 0, tasks: [] },
  { id: "done", label: "Done", count: 0, tasks: [] },
];

function PlanningBoard({
  plan,
  selectedTaskRef,
  onTaskSelect,
  onProjectSelect,
}: {
  plan?: WorkPlanSummary;
  selectedTaskRef: string | null;
  onTaskSelect: (taskRef: string) => void;
  onProjectSelect: (projectId: string) => void;
}) {
  const lanes = plan?.lanes?.length ? plan.lanes : DEFAULT_PLAN_LANES;
  const projects = (plan?.projects ?? []).slice(0, 6);
  return (
    <section className="card planning-board" style={{ gridColumn: "1 / -1" }}>
      <div className="planning-board-head">
        <div>
          <div className="section-eyebrow">Work Plan</div>
          <h2>Todo, backlog, active work, and blocked execution.</h2>
        </div>
        <div className="planning-counts">
          <span>{String(plan?.counts?.open ?? 0)} open</span>
          <span>{String(plan?.counts?.done ?? 0)} done</span>
        </div>
      </div>
      <div className="planning-lanes" aria-label="Planning board lanes">
        {lanes.map(lane => (
          <div key={lane.id} className={`planning-lane lane-${lane.id}`}>
            <div className="planning-lane-head">
              <span>{lane.label}</span>
              <strong>{String(lane.count)}</strong>
            </div>
            <div className="planning-task-stack">
              {lane.tasks.length ? lane.tasks.slice(0, 5).map(task => (
                <button
                  key={task.task_ref}
                  type="button"
                  className={`planning-task ${selectedTaskRef === task.task_ref ? "selected" : ""}`}
                  onClick={() => onTaskSelect(task.task_ref)}
                >
                  <span>{task.title}</span>
                  <small>{task.project_name || task.source} · {task.lane_reason || task.status}</small>
                </button>
              )) : <div className="empty small">No {lane.label.toLowerCase()} work.</div>}
            </div>
          </div>
        ))}
      </div>
      <div className="planning-projects" aria-label="Project health">
        {projects.length ? projects.map(project => (
          <ProjectHealthCard
            key={project.project_id}
            project={project}
            onSelect={() => onProjectSelect(project.project_id)}
          />
        )) : <div className="empty small">No project health rows yet.</div>}
      </div>
    </section>
  );
}

function ProjectHealthCard({
  project,
  onSelect,
}: {
  project: WorkPlanProject;
  onSelect: () => void;
}) {
  const nextAction = project.next_action;
  return (
    <button type="button" className={`project-health project-health-${project.health}`} onClick={onSelect}>
      <div>
        <span>{project.name}</span>
        <strong>{project.health.replace(/_/g, " ")}</strong>
      </div>
      <small>{nextAction?.title || project.risk_reasons[0] || "No immediate action recorded."}</small>
      <div className="project-health-counts">
        <span>{String(project.lane_counts?.todo ?? 0)} todo</span>
        <span>{String(project.lane_counts?.doing ?? 0)} doing</span>
        <span>{String(project.lane_counts?.blocked ?? 0)} blocked</span>
      </div>
    </button>
  );
}

function projectRow(row: ProjectSummary) {
  return {
    id: row.project_id,
    title: row.name,
    subtitle: `${row.open_task_count} open tasks · ${row.open_commitment_count} open commitments · ${String(row.knowledge_source_count ?? 0)} knowledge`,
    status: row.status,
    meta: row.deadline
      ? `deadline ${row.deadline}`
      : `priority ${row.priority} · ${row.visibility ?? "private"}`,
  };
}

function taskRow(row: TaskSummary) {
  return {
    id: row.task_ref,
    title: row.title,
    subtitle: `${row.source} · priority ${row.priority}${row.project_id ? ` · ${row.project_id}` : ""}`,
    status: row.status,
    meta: row.due_at ? `due ${row.due_at}` : row.description,
  };
}

function decisionRow(row: DecisionSummary) {
  return {
    id: row.decision_ref,
    title: row.title,
    subtitle: `${row.source}${row.project ? ` · ${row.project}` : ""}${row.actor_type ? ` · ${row.actor_type}` : ""}`,
    status: row.status,
    meta: row.rationale,
  };
}

function emptyForTab(tab: WorkTab) {
  switch (tab) {
    case "projects": return "No projects are visible yet.";
    case "tasks": return "No tasks match this filter.";
    case "commitments": return "No open commitments are visible yet.";
    case "decisions": return "No decisions match this filter.";
    case "people": return "No people graph signals are visible yet.";
    case "conversations": return "No active conversation entities are visible yet.";
    case "events": return "No upcoming events or recent meetings are visible yet.";
    case "openLoops": return "No open loops are visible yet.";
    case "approvals": return "No pending approvals.";
    case "graph": return "No ranked work graph items yet.";
  }
}

function commitmentRows(summary?: WorkSummary): LocalEntityRow[] {
  const graph = (summary?.work_graph ?? {}) as Row;
  const context = (summary?.operator_context ?? {}) as Row;
  const rankedCommitments = asRows(summary?.top_items).filter(row =>
    text(row.entity_type).toLowerCase().includes("commitment"),
  );
  const rows = [
    ...asRows(graph.stale_commitments),
    ...asRows(summary?.stale_commitments),
    ...asRows(context.stale_commitments),
    ...asRows(context.commitments),
    ...rankedCommitments,
  ];
  return uniqById(rows.map((row, index) => {
    const id = text(row.commitment_id, text(row.entity_id, `commitment:${index}`));
    const overdue = row.days_overdue != null ? `overdue ${String(row.days_overdue)}d` : "";
    const due = row.due_date ? `due ${String(row.due_date)}` : "";
    return {
      id,
      title: text(row.title, id),
      subtitle: [text(row.owner), text(row.project_id), due || overdue].filter(Boolean).join(" · "),
      status: text(row.status, overdue ? "stale" : "open"),
      meta: text(row.why, text(row.origin_type)),
      payload: row,
    };
  }));
}

function peopleRows(summary?: WorkSummary): LocalEntityRow[] {
  const graph = (summary?.work_graph ?? {}) as Row;
  const context = (summary?.operator_context ?? {}) as Row;
  const focusRows = asRows(graph.people_focus);
  const fallback = [...asRows(context.commitments), ...asRows(context.scheduled_tasks)].reduce<Row[]>((acc, row) => {
    const personId = text(row.owner_person_id);
    const displayName = text(row.owner);
    if (!personId && !displayName) return acc;
    acc.push({
      person_id: personId || null,
      display_name: displayName || personId,
      score: 1,
      open_commitment_count: row.commitment_id ? 1 : 0,
      pending_action_count: 0,
      project_ids: row.project_id ? [row.project_id] : [],
      linked_commitment_ids: row.commitment_id ? [row.commitment_id] : [],
      reason_summary: row.title ? `owns ${String(row.title)}` : "owns visible work",
    });
    return acc;
  }, []);
  return uniqById([...focusRows, ...fallback].map((row, index) => {
    const id = text(row.person_id, text(row.display_name, `person:${index}`));
    return {
      id,
      title: text(row.display_name, id),
      subtitle: text(row.reason_summary, "Linked to active work."),
      status: `${String(row.open_commitment_count ?? 0)} commitments`,
      meta: `${String(row.pending_action_count ?? 0)} pending actions · score ${String(row.score ?? "—")}`,
      payload: row,
    };
  }));
}

function conversationRows(summary?: WorkSummary): LocalEntityRow[] {
  const graph = (summary?.work_graph ?? {}) as Row;
  const context = (summary?.operator_context ?? {}) as Row;
  const rows = [
    ...asRows(graph.active_conversations),
    ...asRows(graph.inbox_threads),
    ...asRows(context.inbox_threads),
    ...asRows(graph.active_drafts),
    ...asRows(context.active_drafts),
  ];
  return uniqById(rows.map((row, index) => {
    const id = text(row.conversation_id, text(row.thread_id, text(row.draft_id, text(row.message_id, `conversation:${index}`))));
    const participant = text(row.participant_display_name, text(row.target_display_name, text(row.reply_to, text(row.to))));
    return {
      id,
      title: text(row.title, text(row.subject, id)),
      subtitle: [participant, text(row.latest_message_date), text(row.start)].filter(Boolean).join(" · "),
      status: text(row.waiting_state, text(row.source_type, "conversation")),
      meta: row.derived_commitments ? `${asRows(row.derived_commitments).length} derived commitments` : text(row.latest_direction),
      payload: row,
    };
  }));
}

function eventRows(summary?: WorkSummary): LocalEntityRow[] {
  const graph = (summary?.work_graph ?? {}) as Row;
  const context = (summary?.operator_context ?? {}) as Row;
  const upcoming = [...asRows(graph.upcoming_events), ...asRows(context.upcoming_events)].map(row => ({ ...row, entity_kind: "event" }));
  const meetings = asRows(context.recent_meetings).map(row => ({ ...row, entity_kind: "meeting" }));
  return uniqById([...upcoming, ...meetings].map((row, index) => {
    const id = text(row.id, text(row.record_id, `event:${index}`));
    const title = text(row.summary, text(row.meeting_title, id));
    const when = text(row.start, text(row.meeting_date));
    return {
      id,
      title,
      subtitle: [text(row.project), when, text(row.location)].filter(Boolean).join(" · "),
      status: text(row.entity_kind, "event"),
      meta: row.attendee_count != null
        ? `${String(row.attendee_count)} attendees`
        : `${String(row.decision_count ?? 0)} decisions · ${String(row.action_count ?? 0)} actions`,
      payload: row,
    };
  }));
}

function openLoopRows(summary?: WorkSummary): LocalEntityRow[] {
  const graph = (summary?.work_graph ?? {}) as Row;
  const context = (summary?.operator_context ?? {}) as Row;
  return uniqById([...asRows(graph.open_loops), ...asRows(context.open_loops)].map((row, index) => {
    const id = text(row.entity_id, `${text(row.path, "loop")}:${String(row.line ?? index)}`);
    return {
      id,
      title: text(row.title, text(row.text, id)),
      subtitle: [text(row.path), row.line != null ? `line ${String(row.line)}` : "", text(row.kind)].filter(Boolean).join(" · "),
      status: text(row.status, "open"),
      meta: text(row.why),
      payload: row,
    };
  }));
}

function LocalEntityDetailView({ tab, row }: { tab: LocalWorkTab; row: LocalEntityRow }) {
  const payload = row.payload;
  const title = text(payload.title, text(payload.display_name, text(payload.summary, text(payload.meeting_title, String(row.title)))));
  const subtitle = text(payload.reason_summary, text(payload.why, text(payload.subject, text(payload.text, String(row.subtitle ?? "")))));
  return (
    <div className="detail-stack">
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{title}</div>
          <div className="list-item-sub">{subtitle || "No description recorded."}</div>
        </div>
        {row.status ? <StatusBadge value={String(row.status)} /> : null}
      </div>
      {tab === "commitments" && (
        <>
          <MetricStrip rows={[
            ["Owner", text(payload.owner, "unassigned")],
            ["Due", text(payload.due_date, "none")],
            ["Project", text(payload.project_id, "none")],
            ["Origin", text(payload.origin_type, "unknown")],
          ]} />
          <DetailSection title="Follow-through" rows={[
            { title: "Owner", body: text(payload.owner, "No owner recorded.") },
            { title: "Notes", body: text(payload.notes, text(payload.why, "No notes recorded.")) },
          ]} empty="No follow-through detail." />
        </>
      )}
      {tab === "people" && (
        <>
          <MetricStrip rows={[
            ["Score", payload.score ?? "—"],
            ["Open commitments", payload.open_commitment_count ?? 0],
            ["Pending actions", payload.pending_action_count ?? 0],
            ["Projects", asStringList(payload.project_ids).length],
          ]} />
          <DetailSection
            title="Why this person matters"
            rows={asStringList(payload.reasons).map(reason => ({ title: reason, body: "" }))}
            empty={text(payload.reason_summary, "No people graph reasons recorded.")}
          />
          <DetailSection
            title="Linked Commitments"
            rows={asStringList(payload.linked_commitment_ids).map(id => ({ title: id, body: "Open commitment" }))}
            empty="No linked commitments."
          />
        </>
      )}
      {tab === "conversations" && (
        <>
          <MetricStrip rows={[
            ["Participant", text(payload.participant_display_name, text(payload.target_display_name, "unknown"))],
            ["Waiting", text(payload.waiting_state, "unknown")],
            ["Messages", payload.thread_message_count ?? "—"],
            ["Drafts", asStringList(payload.draft_ids).length],
          ]} />
          <DetailSection
            title="Derived Commitments"
            rows={asRows(payload.derived_commitments).map(item => ({
              title: text(item.title, "Commitment"),
              body: text(item.due_hint, text(item.source_message_id, "No due hint.")),
            }))}
            empty="No derived commitments."
          />
          <DetailSection
            title="Addresses"
            rows={asStringList(payload.participant_addresses).map(address => ({ title: address, body: "" }))}
            empty="No participant addresses recorded."
          />
        </>
      )}
      {tab === "events" && (
        <>
          <MetricStrip rows={[
            ["When", text(payload.start, text(payload.meeting_date, "unknown"))],
            ["Project", text(payload.project, "none")],
            ["Attendees", payload.attendee_count ?? "—"],
            ["Actions", payload.action_count ?? 0],
          ]} />
          <DetailSection
            title="Meeting Outputs"
            rows={[
              { title: "Decisions", body: String(payload.decision_count ?? 0) },
              { title: "Questions", body: String(payload.question_count ?? 0) },
              { title: "Follow-up artifact", body: text(payload.followup_artifact, "None recorded.") },
            ]}
            empty="No meeting output detail."
          />
        </>
      )}
      {tab === "openLoops" && (
        <>
          <MetricStrip rows={[
            ["Path", text(payload.path, "unknown")],
            ["Line", payload.line ?? "—"],
            ["Kind", text(payload.kind, "open loop")],
            ["Status", text(payload.status, "open")],
          ]} />
          <DetailSection
            title="Source"
            rows={[{ title: text(payload.path, "Unknown source"), body: text(payload.text, "No source text recorded.") }]}
            empty="No source detail."
          />
        </>
      )}
      <details className="diagnostic-details">
        <summary>Raw entity payload</summary>
        <pre className="json-block">{JSON.stringify(payload, null, 2)}</pre>
      </details>
    </div>
  );
}

function ProjectDetailView({ detail }: { detail: Awaited<ReturnType<typeof api.project>> }) {
  return (
    <div className="detail-stack">
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{detail.project.name}</div>
          <div className="list-item-sub">{detail.project.description || "No description recorded."}</div>
        </div>
        <StatusBadge value={detail.project.status} />
      </div>
      <MetricStrip rows={[
        ["Tasks", detail.tasks.length],
        ["Commitments", detail.commitments.length],
        ["Decisions", detail.decisions.length],
        ["Knowledge", detail.knowledge_sources?.length ?? 0],
      ]} />
      <MetricStrip rows={[
        ["Visibility", detail.project.visibility ?? "private"],
        ["Knowledge mode", detail.project.knowledge_mode ?? "curated"],
        ["Members", detail.members?.length ?? 0],
        ["Sessions", detail.recent_sessions?.length ?? 0],
      ]} />
      {detail.project.instructions ? (
        <DetailSection title="Project Instructions" rows={[{
          title: "Instructions",
          body: detail.project.instructions,
        }]} empty="No project instructions recorded." />
      ) : null}
      <DetailSection title="Project Knowledge" rows={asRows(detail.knowledge_sources).map(row => ({
        title: text(row.title, text(row.source_ref, "Knowledge source")),
        body: [
          text(row.source_type, "source"),
          text(row.source_ref),
          text(row.summary),
        ].filter(Boolean).join(" · "),
      }))} empty="No scoped knowledge sources." />
      <DetailSection title="Access" rows={asRows(detail.members).map(row => ({
        title: text(row.display_name, text(row.member_id, "Member")),
        body: `${text(row.role, "can_use")} · ${text(row.status, "active")}`,
      }))} empty="No shared members recorded." />
      <DetailSection title="Linked Sessions" rows={asRows(detail.recent_sessions).map(row => ({
        title: text(row.title, text(row.session_id, "Session")),
        body: `${text(row.session_id)} · ${text(row.role, "chat")}`,
      }))} empty="No linked chat sessions." />
      <DetailSection title="Milestones" rows={detail.project.milestones.map(row => ({
        title: text(row.title, "Milestone"),
        body: `${text(row.status, "pending")}${row.due_date ? ` · due ${String(row.due_date)}` : ""}`,
      }))} empty="No milestones recorded." />
      <DetailSection title="Commitments" rows={detail.commitments.map(row => ({
        title: text(row.title, "Commitment"),
        body: `${text(row.status, "open")} · ${text(row.priority, "medium")}${row.due_date ? ` · due ${String(row.due_date)}` : ""}`,
      }))} empty="No commitments recorded." />
      <DetailSection title="Linked Decisions" rows={detail.decisions.map(row => ({
        title: row.title,
        body: row.rationale || row.decision_ref,
      }))} empty="No linked decisions." />
      <pre className="json-block">{JSON.stringify(detail, null, 2)}</pre>
    </div>
  );
}

function TaskDetailView({
  task,
  pending,
  onStatus,
}: {
  task: TaskSummary;
  pending: boolean;
  onStatus: (status: string) => void;
}) {
  const nextDone = task.source === "scheduled" ? "done" : "done";
  const nextActive = task.source === "scheduled" ? "in_progress" : "in_progress";
  return (
    <div className="detail-stack">
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{task.title}</div>
          <div className="list-item-sub">{task.description || "No description recorded."}</div>
        </div>
        <StatusBadge value={task.status} />
      </div>
      <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
        <button className="btn btn-ghost btn-sm" disabled={pending} onClick={() => onStatus(nextActive)}>Mark active</button>
        <button className="btn btn-primary btn-sm" disabled={pending} onClick={() => onStatus(nextDone)}>Mark done</button>
        {task.source === "agent" && (
          <button className="btn btn-ghost btn-sm" disabled={pending} onClick={() => onStatus("blocked")}>Mark blocked</button>
        )}
      </div>
      <MetricStrip rows={[
        ["Source", task.source],
        ["Priority", task.priority],
        ["Owner", task.owner || "unassigned"],
        ["Project", task.project_id || "none"],
      ]} />
      <pre className="json-block">{JSON.stringify(task, null, 2)}</pre>
    </div>
  );
}

function DecisionDetailView({ detail }: { detail: Awaited<ReturnType<typeof api.decision>> }) {
  const decision = detail.decision;
  return (
    <div className="detail-stack">
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{decision.title}</div>
          <div className="list-item-sub">{decision.rationale || "No rationale recorded."}</div>
        </div>
        <StatusBadge value={decision.status} />
      </div>
      <MetricStrip rows={[
        ["Source", decision.source],
        ["Actor", [decision.actor_type, decision.actor_id].filter(Boolean).join("/") || "unknown"],
        ["Confidence", decision.confidence == null ? "—" : decision.confidence],
        ["Project", decision.project || "none"],
      ]} />
      {decision.trace_id && (
        <Link className="btn btn-ghost btn-sm" to={`/quality?run=${encodeURIComponent(decision.trace_id)}`}>
          Open linked trace
        </Link>
      )}
      <pre className="json-block">{JSON.stringify(detail.raw, null, 2)}</pre>
    </div>
  );
}

function ApprovalDetailView({
  approval,
  approvePending,
  denyPending,
  onApprove,
  onDeny,
}: {
  approval: Record<string, unknown>;
  approvePending: boolean;
  denyPending: boolean;
  onApprove: (persist: boolean) => void;
  onDeny: () => void;
}) {
  const payload = approval.tool_arguments ?? approval.tool_args ?? approval.payload ?? {};
  const impact = text(
    approval.preview_text,
    text(approval.command_display, text(approval.reason, "Review required before this action can continue.")),
  );
  return (
    <div className="detail-stack">
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{text(approval.display, text(approval.tool_name, "Approval request"))}</div>
          <div className="list-item-sub">{text(approval.reason, "Review required before this action can continue.")}</div>
        </div>
        <StatusBadge value={text(approval.status, "pending")} />
      </div>
      <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
        <button className="btn btn-primary btn-sm" disabled={approvePending} onClick={() => onApprove(false)}>Approve once</button>
        <button className="btn btn-ghost btn-sm" disabled={approvePending} onClick={() => onApprove(true)}>Always allow</button>
        <button className="btn btn-danger btn-sm" disabled={denyPending} onClick={onDeny}>Deny</button>
      </div>
      <DetailSection
        title="Impact"
        rows={[{ title: "This action will", body: impact }]}
        empty="No approval impact preview recorded."
      />
      <MetricStrip rows={[
        ["Tool", text(approval.tool_name, "unknown")],
        ["CWD", text(approval.cwd, "unknown")],
        ["Agent", text(approval.agent_id, "unknown")],
        ["Session", text(approval.session_id, "unknown")],
      ]} />
      <details className="diagnostic-details">
        <summary>Raw approval payload</summary>
        <pre className="json-block">{JSON.stringify(payload, null, 2)}</pre>
      </details>
    </div>
  );
}

function WorkGraphDetail({ summary }: { summary?: Awaited<ReturnType<typeof api.workSummary>> }) {
  const graph = (summary?.work_graph ?? {}) as Row;
  const graphSummary = (graph.summary ?? {}) as Row;
  const context = (summary?.operator_context ?? {}) as Row;
  return (
    <div className="detail-stack">
      <MetricStrip rows={[
        ["Top items", summary?.top_items?.length ?? 0],
        ["People focus", asRows(graph.people_focus).length],
        ["Conversations", asRows(graph.active_conversations).length],
        ["Open loops", graphSummary.open_loop_count ?? asRows(graph.open_loops).length],
        ["Decision watchlist", summary?.decision_watchlist.length ?? 0],
      ]} />
      <DetailSection
        title="People Focus"
        rows={asRows(graph.people_focus).map(row => ({
          title: text(row.display_name, text(row.person_id, "Person")),
          body: text(row.reason_summary, `${String(row.open_commitment_count ?? 0)} commitments · ${String(row.pending_action_count ?? 0)} actions`),
        }))}
        empty="No people graph focus rows."
      />
      <DetailSection
        title="Active Conversations"
        rows={asRows(graph.active_conversations).map(row => ({
          title: text(row.title, text(row.conversation_id, "Conversation")),
          body: [
            text(row.participant_display_name),
            text(row.waiting_state),
            `${asRows(row.derived_commitments).length} commitments`,
          ].filter(Boolean).join(" · "),
        }))}
        empty="No active conversations."
      />
      <DetailSection
        title="Recommended Actions"
        rows={(summary?.recommended_actions ?? []).map(row => ({
          title: row.command,
          body: row.why,
        }))}
        empty="No recommendations available."
      />
      <DetailSection
        title="Decision Watchlist"
        rows={(summary?.decision_watchlist ?? []).map(row => ({
          title: text(row.title, text(row.decision_id, "Decision")),
          body: `${text(row.assessment, "watch")} · ${String(row.stale_commitment_count ?? 0)} stale commitments · ${String(row.pending_action_count ?? 0)} pending actions`,
        }))}
        empty="No decisions are currently at risk."
      />
      <DetailSection
        title="Open Commitments"
        rows={asRows(context.commitments).map(row => ({
          title: text(row.title, text(row.commitment_id, "Commitment")),
          body: [text(row.owner), text(row.due_date), text(row.project_id)].filter(Boolean).join(" · "),
        }))}
        empty="No open commitments."
      />
      <DetailSection
        title="Dormant Projects"
        rows={(summary?.dormant_projects ?? []).map(row => ({
          title: text(row.name, text(row.project_id, "Project")),
          body: `${String(row.open_commitment_count ?? 0)} open commitments · ${String(row.days_since_latest_meeting ?? "no")} days since latest meeting`,
        }))}
        empty="No dormant projects flagged."
      />
      <DetailSection
        title="Open Loops"
        rows={asRows(graph.open_loops).map(row => ({
          title: text(row.title, text(row.text, "Open loop")),
          body: [text(row.path), row.line != null ? `line ${String(row.line)}` : ""].filter(Boolean).join(" · "),
        }))}
        empty="No open loops."
      />
      <DetailSection
        title="Upcoming Events"
        rows={[...asRows(graph.upcoming_events), ...asRows(context.upcoming_events)].map(row => ({
          title: text(row.summary, text(row.id, "Event")),
          body: [text(row.start), text(row.location), row.attendee_count != null ? `${String(row.attendee_count)} attendees` : ""].filter(Boolean).join(" · "),
        }))}
        empty="No upcoming events."
      />
      <pre className="json-block">{JSON.stringify(summary ?? {}, null, 2)}</pre>
    </div>
  );
}

function DetailSection({
  title,
  rows,
  empty,
}: {
  title: string;
  rows: Array<{ title: string; body: string }>;
  empty: string;
}) {
  return (
    <section className="detail-section">
      <h3>{title}</h3>
      <div className="list-stack">
        {rows.length ? rows.map((row, index) => (
          <div key={`${title}-${index}`} className="list-item">
            <div className="list-item-main">
              <div className="list-item-title">{row.title}</div>
              <div className="list-item-sub">{row.body}</div>
            </div>
          </div>
        )) : <div className="empty small">{empty}</div>}
      </div>
    </section>
  );
}

function MetricStrip({ rows }: { rows: Array<[string, unknown]> }) {
  return (
    <div className="metrics-grid compact">
      {rows.map(([label, value]) => (
        <div key={label} className="metric">
          <div className="metric-label">{label}</div>
          <div className="metric-value">{String(value)}</div>
        </div>
      ))}
    </div>
  );
}

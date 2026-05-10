import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../lib/api";
import { StatusBadge } from "../components/StatusBadge";
import { useToast } from "../components/Toast";
import type {
  WorkforceAuthoringPayload,
  WorkforceCapabilities,
  WorkforceDashboard,
  WorkforceDetail,
  WorkforceLesson,
  WorkforceProposal,
  WorkforceRunRecord,
  WorkforceRoleSummary,
  WorkforceSummary,
  WorkforceTemplate,
  WorkforceValidationResult,
} from "../types";

type WorkforceTab = "overview" | "runs" | "proposals" | "lessons" | "spec";
type BuilderMode = "create" | "edit";
type ProposalScope = "selected" | "all" | string;

const TABS: WorkforceTab[] = ["overview", "runs", "proposals", "lessons", "spec"];

const DEFAULT_DRAFT: WorkforceAuthoringPayload = {
  id: "my_review_workforce",
  version: "1.0.0",
  title: "My Review Workforce",
  description: "Local review-first workforce for recurring project checks.",
  tags: ["local", "review"],
  project_selector: { active: true, limit: 10 },
  schedule: null,
  memory: { evergreen: true, task_registry: true, flow: true, lessons: true },
  provider_policy: { primary: "local", fallbacks: [] },
  roles: [
    {
      id: "reviewer",
      goal: "Review selected projects and propose safe next actions for human approval.",
      skills: ["workflow/open-loops"],
      toolsets: ["projects", "workflow"],
      engine: "native",
      runner_kind: "chat",
      provider: "local",
      permission_mode: "ask",
      approval_mode: "ask",
      write_capable: false,
      runtime_budget_minutes: 20,
    },
  ],
};

const MEMORY_OPTIONS = [
  { key: "evergreen", label: "Evergreen docs" },
  { key: "task_registry", label: "Task registry" },
  { key: "flow", label: "Flow docs" },
  { key: "lessons", label: "Lessons learned" },
];

const SCHEDULE_PRESETS = [
  { label: "Manual", value: "" },
  { label: "Weekdays 08:30", value: "cron:30 8 * * 1-5" },
  { label: "Weekdays 09:00", value: "cron:0 9 * * 1-5" },
  { label: "Monday 10:00", value: "cron:0 10 * * 1" },
  { label: "Daily interval", value: "interval:86400" },
];

export default function WorkforcesPage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const [search, setSearch] = useState("");
  const [tagFilter, setTagFilter] = useState("all");
  const [sourceFilter, setSourceFilter] = useState("all");
  const [scheduleFilter, setScheduleFilter] = useState("all");
  const [proposalStatus, setProposalStatus] = useState("proposed");
  const [proposalKind, setProposalKind] = useState("all");
  const [proposalScope, setProposalScope] = useState<ProposalScope>("selected");
  const [projectScope, setProjectScope] = useState("");
  const [dryRun, setDryRun] = useState(true);
  const [detach, setDetach] = useState(false);
  const [builderOpen, setBuilderOpen] = useState(false);
  const [builderMode, setBuilderMode] = useState<BuilderMode>("create");
  const [builderStep, setBuilderStep] = useState(0);
  const [selectedTemplate, setSelectedTemplate] = useState("blank_review_team");
  const [draft, setDraft] = useState<WorkforceAuthoringPayload>(DEFAULT_DRAFT);
  const [validation, setValidation] = useState<WorkforceValidationResult | null>(null);

  const selectedId = params.get("id")?.trim() || "";
  const tab = normalizeTab(params.get("tab"));

  const workforcesQ = useQuery({
    queryKey: ["workforces", "all"],
    queryFn: () => api.workforces({ include_disabled: true }),
  });
  const capabilitiesQ = useQuery({ queryKey: ["workforces-capabilities"], queryFn: api.workforceCapabilities });
  const templatesQ = useQuery({ queryKey: ["workforces-templates"], queryFn: api.workforceTemplates });
  const detailQ = useQuery({
    queryKey: ["workforce", selectedId],
    queryFn: () => api.workforce(selectedId),
    enabled: Boolean(selectedId),
  });
  const dashboardQ = useQuery({
    queryKey: ["workforces-dashboard", selectedId],
    queryFn: () => api.workforceDashboard(selectedId || null),
    enabled: Boolean(selectedId),
    refetchInterval: selectedId ? 8000 : false,
  });
  const proposalWorkforceId = proposalScope === "selected"
    ? selectedId
    : proposalScope === "all"
      ? ""
      : proposalScope;
  const proposalsQ = useQuery({
    queryKey: ["workforces-proposals", proposalWorkforceId || "all", proposalStatus, proposalKind],
    queryFn: () => api.workforceProposals({
      workforce_id: proposalWorkforceId || undefined,
      status: proposalStatus === "all" ? undefined : proposalStatus,
      kind: proposalKind === "all" ? undefined : proposalKind,
      limit: 100,
    }),
    enabled: tab === "proposals",
    refetchInterval: tab === "proposals" ? 8000 : false,
  });
  const reviewQueueQ = useQuery({
    queryKey: ["workforces-proposals", "queue", "proposed"],
    queryFn: () => api.workforceProposals({ status: "proposed", limit: 5 }),
    refetchInterval: 8000,
  });

  const workforces = workforcesQ.data?.workforces ?? [];
  const filtered = useMemo(
    () => filterWorkforces(workforces, { search, tagFilter, sourceFilter, scheduleFilter }),
    [workforces, search, tagFilter, sourceFilter, scheduleFilter],
  );
  const selected = detailQ.data?.workforce;
  const dashboard = dashboardQ.data;

  useEffect(() => {
    if (selectedId || !workforces.length) return;
    const first = workforces[0];
    setParams({ id: first.id, tab }, { replace: true });
  }, [selectedId, setParams, tab, workforces]);

  useEffect(() => {
    if (builderMode === "edit" || selectedTemplate === "__custom__") return;
    const template = templatesQ.data?.templates.find(row => row.template_id === selectedTemplate);
    if (!template) return;
    setDraft(cloneTemplateSpec(template));
    setValidation(null);
  }, [builderMode, selectedTemplate, templatesQ.data]);

  const runMut = useMutation({
    mutationFn: () =>
      api.workforceRun(selectedId, {
        project_ids: splitCsv(projectScope),
        dry_run,
        detach,
      }),
    onSuccess: () => {
      addToast("Workforce run started", "success");
      invalidateWorkforces(queryClient, selectedId);
    },
    onError: () => addToast("Workforce run failed", "error"),
  });
  const continueRunMut = useMutation({
    mutationFn: (payload: { runId: string; detach: boolean }) =>
      api.workforceContinue(payload.runId, { detach: payload.detach }),
    onSuccess: () => {
      addToast("Workforce run continued", "success");
      invalidateWorkforces(queryClient, selectedId);
    },
    onError: () => addToast("Continue failed", "error"),
  });
  const deployMut = useMutation({
    mutationFn: () => api.workforceDeploy(selectedId),
    onSuccess: () => {
      addToast("Workforce schedule deployed", "success");
      invalidateWorkforces(queryClient, selectedId);
    },
    onError: () => addToast("Deploy failed", "error"),
  });
  const enableMut = useMutation({
    mutationFn: (enabled: boolean) => enabled ? api.workforceEnable(selectedId) : api.workforceDisable(selectedId),
    onSuccess: () => {
      addToast("Workforce registry updated", "success");
      invalidateWorkforces(queryClient, selectedId);
    },
    onError: () => addToast("Registry update failed", "error"),
  });
  const reviewProposalMut = useMutation({
    mutationFn: (proposalId: string) => api.workforceReviewProposal(proposalId),
    onSuccess: () => {
      addToast("Proposal reviewed", "success");
      invalidateWorkforces(queryClient, selectedId);
    },
    onError: () => addToast("Review failed", "error"),
  });
  const rejectProposalMut = useMutation({
    mutationFn: (proposalId: string) => api.workforceRejectProposal(proposalId),
    onSuccess: () => {
      addToast("Proposal rejected", "info");
      invalidateWorkforces(queryClient, selectedId);
    },
    onError: () => addToast("Reject failed", "error"),
  });
  const promoteLessonMut = useMutation({
    mutationFn: (lessonId: string) => api.workforcePromoteLesson(lessonId),
    onSuccess: () => {
      addToast("Lesson promoted", "success");
      invalidateWorkforces(queryClient, selectedId);
    },
    onError: () => addToast("Promote failed", "error"),
  });
  const validateMut = useMutation({
    mutationFn: () => api.workforceValidate(draft),
    onSuccess: setValidation,
    onError: (error) => setValidation(errorValidation(error)),
  });
  const createMut = useMutation({
    mutationFn: () => api.workforceCreate(draft),
    onSuccess: (payload) => {
      setValidation(payload);
      if (payload.valid && payload.workforce?.id) {
        addToast("Workforce created", "success");
        setBuilderOpen(false);
        setBuilderStep(0);
        queryClient.invalidateQueries({ queryKey: ["workforces"] });
        navigate(`/workforces?id=${encodeURIComponent(payload.workforce.id)}&tab=overview`);
      }
    },
    onError: (error) => setValidation(errorValidation(error)),
  });
  const updateMut = useMutation({
    mutationFn: () => api.workforceUpdate(selectedId, draft),
    onSuccess: (payload) => {
      setValidation(payload);
      if (payload.valid && payload.workforce?.id) {
        addToast("Workforce updated", "success");
        setBuilderOpen(false);
        setBuilderStep(0);
        invalidateWorkforces(queryClient, payload.workforce.id);
        navigate(`/workforces?id=${encodeURIComponent(payload.workforce.id)}&tab=overview`);
      }
    },
    onError: (error) => setValidation(errorValidation(error)),
  });

  function openNewWorkforce() {
    setBuilderMode("create");
    setSelectedTemplate("blank_review_team");
    const template = templatesQ.data?.templates.find(row => row.template_id === "blank_review_team");
    setDraft(template ? cloneTemplateSpec(template) : DEFAULT_DRAFT);
    setValidation(null);
    setBuilderStep(0);
    setBuilderOpen(true);
  }

  function openCloneWorkforce() {
    if (!selected) return;
    setBuilderMode("create");
    setSelectedTemplate("__custom__");
    setDraft(cloneWorkforceDetail(selected));
    setValidation(null);
    setBuilderStep(1);
    setBuilderOpen(true);
  }

  function openEditWorkforce() {
    if (!selected || selected.source_type !== "local_overlay") return;
    setBuilderMode("edit");
    setSelectedTemplate("__custom__");
    setDraft(workforceDetailToPayload(selected));
    setValidation(null);
    setBuilderStep(0);
    setBuilderOpen(true);
  }

  if (params.get("mode") === "workforces") {
    const id = params.get("id") || "";
    return <Navigate to={`/workforces${id ? `?id=${encodeURIComponent(id)}` : ""}`} replace />;
  }

  return (
    <div className="page-grid">
      <section className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            AI Workforce
          </div>
          <h1>Review-first agent teams for recurring local work.</h1>
          <p>Run, schedule, inspect, and author local workforces without giving them external side effects.</p>
        </div>
        <div className="metrics-grid">
          <Metric label="Workforces" value={workforces.length} />
          <Metric label="Proposals" value={Number(dashboard?.summary?.proposal_count ?? 0)} />
          <Metric label="Pending" value={Number(dashboard?.summary?.pending_proposal_count ?? 0)} />
          <Metric label="Runs" value={Number(dashboard?.summary?.run_count ?? 0)} />
        </div>
      </section>

      {builderOpen && (
        <WorkforceBuilder
          mode={builderMode}
          step={builderStep}
          setStep={setBuilderStep}
          selectedTemplate={selectedTemplate}
          setSelectedTemplate={setSelectedTemplate}
          templates={templatesQ.data?.templates ?? []}
          capabilities={capabilitiesQ.data}
          draft={draft}
          setDraft={(next) => {
            setDraft(next);
            setValidation(null);
          }}
          validation={validation}
          validatePending={validateMut.isPending}
          savePending={createMut.isPending || updateMut.isPending}
          onValidate={() => validateMut.mutate()}
          onSave={() => builderMode === "edit" ? updateMut.mutate() : createMut.mutate()}
          onClose={() => setBuilderOpen(false)}
        />
      )}

      <div
        style={{
          gridColumn: "1 / -1",
          display: "grid",
          gridTemplateColumns: "minmax(280px, 340px) minmax(0, 1fr) minmax(300px, 380px)",
          gap: 18,
          minHeight: 760,
        }}
      >
        <section className="card work-rail">
          <div className="card-header">
            <h2>Catalog</h2>
            <button className="btn btn-primary btn-sm" onClick={openNewWorkforce}>
              New workforce
            </button>
          </div>
          <div className="card-body" style={{ display: "grid", gap: 10, overflow: "auto" }}>
            <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search workforces" />
            <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
              <select value={tagFilter} onChange={(event) => setTagFilter(event.target.value)}>
                <option value="all">All tags</option>
                {allTags(workforces).map(tag => <option key={tag} value={tag}>{tag}</option>)}
              </select>
              <select value={sourceFilter} onChange={(event) => setSourceFilter(event.target.value)}>
                <option value="all">All sources</option>
                <option value="built_in">Built-in</option>
                <option value="local_overlay">Local overlay</option>
              </select>
              <select value={scheduleFilter} onChange={(event) => setScheduleFilter(event.target.value)}>
                <option value="all">Any schedule</option>
                <option value="scheduled">Scheduled</option>
                <option value="manual">Manual</option>
              </select>
            </div>
            <WorkforceCatalog rows={filtered} selectedId={selectedId} onSelect={(id) => navigate(`/workforces?id=${encodeURIComponent(id)}&tab=${tab}`)} />
          </div>
        </section>

        <section className="card" style={{ overflow: "hidden", display: "flex", flexDirection: "column" }}>
          <div className="card-header">
            <div>
              <h2>{selected?.title ?? "Select a workforce"}</h2>
              <div className="muted small">{selected?.description ?? "Choose a workforce from the catalog."}</div>
            </div>
            {selected && <StatusBadge value={selected.enabled === false ? "disabled" : selected.source_type ?? "ready"} />}
          </div>
          <div className="card-body" style={{ borderBottom: "1px solid var(--border)" }}>
            <div className="seg">
              {TABS.map(value => (
                <button
                  key={value}
                  className={tab === value ? "active" : ""}
                  onClick={() => navigate(`/workforces?id=${encodeURIComponent(selectedId)}&tab=${value}`)}
                  disabled={!selectedId}
                >
                  {label(value)}
                </button>
              ))}
            </div>
          </div>
          <div className="card-body" style={{ overflow: "auto", flex: 1 }}>
            {selected ? (
              <WorkforceMainTab
                tab={tab}
                detail={selected}
                dashboard={dashboard}
                proposalStatus={proposalStatus}
                proposalKind={proposalKind}
                proposalScope={proposalScope}
                proposals={proposalsQ.data?.proposals ?? dashboard?.proposals ?? []}
                workforces={workforces}
                setProposalStatus={setProposalStatus}
                setProposalKind={setProposalKind}
                setProposalScope={setProposalScope}
                proposalPending={reviewProposalMut.isPending || rejectProposalMut.isPending}
                lessonPending={promoteLessonMut.isPending}
                continuePending={continueRunMut.isPending}
                onReviewProposal={(proposalId) => reviewProposalMut.mutate(proposalId)}
                onRejectProposal={(proposalId) => rejectProposalMut.mutate(proposalId)}
                onPromoteLesson={(lessonId) => promoteLessonMut.mutate(lessonId)}
                onContinueRun={(runId) => continueRunMut.mutate({ runId, detach })}
              />
            ) : (
              <div className="empty">Select a workforce to inspect its roles, runs, proposals, and spec.</div>
            )}
          </div>
        </section>

        <section className="card work-rail">
          <div className="card-header"><h2>Control</h2></div>
          <div className="card-body" style={{ display: "grid", gap: 14, overflow: "auto" }}>
            <RunControls
              selected={selected}
              dashboard={dashboard}
              projectScope={projectScope}
              setProjectScope={setProjectScope}
              dryRun={dryRun}
              setDryRun={setDryRun}
              detach={detach}
              setDetach={setDetach}
              runPending={runMut.isPending}
              deployPending={deployMut.isPending}
              togglePending={enableMut.isPending}
              continuePending={continueRunMut.isPending}
              onRun={() => runMut.mutate()}
              onContinueRun={(runId) => continueRunMut.mutate({ runId, detach })}
              onDeploy={() => deployMut.mutate()}
              onToggleEnabled={() => enableMut.mutate(!(selected?.enabled ?? true))}
              onClone={openCloneWorkforce}
              onEdit={openEditWorkforce}
            />
            <ReviewRail
              proposals={reviewQueueQ.data?.proposals ?? dashboard?.proposals ?? []}
              proposalPending={reviewProposalMut.isPending || rejectProposalMut.isPending}
              onReviewProposal={(proposalId) => reviewProposalMut.mutate(proposalId)}
              onRejectProposal={(proposalId) => rejectProposalMut.mutate(proposalId)}
            />
          </div>
        </section>
      </div>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="metric">
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
    </div>
  );
}

function WorkforceCatalog({
  rows,
  selectedId,
  onSelect,
}: {
  rows: WorkforceSummary[];
  selectedId: string;
  onSelect: (id: string) => void;
}) {
  if (!rows.length) return <div className="empty small">No workforces match these filters.</div>;
  const groups = new Map<string, WorkforceSummary[]>();
  for (const row of rows) {
    const key = row.source_type === "local_overlay" ? "Local overlays" : (row.tags.find(tag => tag !== "local") ?? "Built-in");
    groups.set(key, [...(groups.get(key) ?? []), row]);
  }
  return (
    <div className="list-stack">
      {Array.from(groups.entries()).map(([group, groupRows]) => (
        <section key={group} className="list-stack" aria-label={`${group} workforces`}>
          <div className="list-item-sub" style={{ padding: "4px 6px", textTransform: "uppercase" }}>{group}</div>
          {groupRows.map(row => (
            <button
              key={row.id}
              className={`list-item interactive ${selectedId === row.id ? "selected" : ""}`}
              onClick={() => onSelect(row.id)}
            >
              <div className="list-item-main">
                <div className="list-item-title">{row.title}</div>
                <div className="list-item-sub">
                  {[row.id, row.schedule ?? "manual", `${row.role_count ?? row.roles.length} roles`].join(" | ")}
                </div>
              </div>
              <StatusBadge value={row.enabled === false ? "disabled" : row.source_type ?? "ready"} />
            </button>
          ))}
        </section>
      ))}
    </div>
  );
}

function WorkforceMainTab({
  tab,
  detail,
  dashboard,
  proposalStatus,
  proposalKind,
  proposalScope,
  proposals,
  workforces,
  setProposalStatus,
  setProposalKind,
  setProposalScope,
  proposalPending,
  lessonPending,
  continuePending,
  onReviewProposal,
  onRejectProposal,
  onPromoteLesson,
  onContinueRun,
}: {
  tab: WorkforceTab;
  detail: WorkforceDetail;
  dashboard?: WorkforceDashboard;
  proposalStatus: string;
  proposalKind: string;
  proposalScope: ProposalScope;
  proposals: WorkforceProposal[];
  workforces: WorkforceSummary[];
  setProposalStatus: (value: string) => void;
  setProposalKind: (value: string) => void;
  setProposalScope: (value: ProposalScope) => void;
  proposalPending: boolean;
  lessonPending: boolean;
  continuePending: boolean;
  onReviewProposal: (proposalId: string) => void;
  onRejectProposal: (proposalId: string) => void;
  onPromoteLesson: (lessonId: string) => void;
  onContinueRun: (runId: string) => void;
}) {
  if (tab === "runs") {
    return (
      <RunsTab
        dashboard={dashboard}
        continuePending={continuePending}
        onContinueRun={onContinueRun}
      />
    );
  }
  if (tab === "proposals") {
    return (
      <ProposalsTab
        proposals={proposals}
        status={proposalStatus}
        kind={proposalKind}
        scope={proposalScope}
        workforces={workforces}
        setStatus={setProposalStatus}
        setKind={setProposalKind}
        setScope={setProposalScope}
        pending={proposalPending}
        onReview={onReviewProposal}
        onReject={onRejectProposal}
      />
    );
  }
  if (tab === "lessons") {
    return (
      <LessonsTab
        lessons={dashboard?.lessons ?? []}
        pending={lessonPending}
        onPromote={onPromoteLesson}
      />
    );
  }
  if (tab === "spec") return <pre className="json-block">{JSON.stringify(detail, null, 2)}</pre>;
  return <OverviewTab detail={detail} dashboard={dashboard} />;
}

function OverviewTab({ detail, dashboard }: { detail: WorkforceDetail; dashboard?: WorkforceDashboard }) {
  return (
    <div className="detail-stack">
      <div className="metrics-grid compact">
        <Metric label="Runs" value={Number(dashboard?.summary?.run_count ?? 0)} />
        <Metric label="Role sessions" value={Number(dashboard?.summary?.role_run_count ?? 0)} />
        <Metric label="Artifacts" value={Number(dashboard?.summary?.artifact_count ?? 0)} />
        <Metric label="Proposals" value={Number(dashboard?.summary?.proposal_count ?? 0)} />
      </div>
      <section>
        <h3>Project Selection</h3>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">{detail.project_selector?.active === false ? "Explicit projects" : "Active projects"}</div>
            <div className="list-item-sub">
              {[
                Array.isArray(detail.project_selector?.project_ids) && detail.project_selector.project_ids.length
                  ? `ids ${detail.project_selector.project_ids.join(", ")}`
                  : "",
                detail.project_selector?.limit ? `limit ${String(detail.project_selector.limit)}` : "",
              ].filter(Boolean).join(" | ") || "Default active-project selector"}
            </div>
          </div>
        </div>
      </section>
      <section>
        <h3>Role Flow</h3>
        <div className="list-stack">
          {detail.roles.map((role, index) => (
            <div key={role.id} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{index + 1}. {role.id}</div>
                <div className="list-item-sub">{role.goal}</div>
                <div className="list-item-sub">
                  {[
                    `skills ${(role.skills ?? []).join(", ") || "none"}`,
                    `toolsets ${(role.toolsets ?? []).join(", ") || "none"}`,
                    `${role.engine ?? "native"}/${role.runner_kind ?? "chat"}`,
                  ].join(" | ")}
                </div>
              </div>
              <StatusBadge value={role.write_capable ? "governed" : "review"} />
            </div>
          ))}
        </div>
      </section>
      <section>
        <h3>Generated Artifacts</h3>
        <div className="list-stack">
          {(dashboard?.artifacts ?? []).map((artifact, index) => (
            <div key={String(artifact.artifact_id ?? artifact.uri ?? index)} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{String(artifact.title ?? artifact.artifact_type ?? "Artifact")}</div>
                <div className="list-item-sub">{String(artifact.uri ?? artifact.path ?? "")}</div>
              </div>
            </div>
          ))}
          {!(dashboard?.artifacts ?? []).length && <div className="empty small">No generated artifacts recorded yet.</div>}
        </div>
      </section>
      <section>
        <h3>Memory Artifacts</h3>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Generated continuity</div>
            <div className="list-item-sub">
              {Object.entries(detail.memory ?? {})
                .filter(([, enabled]) => Boolean(enabled))
                .map(([key]) => key.replace("_", " "))
                .join(" | ") || "No generated artifacts enabled"}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

function RunsTab({
  dashboard,
  continuePending,
  onContinueRun,
}: {
  dashboard?: WorkforceDashboard;
  continuePending: boolean;
  onContinueRun: (runId: string) => void;
}) {
  const runs = dashboard?.runs ?? [];
  return (
    <div className="list-stack">
      {runs.map(run => (
        <div key={run.run_id} className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">{run.title || run.run_id}</div>
            <div className="list-item-sub">
              {[run.run_id, run.dashboard_uri, `${run.role_runs.length} role runs`, run.selected_project_ids.length ? `projects ${run.selected_project_ids.join(", ")}` : ""].filter(Boolean).join(" | ")}
            </div>
            {run.role_runs.length > 0 && (
              <div className="list-item-sub">
                {run.role_runs.map(roleRun => [
                  String(roleRun.role_id ?? "role"),
                  String(roleRun.session_id ?? ""),
                  String(roleRun.status ?? ""),
                ].filter(Boolean).join(" ")).join(" | ")}
              </div>
            )}
          </div>
          <div className="flex-row" style={{ gap: 8, alignItems: "center" }}>
            <StatusBadge value={run.status} />
            {canContinueRun(run) && (
              <button
                className="btn btn-ghost btn-sm"
                disabled={continuePending}
                onClick={() => onContinueRun(run.run_id)}
              >
                Continue run
              </button>
            )}
          </div>
        </div>
      ))}
      {!runs.length && <div className="empty small">No runs recorded for this workforce.</div>}
    </div>
  );
}

function ProposalsTab({
  proposals,
  status,
  kind,
  scope,
  workforces,
  setStatus,
  setKind,
  setScope,
  pending,
  onReview,
  onReject,
}: {
  proposals: WorkforceProposal[];
  status: string;
  kind: string;
  scope: ProposalScope;
  workforces: WorkforceSummary[];
  setStatus: (value: string) => void;
  setKind: (value: string) => void;
  setScope: (value: ProposalScope) => void;
  pending: boolean;
  onReview: (proposalId: string) => void;
  onReject: (proposalId: string) => void;
}) {
  const kinds = Array.from(new Set(proposals.map(row => row.kind))).sort();
  return (
    <div className="detail-stack">
      <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
        <select value={scope} onChange={(event) => setScope(event.target.value)}>
          <option value="selected">Selected workforce</option>
          <option value="all">All workforces</option>
          {workforces.map(row => (
            <option key={row.id} value={row.id}>{row.title}</option>
          ))}
        </select>
        <select value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="all">All statuses</option>
          <option value="proposed">Proposed</option>
          <option value="reviewed">Reviewed</option>
          <option value="rejected">Rejected</option>
        </select>
        <select value={kind} onChange={(event) => setKind(event.target.value)}>
          <option value="all">All kinds</option>
          {kinds.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
      </div>
      <div className="list-stack">
        {proposals.map(row => (
          <ProposalRow key={row.proposal_id} proposal={row} pending={pending} onReview={onReview} onReject={onReject} />
        ))}
        {!proposals.length && <div className="empty small">No proposals match these filters.</div>}
      </div>
    </div>
  );
}

function ProposalRow({
  proposal,
  pending,
  onReview,
  onReject,
}: {
  proposal: WorkforceProposal;
  pending: boolean;
  onReview: (proposalId: string) => void;
  onReject: (proposalId: string) => void;
}) {
  return (
    <div className="list-item">
      <div className="list-item-main">
        <div className="list-item-title">{proposal.title}</div>
        <div className="list-item-sub">
          {[proposal.proposal_id, proposal.kind, proposal.role_id ? `role ${proposal.role_id}` : ""].filter(Boolean).join(" | ")}
        </div>
        {proposal.body && <div className="list-item-sub">{proposal.body}</div>}
      </div>
      <div className="flex-row" style={{ gap: 8, alignItems: "center" }}>
        <StatusBadge value={proposal.status} />
        {proposal.status === "proposed" && (
          <>
            <button className="btn btn-ghost btn-sm" disabled={pending} onClick={() => onReview(proposal.proposal_id)}>Review</button>
            <button className="btn btn-ghost btn-sm" disabled={pending} onClick={() => onReject(proposal.proposal_id)}>Reject</button>
          </>
        )}
      </div>
    </div>
  );
}

function LessonsTab({
  lessons,
  pending,
  onPromote,
}: {
  lessons: WorkforceLesson[];
  pending: boolean;
  onPromote: (lessonId: string) => void;
}) {
  return (
    <div className="list-stack">
      {lessons.map(row => (
        <div key={row.lesson_id} className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">{row.title}</div>
            <div className="list-item-sub">{[row.lesson_id, row.project_id, row.body].filter(Boolean).join(" | ")}</div>
          </div>
          <div className="flex-row" style={{ gap: 8, alignItems: "center" }}>
            <StatusBadge value={row.status} />
            {row.status !== "promoted" && (
              <button className="btn btn-ghost btn-sm" disabled={pending} onClick={() => onPromote(row.lesson_id)}>Promote</button>
            )}
          </div>
        </div>
      ))}
      {!lessons.length && <div className="empty small">No lessons recorded for this workforce.</div>}
    </div>
  );
}

function RunControls({
  selected,
  dashboard,
  projectScope,
  setProjectScope,
  dryRun,
  setDryRun,
  detach,
  setDetach,
  runPending,
  deployPending,
  togglePending,
  continuePending,
  onRun,
  onContinueRun,
  onDeploy,
  onToggleEnabled,
  onClone,
  onEdit,
}: {
  selected?: WorkforceDetail;
  dashboard?: WorkforceDashboard;
  projectScope: string;
  setProjectScope: (value: string) => void;
  dryRun: boolean;
  setDryRun: (value: boolean) => void;
  detach: boolean;
  setDetach: (value: boolean) => void;
  runPending: boolean;
  deployPending: boolean;
  togglePending: boolean;
  continuePending: boolean;
  onRun: () => void;
  onContinueRun: (runId: string) => void;
  onDeploy: () => void;
  onToggleEnabled: () => void;
  onClone: () => void;
  onEdit: () => void;
}) {
  const nextRun = continuableRuns(dashboard)[0];
  return (
    <section className="list-stack">
      <input value={projectScope} onChange={(event) => setProjectScope(event.target.value)} placeholder="Project ids, comma-separated" />
      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input type="checkbox" checked={dryRun} onChange={(event) => setDryRun(event.target.checked)} />
        Dry run
      </label>
      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input type="checkbox" checked={detach} onChange={(event) => setDetach(event.target.checked)} />
        Detach role sessions
      </label>
      <button className="btn btn-primary" disabled={!selected || runPending || selected.enabled === false} onClick={onRun}>Run selected</button>
      <button
        className="btn btn-ghost"
        disabled={!selected || !nextRun || continuePending}
        onClick={() => nextRun && onContinueRun(nextRun.run_id)}
      >
        Continue pending run
      </button>
      <button className="btn btn-ghost" disabled={!selected || deployPending || !selected.schedule} onClick={onDeploy}>Deploy schedule</button>
      <button className="btn btn-ghost" disabled={!selected || togglePending} onClick={onToggleEnabled}>
        {selected?.enabled === false ? "Enable workforce" : "Disable workforce"}
      </button>
      <button className="btn btn-ghost" disabled={!selected} onClick={onClone}>Clone selected</button>
      <button className="btn btn-ghost" disabled={!selected || selected.source_type !== "local_overlay"} onClick={onEdit}>
        Edit overlay
      </button>
      {selected?.source_type === "built_in" && <div className="muted small">Built-in specs are read-only. Clone with New workforce to customize.</div>}
    </section>
  );
}

function ReviewRail({
  proposals,
  proposalPending,
  onReviewProposal,
  onRejectProposal,
}: {
  proposals: WorkforceProposal[];
  proposalPending: boolean;
  onReviewProposal: (proposalId: string) => void;
  onRejectProposal: (proposalId: string) => void;
}) {
  const queue = proposals.filter(row => row.status === "proposed").slice(0, 5);
  return (
    <section>
      <h3 style={{ margin: "8px 0 10px" }}>Review Queue</h3>
      <div className="list-stack">
        {queue.map(row => (
          <ProposalRow
            key={row.proposal_id}
            proposal={row}
            pending={proposalPending}
            onReview={onReviewProposal}
            onReject={onRejectProposal}
          />
        ))}
        {!queue.length && <div className="empty small">No pending workforce proposals.</div>}
      </div>
    </section>
  );
}

function WorkforceBuilder({
  mode,
  step,
  setStep,
  selectedTemplate,
  setSelectedTemplate,
  templates,
  capabilities,
  draft,
  setDraft,
  validation,
  validatePending,
  savePending,
  onValidate,
  onSave,
  onClose,
}: {
  mode: BuilderMode;
  step: number;
  setStep: (value: number) => void;
  selectedTemplate: string;
  setSelectedTemplate: (value: string) => void;
  templates: WorkforceTemplate[];
  capabilities?: WorkforceCapabilities;
  draft: WorkforceAuthoringPayload;
  setDraft: (draft: WorkforceAuthoringPayload) => void;
  validation: WorkforceValidationResult | null;
  validatePending: boolean;
  savePending: boolean;
  onValidate: () => void;
  onSave: () => void;
  onClose: () => void;
}) {
  const steps = mode === "edit"
    ? ["Identity", "Projects", "Roles", "Memory", "Schedule", "Review"]
    : ["Template", "Identity", "Projects", "Roles", "Memory", "Schedule", "Review"];
  const current = steps[step] ?? steps[0];
  return (
    <section className="card" style={{ gridColumn: "1 / -1" }}>
      <div className="card-header">
        <div>
          <h2>{mode === "edit" ? "Edit Workforce" : "Add Workforce"}</h2>
          <div className="muted small">Saved as a local overlay under {capabilities?.overlay_dir ?? "~/.secondbrain/workforces"}.</div>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={onClose}>Close</button>
      </div>
      <div className="card-body" style={{ display: "grid", gap: 16 }}>
        <div className="seg">
          {steps.map((labelText, index) => (
            <button key={labelText} className={step === index ? "active" : ""} onClick={() => setStep(index)}>
              {labelText}
            </button>
          ))}
        </div>
        {current === "Template" && (
          <div className="list-stack">
            {templates.map(template => (
              <button
                key={template.template_id}
                className={`list-item interactive ${selectedTemplate === template.template_id ? "selected" : ""}`}
                onClick={() => setSelectedTemplate(template.template_id)}
              >
                <div className="list-item-main">
                  <div className="list-item-title">{template.title}</div>
                  <div className="list-item-sub">{template.description}</div>
                </div>
                <StatusBadge value={template.source_workforce_id ? "template" : "blank"} />
              </button>
            ))}
          </div>
        )}
        {current === "Identity" && <IdentityStep draft={draft} setDraft={setDraft} readOnlyId={mode === "edit"} />}
        {current === "Projects" && <ProjectsStep draft={draft} setDraft={setDraft} />}
        {current === "Roles" && <RolesStep draft={draft} setDraft={setDraft} capabilities={capabilities} />}
        {current === "Memory" && <MemoryStep draft={draft} setDraft={setDraft} />}
        {current === "Schedule" && <ScheduleStep draft={draft} setDraft={setDraft} />}
        {current === "Review" && (
          <ReviewStep
            draft={draft}
            validation={validation}
            validatePending={validatePending}
            savePending={savePending}
            onValidate={onValidate}
            onSave={onSave}
            saveLabel={mode === "edit" ? "Update workforce" : "Save workforce"}
          />
        )}
        <div className="flex-row" style={{ gap: 8, justifyContent: "space-between" }}>
          <button className="btn btn-ghost btn-sm" disabled={step === 0} onClick={() => setStep(Math.max(0, step - 1))}>Back</button>
          <button className="btn btn-primary btn-sm" disabled={step === steps.length - 1} onClick={() => setStep(Math.min(steps.length - 1, step + 1))}>Next</button>
        </div>
      </div>
    </section>
  );
}

function IdentityStep({
  draft,
  setDraft,
  readOnlyId = false,
}: {
  draft: WorkforceAuthoringPayload;
  setDraft: (draft: WorkforceAuthoringPayload) => void;
  readOnlyId?: boolean;
}) {
  return (
    <div className="form-grid" style={{ padding: 0 }}>
      <label className="form-field">
        <span className="form-label">Workforce id</span>
        <input
          value={draft.id}
          readOnly={readOnlyId}
          onChange={(event) => setDraft({ ...draft, id: slugify(event.target.value) })}
        />
      </label>
      <label className="form-field">
        <span className="form-label">Title</span>
        <input value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} />
      </label>
      <label className="form-field">
        <span className="form-label">Description</span>
        <textarea value={draft.description ?? ""} onChange={(event) => setDraft({ ...draft, description: event.target.value })} />
      </label>
      <label className="form-field">
        <span className="form-label">Tags</span>
        <input value={(draft.tags ?? []).join(", ")} onChange={(event) => setDraft({ ...draft, tags: splitCsv(event.target.value) })} />
      </label>
    </div>
  );
}

function ProjectsStep({ draft, setDraft }: { draft: WorkforceAuthoringPayload; setDraft: (draft: WorkforceAuthoringPayload) => void }) {
  const selector = draft.project_selector ?? {};
  return (
    <div className="form-grid" style={{ padding: 0 }}>
      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input
          type="checkbox"
          checked={selector.active !== false}
          onChange={(event) => setDraft({ ...draft, project_selector: { ...selector, active: event.target.checked } })}
        />
        Select active projects
      </label>
      <label className="form-field">
        <span className="form-label">Explicit project ids</span>
        <input
          value={(selector.project_ids ?? []).join(", ")}
          onChange={(event) => setDraft({ ...draft, project_selector: { ...selector, project_ids: splitCsv(event.target.value) } })}
        />
      </label>
      <label className="form-field">
        <span className="form-label">Project limit</span>
        <input
          type="number"
          min={1}
          max={200}
          value={Number(selector.limit ?? 10)}
          onChange={(event) => setDraft({ ...draft, project_selector: { ...selector, limit: Number(event.target.value) || 10 } })}
        />
      </label>
    </div>
  );
}

function RolesStep({
  draft,
  setDraft,
  capabilities,
}: {
  draft: WorkforceAuthoringPayload;
  setDraft: (draft: WorkforceAuthoringPayload) => void;
  capabilities?: WorkforceCapabilities;
}) {
  const toolsets = capabilities?.toolsets ?? ["projects", "workflow"];
  const skills = capabilities?.workflow_skills ?? [];
  function updateRole(index: number, patch: Partial<WorkforceRoleSummary>) {
    const roles = [...draft.roles];
    roles[index] = reviewFirstRole({ ...roles[index], ...patch });
    setDraft({ ...draft, roles });
  }
  function addRole() {
    setDraft({
      ...draft,
      roles: [
        ...draft.roles,
        reviewFirstRole({
          id: `reviewer_${draft.roles.length + 1}`,
          goal: "Review selected context and propose safe next actions.",
          skills: ["workflow/open-loops"],
          toolsets: ["projects", "workflow"],
          runtime_budget_minutes: 20,
        }),
      ],
    });
  }
  function duplicateRole(index: number) {
    const existing = new Set(draft.roles.map(role => role.id));
    const source = draft.roles[index] ?? draft.roles[0];
    const roles = [...draft.roles];
    roles.splice(index + 1, 0, reviewFirstRole({
      ...source,
      id: uniqueSlug(`${source.id || "role"}_copy`, existing),
    }));
    setDraft({ ...draft, roles });
  }
  function removeRole(index: number) {
    if (draft.roles.length <= 1) return;
    setDraft({ ...draft, roles: draft.roles.filter((_, roleIndex) => roleIndex !== index) });
  }
  return (
    <div className="detail-stack">
      {draft.roles.map((role, index) => (
        <div key={`${role.id}-${index}`} className="list-item" style={{ alignItems: "stretch" }}>
          <div className="list-item-main" style={{ display: "grid", gap: 10 }}>
            <div className="flex-row" style={{ gap: 8 }}>
              <input value={role.id} onChange={(event) => updateRole(index, { id: slugify(event.target.value) })} />
              <input
                type="number"
                min={1}
                max={1440}
                value={Number(role.runtime_budget_minutes ?? 20)}
                onChange={(event) => updateRole(index, { runtime_budget_minutes: Number(event.target.value) || 20 })}
                aria-label={`${role.id} runtime budget`}
              />
            </div>
            <textarea value={role.goal ?? ""} onChange={(event) => updateRole(index, { goal: event.target.value })} />
            <label className="form-field">
              <span className="form-label">Skills</span>
              <select
                multiple
                value={role.skills ?? []}
                onChange={(event) => updateRole(index, { skills: selectedOptions(event.currentTarget) })}
              >
                {skills.map(skill => <option key={skill.ref} value={skill.ref}>{skill.ref}</option>)}
              </select>
            </label>
            <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
              {toolsets.map(toolset => (
                <label key={toolset} style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <input
                    type="checkbox"
                    checked={(role.toolsets ?? []).includes(toolset)}
                    onChange={(event) => {
                      const current = new Set(role.toolsets ?? []);
                      if (event.target.checked) current.add(toolset);
                      else current.delete(toolset);
                      updateRole(index, { toolsets: Array.from(current).sort() });
                    }}
                  />
                  {toolset}
                </label>
              ))}
            </div>
            <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => duplicateRole(index)}>Duplicate role</button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={draft.roles.length <= 1}
                onClick={() => removeRole(index)}
              >
                Remove role
              </button>
            </div>
          </div>
        </div>
      ))}
      <button className="btn btn-ghost btn-sm" onClick={addRole}>Add role</button>
    </div>
  );
}

function MemoryStep({ draft, setDraft }: { draft: WorkforceAuthoringPayload; setDraft: (draft: WorkforceAuthoringPayload) => void }) {
  const memory = normalizeMemory(draft.memory);
  function toggleMemory(key: string, checked: boolean) {
    setDraft({ ...draft, memory: { ...memory, [key]: checked } });
  }
  return (
    <div className="form-grid" style={{ padding: 0 }}>
      {MEMORY_OPTIONS.map(option => (
        <label key={option.key} style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <input
            type="checkbox"
            checked={Boolean(memory[option.key])}
            onChange={(event) => toggleMemory(option.key, event.target.checked)}
          />
          {option.label}
        </label>
      ))}
    </div>
  );
}

function ScheduleStep({ draft, setDraft }: { draft: WorkforceAuthoringPayload; setDraft: (draft: WorkforceAuthoringPayload) => void }) {
  const scheduled = Boolean(draft.schedule);
  const presetValue = scheduled && SCHEDULE_PRESETS.some(preset => preset.value === draft.schedule)
    ? draft.schedule ?? ""
    : scheduled
      ? "__custom__"
      : "";
  return (
    <div className="form-grid" style={{ padding: 0 }}>
      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input
          type="checkbox"
          checked={scheduled}
          onChange={(event) => setDraft({ ...draft, schedule: event.target.checked ? "cron:0 9 * * 1-5" : null })}
        />
        Deployable schedule
      </label>
      <label className="form-field">
        <span className="form-label">Schedule preset</span>
        <select
          value={presetValue}
          onChange={(event) => {
            const value = event.target.value;
            setDraft({ ...draft, schedule: value === "" ? null : value === "__custom__" ? draft.schedule ?? "" : value });
          }}
        >
          {SCHEDULE_PRESETS.map(preset => <option key={preset.label} value={preset.value}>{preset.label}</option>)}
          {presetValue === "__custom__" && <option value="__custom__">Custom</option>}
        </select>
      </label>
      <input
        value={draft.schedule ?? ""}
        disabled={!scheduled}
        onChange={(event) => setDraft({ ...draft, schedule: event.target.value })}
        placeholder="cron:0 9 * * 1-5 or interval:86400"
      />
      <div className="muted small">Schedules only create recurring local session automations. They do not apply proposals.</div>
    </div>
  );
}

function ReviewStep({
  draft,
  validation,
  validatePending,
  savePending,
  onValidate,
  onSave,
  saveLabel = "Save workforce",
}: {
  draft: WorkforceAuthoringPayload;
  validation: WorkforceValidationResult | null;
  validatePending: boolean;
  savePending: boolean;
  onValidate: () => void;
  onSave: () => void;
  saveLabel?: string;
}) {
  const saveDisabled = savePending || validatePending || validation?.valid === false;
  return (
    <div className="detail-stack">
      <div className="flex-row" style={{ gap: 8 }}>
        <button className="btn btn-ghost btn-sm" onClick={onValidate} disabled={validatePending}>
          {validatePending ? "Validating" : "Validate spec"}
        </button>
        {validation?.yaml && (
          <button
            className="btn btn-ghost btn-sm"
            onClick={() => void navigator.clipboard?.writeText(validation.yaml)}
          >
            Copy YAML
          </button>
        )}
        <button className="btn btn-primary btn-sm" onClick={onSave} disabled={saveDisabled}>
          {savePending ? "Saving" : saveLabel}
        </button>
        {validation && <StatusBadge value={validation.valid ? "valid" : "invalid"} />}
      </div>
      {validation?.errors?.length ? (
        <div className="list-stack">
          {validation.errors.map(error => <div key={error} className="empty small">{error}</div>)}
        </div>
      ) : null}
      <pre className="json-block" style={{ margin: 0 }}>{validation?.yaml || JSON.stringify(draft, null, 2)}</pre>
    </div>
  );
}

function filterWorkforces(
  rows: WorkforceSummary[],
  filters: { search: string; tagFilter: string; sourceFilter: string; scheduleFilter: string },
) {
  const q = filters.search.trim().toLowerCase();
  return rows.filter(row => {
    if (q && !`${row.id} ${row.title} ${row.description ?? ""}`.toLowerCase().includes(q)) return false;
    if (filters.tagFilter !== "all" && !row.tags.includes(filters.tagFilter)) return false;
    if (filters.sourceFilter !== "all" && row.source_type !== filters.sourceFilter) return false;
    if (filters.scheduleFilter === "scheduled" && !row.schedule) return false;
    if (filters.scheduleFilter === "manual" && row.schedule) return false;
    return true;
  });
}

function allTags(rows: WorkforceSummary[]) {
  return Array.from(new Set(rows.flatMap(row => row.tags))).sort();
}

function splitCsv(value: string) {
  return value.split(",").map(item => item.trim()).filter(Boolean);
}

function canContinueRun(run: WorkforceRunRecord) {
  if (run.status !== "running") return false;
  const metadata = run.metadata ?? {};
  const pending = metadata.pending_role_ids;
  const waiting = metadata.waiting_role_ids;
  return (
    (Array.isArray(pending) && pending.length > 0)
    || (Array.isArray(waiting) && waiting.length > 0)
    || String(metadata.dependency_mode ?? "").startsWith("detached")
  );
}

function continuableRuns(dashboard?: WorkforceDashboard) {
  return (dashboard?.runs ?? []).filter(canContinueRun);
}

function selectedOptions(select: HTMLSelectElement) {
  return Array.from(select.selectedOptions).map(option => option.value);
}

function normalizeTab(value: string | null): WorkforceTab {
  return TABS.includes(value as WorkforceTab) ? value as WorkforceTab : "overview";
}

function label(value: WorkforceTab) {
  return value[0].toUpperCase() + value.slice(1);
}

function slugify(value: string) {
  return value.toLowerCase().replace(/[^a-z0-9_.-]+/g, "_").replace(/^_+|_+$/g, "");
}

function uniqueSlug(base: string, existing: Set<string>) {
  const cleanBase = slugify(base) || "role";
  let candidate = cleanBase;
  let index = 2;
  while (existing.has(candidate)) {
    candidate = `${cleanBase}_${index}`;
    index += 1;
  }
  return candidate;
}

function cloneTemplateSpec(template: WorkforceTemplate): WorkforceAuthoringPayload {
  const copy = JSON.parse(JSON.stringify(template.spec)) as WorkforceAuthoringPayload;
  return {
    ...DEFAULT_DRAFT,
    ...copy,
    id: slugify(copy.id || DEFAULT_DRAFT.id),
    provider_policy: { primary: "local", fallbacks: [] },
    roles: (copy.roles?.length ? copy.roles : DEFAULT_DRAFT.roles).map(reviewFirstRole),
  };
}

function workforceDetailToPayload(detail: WorkforceDetail): WorkforceAuthoringPayload {
  return {
    id: detail.id,
    version: detail.version,
    title: detail.title,
    description: detail.description,
    tags: detail.tags ?? [],
    project_selector: normalizeProjectSelector(detail.project_selector),
    schedule: detail.schedule ?? null,
    memory: normalizeMemory(detail.memory),
    provider_policy: { primary: "local", fallbacks: [] },
    roles: detail.roles.map(reviewFirstRole),
    metadata: detail.metadata,
    spec_version: detail.spec_version,
  };
}

function cloneWorkforceDetail(detail: WorkforceDetail): WorkforceAuthoringPayload {
  const payload = workforceDetailToPayload(detail);
  const cloneId = detail.source_type === "built_in" ? `my_${detail.id}` : `${detail.id}_copy`;
  return {
    ...payload,
    id: slugify(cloneId),
    title: payload.title.startsWith("My ") ? `${payload.title} Copy` : `My ${payload.title}`,
    tags: Array.from(new Set([...(payload.tags ?? []), "local"])),
    schedule: null,
  };
}

function normalizeProjectSelector(value: Record<string, unknown> | undefined): WorkforceAuthoringPayload["project_selector"] {
  const projectIds = Array.isArray(value?.project_ids)
    ? value.project_ids.map(item => String(item)).filter(Boolean)
    : [];
  return {
    project_ids: projectIds,
    active: value?.active === false ? false : true,
    limit: typeof value?.limit === "number" ? value.limit : 20,
  };
}

function normalizeMemory(value: Record<string, unknown> | undefined): Record<string, boolean> {
  return {
    evergreen: value?.evergreen !== false,
    task_registry: value?.task_registry !== false,
    flow: value?.flow !== false,
    lessons: value?.lessons !== false,
  };
}

function reviewFirstRole(role: WorkforceRoleSummary): WorkforceRoleSummary {
  return {
    ...role,
    provider: "local",
    permission_mode: "ask",
    approval_mode: "ask",
    write_capable: false,
    engine: "native",
    runner_kind: role.runner_kind === "agentic" ? "agentic" : "chat",
    runtime_budget_minutes: role.runtime_budget_minutes ?? 20,
  };
}

function invalidateWorkforces(queryClient: ReturnType<typeof useQueryClient>, selectedId: string) {
  queryClient.invalidateQueries({ queryKey: ["workforces"] });
  queryClient.invalidateQueries({ queryKey: ["workforce", selectedId] });
  queryClient.invalidateQueries({ queryKey: ["workforces-dashboard", selectedId] });
  queryClient.invalidateQueries({ queryKey: ["workforces-proposals"] });
  queryClient.invalidateQueries({ queryKey: ["home-summary"] });
}

function errorValidation(error: unknown): WorkforceValidationResult {
  if (error instanceof ApiError) {
    try {
      const body = JSON.parse(error.body) as { detail?: WorkforceValidationResult | string };
      if (body.detail && typeof body.detail === "object") {
        return { ...body.detail, valid: false };
      }
      return { valid: false, errors: [String(body.detail || error.message)], yaml: "" };
    } catch {
      return { valid: false, errors: [error.message], yaml: "" };
    }
  }
  return { valid: false, errors: [String(error)], yaml: "" };
}

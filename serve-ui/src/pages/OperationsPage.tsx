import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { StatusBadge } from "../components/StatusBadge";
import { useToast } from "../components/Toast";
import { LiveOperationsPanel } from "../components/LiveOperationsPanel";
import type {
  WorkforceDashboard,
  WorkforceDetail,
  WorkforceLesson,
  WorkforceProposal,
  WorkforceRunRecord,
} from "../types";

type OperationMode =
  | "live"
  | "backgroundSessions"
  | "sessionAutomations"
  | "workflowAutomations"
  | "workforces"
  | "automations"
  | "integrations";

export default function OperationsPage() {
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const [params, setParams] = useSearchParams();
  const [mode, setMode] = useState<OperationMode>("live");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newPrompt, setNewPrompt] = useState("");
  const [newSchedule, setNewSchedule] = useState("interval:3600");
  const [newPriority, setNewPriority] = useState<"low" | "medium" | "high" | "critical">("medium");
  const [startPaused, setStartPaused] = useState(false);
  const [newEngine, setNewEngine] = useState<"native" | "claude" | "codex">("native");
  const [newRunnerKind, setNewRunnerKind] = useState<"chat" | "agentic" | "bridge">("chat");
  const [newTaskTitle, setNewTaskTitle] = useState("");
  const [newWorkflowId, setNewWorkflowId] = useState("");
  const [newBackgroundTitle, setNewBackgroundTitle] = useState("");
  const [newBackgroundGoal, setNewBackgroundGoal] = useState("");
  const [newBackgroundCwd, setNewBackgroundCwd] = useState("");
  const [newBackgroundMaxRetries, setNewBackgroundMaxRetries] = useState(0);
  const [newBackgroundExpiresAt, setNewBackgroundExpiresAt] = useState("");
  const [backgroundDetach, setBackgroundDetach] = useState(true);
  const [workforceProjectId, setWorkforceProjectId] = useState("");
  const [workforceDryRun, setWorkforceDryRun] = useState(true);
  const [workforceDetach, setWorkforceDetach] = useState(false);

  const backgroundSessionsQ = useQuery({
    queryKey: ["background-sessions"],
    queryFn: api.backgroundSessions,
    refetchInterval: 5000,
  });
  const sessionAutomationsQ = useQuery({ queryKey: ["session-automations"], queryFn: api.sessionAutomations });
  const workflowAutomationsQ = useQuery({ queryKey: ["workflow-automations"], queryFn: api.workflowAutomations });
  const workforcesQ = useQuery({ queryKey: ["workforces"], queryFn: api.workforces });
  const workforceDashboardQ = useQuery({
    queryKey: ["workforces-dashboard", selectedId],
    queryFn: () => api.workforceDashboard(mode === "workforces" ? selectedId : null),
    enabled: mode === "workforces",
    refetchInterval: mode === "workforces" ? 8000 : false,
  });
  const automationsQ = useQuery({ queryKey: ["automations"], queryFn: api.automations });
  const integrationsQ = useQuery({ queryKey: ["integrations"], queryFn: api.integrations });
  const requestedMode = params.get("mode")?.trim() ?? "";
  const requestedId = params.get("id")?.trim() ?? "";

  const rows =
    mode === "backgroundSessions"
      ? backgroundSessionsQ.data?.sessions ?? []
      : mode === "sessionAutomations"
        ? sessionAutomationsQ.data?.automations ?? []
        : mode === "workflowAutomations"
          ? workflowAutomationsQ.data?.automations ?? []
          : mode === "workforces"
            ? workforcesQ.data?.workforces ?? []
            : mode === "automations"
              ? automationsQ.data?.automations ?? []
              : integrationsQ.data?.integrations ?? [];

  useEffect(() => {
    const nextMode = isOperationMode(requestedMode) ? requestedMode : "live";
    if (mode !== nextMode) setMode(nextMode);
    const nextSelectedId = requestedId || null;
    if (selectedId !== nextSelectedId) setSelectedId(nextSelectedId);
  }, [mode, requestedId, requestedMode, selectedId]);

  function updateRoute(nextMode: OperationMode, nextId?: string | null) {
    const nextParams = new URLSearchParams(params);
    nextParams.set("mode", nextMode);
    const normalizedId = nextId?.trim();
    if (normalizedId) nextParams.set("id", normalizedId);
    else nextParams.delete("id");
    setParams(nextParams, { replace: true });
  }

  const detailQ = useQuery({
    queryKey: [mode, "detail", selectedId],
    queryFn: () => {
      if (mode === "backgroundSessions") return api.backgroundSession(selectedId!);
      if (mode === "sessionAutomations") return api.sessionAutomation(selectedId!);
      if (mode === "workflowAutomations") return api.workflowAutomation(selectedId!);
      if (mode === "workforces") return api.workforce(selectedId!);
      if (mode === "automations") return api.automation(selectedId!);
      return api.integration(selectedId!);
    },
    enabled: Boolean(selectedId),
    refetchInterval: mode === "backgroundSessions" ? 4000 : false,
  });

  const runMut = useMutation({
    mutationFn: () => {
      if (mode === "sessionAutomations") return api.sessionAutomationRun(selectedId!);
      if (mode === "workflowAutomations") return api.workflowAutomationRun(selectedId!);
      if (mode === "workforces") {
        return api.workforceRun(selectedId!, {
          project_ids: selectedWorkforceProjectIds(workforceProjectId),
          dry_run: workforceDryRun,
          detach: workforceDetach,
        });
      }
      if (mode === "automations") return api.automationRun(selectedId!);
      return api.integrationSync(selectedId!);
    },
    onSuccess: () => {
      addToast(
        mode === "integrations"
          ? "Sync started"
          : mode === "workforces"
            ? "Workforce run started"
            : "Automation triggered",
        "success",
      );
      invalidateMode(mode, selectedId, queryClient);
      queryClient.invalidateQueries({ queryKey: ["workforces-dashboard"] });
      queryClient.invalidateQueries({ queryKey: ["home-summary"] });
    },
    onError: () => addToast("Action failed", "error"),
  });

  const pauseMut = useMutation({
    mutationFn: () => {
      if (mode === "backgroundSessions") return api.pauseBackgroundSession(selectedId!);
      if (mode === "sessionAutomations") return api.sessionAutomationPause(selectedId!);
      return mode === "workflowAutomations"
        ? api.workflowAutomationPause(selectedId!)
        : api.automationPause(selectedId!);
    },
    onSuccess: () => {
      addToast("Paused", "info");
      invalidateMode(mode, selectedId, queryClient);
    },
  });

  const resumeMut = useMutation({
    mutationFn: () => {
      if (mode === "backgroundSessions") return api.resumeBackgroundSession(selectedId!, { detach: true });
      if (mode === "sessionAutomations") return api.sessionAutomationResume(selectedId!);
      return mode === "workflowAutomations"
        ? api.workflowAutomationResume(selectedId!)
        : api.automationResume(selectedId!);
    },
    onSuccess: (payload) => {
      addToast(mode === "backgroundSessions" ? "Background session resumed" : "Resumed", "success");
      if (
        mode === "backgroundSessions"
        && payload
        && typeof payload === "object"
        && "session" in payload
        && payload.session
        && typeof payload.session === "object"
      ) {
        const sessionId = String((payload.session as Record<string, unknown>).session_id ?? selectedId ?? "");
        if (sessionId) {
          updateRoute("backgroundSessions", sessionId);
        }
      }
      invalidateMode(mode, selectedId, queryClient);
    },
  });

  const cancelBackgroundMut = useMutation({
    mutationFn: () => api.cancelBackgroundSession(selectedId!),
    onSuccess: () => {
      addToast("Background session cancelled", "info");
      invalidateMode("backgroundSessions", selectedId, queryClient);
    },
    onError: () => addToast("Cancel failed", "error"),
  });

  const branchBackgroundMut = useMutation({
    mutationFn: (payload: { from_event_id?: number; resume_cursor?: string }) =>
      api.resumeBackgroundSession(selectedId!, { detach: true, ...payload }),
    onSuccess: (payload) => {
      const nextSessionId = String(payload.session.session_id ?? "");
      addToast(payload.branched ? "Background branch launched" : "Background session launched", "success");
      invalidateMode("backgroundSessions", selectedId, queryClient);
      if (nextSessionId) {
        updateRoute("backgroundSessions", nextSessionId);
      }
    },
    onError: () => addToast("Branch failed", "error"),
  });

  const testMut = useMutation({
    mutationFn: () => api.integrationTest(selectedId!),
    onSuccess: () => addToast("Test sent", "info"),
  });

  const createBackgroundSessionMut = useMutation({
    mutationFn: () =>
      api.backgroundSessionStart({
        goal: newBackgroundGoal,
        title: newBackgroundTitle,
        cwd: newBackgroundCwd || null,
        engine: newEngine,
        runner_kind: newEngine === "native" ? newRunnerKind : "bridge",
        detach: backgroundDetach,
        max_retries: newBackgroundMaxRetries,
        expires_at: newBackgroundExpiresAt.trim() || null,
      }),
    onSuccess: (payload) => {
      resetBackgroundForm();
      addToast("Background session started", "success");
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
      queryClient.invalidateQueries({ queryKey: ["home-summary"] });
      const sessionId = String(payload.session.session_id ?? "");
      if (sessionId) updateRoute("backgroundSessions", sessionId);
    },
    onError: () => addToast("Launch failed", "error"),
  });

  const createWorkflowAutomationMut = useMutation({
    mutationFn: () =>
      api.workflowAutomationCreate({
        name: newName,
        prompt: newPrompt,
        schedule: newSchedule,
        status: startPaused ? "paused" : "active",
        task_priority: newPriority,
      }),
    onSuccess: (payload) => {
      resetCreateForm();
      addToast("Workflow automation created", "success");
      queryClient.invalidateQueries({ queryKey: ["workflow-automations"] });
      const automationId = String((payload as Record<string, unknown>).automation_id ?? "");
      if (automationId) updateRoute("workflowAutomations", automationId);
    },
    onError: () => addToast("Create failed", "error"),
  });

  const createSessionAutomationMut = useMutation({
    mutationFn: () =>
      api.sessionAutomationCreate({
        name: newName,
        prompt: newPrompt,
        schedule: newSchedule,
        status: startPaused ? "paused" : "active",
        engine: newEngine,
        runner_kind: newEngine === "native" ? newRunnerKind : "bridge",
        task_title: newTaskTitle || null,
        task_priority: newPriority,
        workflow_id: newWorkflowId || null,
        workflow_inputs: {},
      }),
    onSuccess: (payload) => {
      resetCreateForm();
      addToast("Session automation created", "success");
      queryClient.invalidateQueries({ queryKey: ["session-automations"] });
      const automationId = String((payload as Record<string, unknown>).automation_id ?? "");
      if (automationId) updateRoute("sessionAutomations", automationId);
    },
    onError: () => addToast("Create failed", "error"),
  });

  const runDueMut = useMutation({
    mutationFn: () =>
      mode === "sessionAutomations" ? api.sessionAutomationsRunDue() : api.workflowAutomationsRunDue(),
    onSuccess: (payload) => {
      const count = Number((payload as Record<string, unknown>).count ?? 0);
      const label = mode === "sessionAutomations" ? "session" : "workflow";
      addToast(
        count > 0
          ? `Ran ${count} due ${label} automation${count === 1 ? "" : "s"}`
          : `No due ${label} automations`,
        count > 0 ? "success" : "info",
      );
      invalidateMode(mode, selectedId, queryClient);
      queryClient.invalidateQueries({ queryKey: ["home-summary"] });
    },
    onError: () => addToast("Run due failed", "error"),
  });

  const deployWorkforceMut = useMutation({
    mutationFn: () => api.workforceDeploy(selectedId!),
    onSuccess: () => {
      addToast("Workforce automation deployed", "success");
      queryClient.invalidateQueries({ queryKey: ["session-automations"] });
      invalidateMode("workforces", selectedId, queryClient);
    },
    onError: () => addToast("Deploy failed", "error"),
  });

  const continueWorkforceMut = useMutation({
    mutationFn: (runId: string) => api.workforceContinue(runId, { detach: workforceDetach }),
    onSuccess: () => {
      addToast("Workforce run continued", "success");
      queryClient.invalidateQueries({ queryKey: ["workforces-dashboard"] });
      invalidateMode("workforces", selectedId, queryClient);
    },
    onError: () => addToast("Continue failed", "error"),
  });

  const promoteLessonMut = useMutation({
    mutationFn: (lessonId: string) => api.workforcePromoteLesson(lessonId),
    onSuccess: () => {
      addToast("Lesson promoted", "success");
      queryClient.invalidateQueries({ queryKey: ["workforces-dashboard"] });
      queryClient.invalidateQueries({ queryKey: ["workforces-lessons"] });
    },
    onError: () => addToast("Promote failed", "error"),
  });

  const reviewProposalMut = useMutation({
    mutationFn: (proposalId: string) => api.workforceReviewProposal(proposalId),
    onSuccess: () => {
      addToast("Proposal reviewed", "success");
      queryClient.invalidateQueries({ queryKey: ["workforces-dashboard"] });
    },
    onError: () => addToast("Review failed", "error"),
  });

  const rejectProposalMut = useMutation({
    mutationFn: (proposalId: string) => api.workforceRejectProposal(proposalId),
    onSuccess: () => {
      addToast("Proposal rejected", "info");
      queryClient.invalidateQueries({ queryKey: ["workforces-dashboard"] });
    },
    onError: () => addToast("Reject failed", "error"),
  });

  const deleteMut = useMutation({
    mutationFn: () =>
      mode === "sessionAutomations"
        ? api.sessionAutomationDelete(selectedId!)
        : api.workflowAutomationDelete(selectedId!),
    onSuccess: () => {
      addToast("Deleted", "info");
      updateRoute(mode, null);
      invalidateMode(mode, selectedId, queryClient);
    },
    onError: () => addToast("Delete failed", "error"),
  });

  function resetCreateForm() {
    setNewName("");
    setNewPrompt("");
    setNewSchedule("interval:3600");
    setNewPriority("medium");
    setStartPaused(false);
    setNewEngine("native");
    setNewRunnerKind("chat");
    setNewTaskTitle("");
    setNewWorkflowId("");
  }

  function resetBackgroundForm() {
    setNewBackgroundTitle("");
    setNewBackgroundGoal("");
    setNewBackgroundCwd("");
    setNewBackgroundMaxRetries(0);
    setNewBackgroundExpiresAt("");
    setBackgroundDetach(true);
    setNewEngine("native");
    setNewRunnerKind("chat");
  }

  return (
    <div className="split-layout">
      <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div className="card-header">
            <h2>Autopilot</h2>
            <div className="seg">
            <button className={mode === "live" ? "active" : ""} onClick={() => updateRoute("live", null)}>
              Live
            </button>
            <button className={mode === "backgroundSessions" ? "active" : ""} onClick={() => updateRoute("backgroundSessions", null)}>
              Background Sessions
            </button>
            <button className={mode === "sessionAutomations" ? "active" : ""} onClick={() => updateRoute("sessionAutomations", null)}>
              Session Automations
            </button>
            <button className={mode === "workflowAutomations" ? "active" : ""} onClick={() => updateRoute("workflowAutomations", null)}>
              Workflow Automations
            </button>
            <button className={mode === "workforces" ? "active" : ""} onClick={() => updateRoute("workforces", null)}>
              Workforces
            </button>
            <button className={mode === "automations" ? "active" : ""} onClick={() => updateRoute("automations", null)}>
              Integration Automations
            </button>
            <button className={mode === "integrations" ? "active" : ""} onClick={() => updateRoute("integrations", null)}>
              Integrations
            </button>
            </div>
        </div>
        <div className="card-body" style={{ flex: 1, overflow: "auto" }}>
          {mode === "live" ? (
            <LiveOperationsPanel />
          ) : mode === "workforces" ? (
            <WorkforceGroupedList
              rows={rows as Array<Record<string, unknown>>}
              selectedId={selectedId}
              onSelect={(id) => updateRoute("workforces", id)}
            />
          ) : (
            <div className="list-stack">
              {rows.map((row, index) => {
                const record = row as Record<string, unknown>;
                const id = rowIdForMode(mode, record, String(index));
                return (
                  <button
                    key={id}
                    className={`list-item interactive ${selectedId === id ? "selected" : ""}`}
                    onClick={() => updateRoute(mode, id)}
                  >
                    <div className="list-item-main">
                      <div className="list-item-title">{titleForMode(mode, record, id)}</div>
                      <div className="list-item-sub">{subtitleForMode(mode, record)}</div>
                    </div>
                    <StatusBadge value={statusForMode(mode, record)} />
                  </button>
                );
              })}
              {!rows.length && (
                <div className="empty">
                  <span className="empty-icon">⚙</span>
                  No {modeLabel(mode).toLowerCase()} available.
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div className="card-header">
          <h2>{mode === "integrations" || mode === "automations" ? "Detail" : "Create and Detail"}</h2>
        </div>
        <div style={{ flex: 1, overflow: "auto" }}>
          {mode === "backgroundSessions" && (
            <CreatePanel
              title="Launch background session"
              description="Start a durable agent run that can be resumed, branched from a checkpoint, and inspected alongside its delegated work."
            >
              <input value={newBackgroundTitle} onChange={(event) => setNewBackgroundTitle(event.target.value)} placeholder="Optional title" />
              <textarea value={newBackgroundGoal} onChange={(event) => setNewBackgroundGoal(event.target.value)} placeholder="Goal" rows={4} />
              <input value={newBackgroundCwd} onChange={(event) => setNewBackgroundCwd(event.target.value)} placeholder="Optional working directory" />
              <div className="flex-row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <select value={newEngine} onChange={(event) => {
                  const next = event.target.value as "native" | "claude" | "codex";
                  setNewEngine(next);
                  if (next !== "native") setNewRunnerKind("bridge");
                }}>
                  <option value="native">native</option>
                  <option value="claude">claude</option>
                  <option value="codex">codex</option>
                </select>
                <select value={newEngine === "native" ? newRunnerKind : "bridge"} onChange={(event) => setNewRunnerKind(event.target.value as "chat" | "agentic" | "bridge")} disabled={newEngine !== "native"}>
                  <option value="chat">chat</option>
                  <option value="agentic">agentic</option>
                  <option value="bridge">bridge</option>
                </select>
                <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <input type="checkbox" checked={backgroundDetach} onChange={(event) => setBackgroundDetach(event.target.checked)} />
                  Detach
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  Retries
                  <input
                    type="number"
                    min={0}
                    max={10}
                    value={newBackgroundMaxRetries}
                    onChange={(event) => setNewBackgroundMaxRetries(Math.max(0, Math.min(10, Math.round(Number(event.target.value) || 0))))}
                    style={{ width: 80 }}
                  />
                </label>
                <input
                  value={newBackgroundExpiresAt}
                  onChange={(event) => setNewBackgroundExpiresAt(event.target.value)}
                  placeholder="Optional expiry ISO-8601"
                />
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() => createBackgroundSessionMut.mutate()}
                  disabled={createBackgroundSessionMut.isPending || !newBackgroundGoal.trim()}
                >
                  Launch session
                </button>
              </div>
            </CreatePanel>
          )}

          {mode === "sessionAutomations" && (
            <CreatePanel
              title="New session automation"
              description="Create a recurring scout agent that launches durable background work, with optional task or workflow context."
              actionLabel="Run due now"
              actionPending={runDueMut.isPending}
              onAction={() => runDueMut.mutate()}
            >
              <input value={newName} onChange={(event) => setNewName(event.target.value)} placeholder="Name" />
              <textarea value={newPrompt} onChange={(event) => setNewPrompt(event.target.value)} placeholder="Prompt" rows={4} />
              <input value={newSchedule} onChange={(event) => setNewSchedule(event.target.value)} placeholder="interval:3600 or cron:0 9 * * 1-5" />
              <div className="flex-row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <select value={newEngine} onChange={(event) => {
                  const next = event.target.value as "native" | "claude" | "codex";
                  setNewEngine(next);
                  if (next !== "native") setNewRunnerKind("bridge");
                }}>
                  <option value="native">native</option>
                  <option value="claude">claude</option>
                  <option value="codex">codex</option>
                </select>
                <select value={newEngine === "native" ? newRunnerKind : "bridge"} onChange={(event) => setNewRunnerKind(event.target.value as "chat" | "agentic" | "bridge")} disabled={newEngine !== "native"}>
                  <option value="chat">chat</option>
                  <option value="agentic">agentic</option>
                  <option value="bridge">bridge</option>
                </select>
                <select value={newPriority} onChange={(event) => setNewPriority(event.target.value as typeof newPriority)}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                  <option value="critical">Critical</option>
                </select>
                <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <input type="checkbox" checked={startPaused} onChange={(event) => setStartPaused(event.target.checked)} />
                  Start paused
                </label>
              </div>
              <input value={newTaskTitle} onChange={(event) => setNewTaskTitle(event.target.value)} placeholder="Optional task title" />
              <input value={newWorkflowId} onChange={(event) => setNewWorkflowId(event.target.value)} placeholder="Optional workflow id" />
              <button
                className="btn btn-primary btn-sm"
                onClick={() => createSessionAutomationMut.mutate()}
                disabled={createSessionAutomationMut.isPending || !newName.trim() || !newPrompt.trim() || !newSchedule.trim()}
              >
                Create
              </button>
            </CreatePanel>
          )}

          {mode === "workflowAutomations" && (
            <CreatePanel
              title="New workflow automation"
              description="Create a recurring local autopilot lane that materializes scheduled tasks."
              actionLabel="Run due now"
              actionPending={runDueMut.isPending}
              onAction={() => runDueMut.mutate()}
            >
              <input value={newName} onChange={(event) => setNewName(event.target.value)} placeholder="Name" />
              <textarea value={newPrompt} onChange={(event) => setNewPrompt(event.target.value)} placeholder="Prompt" rows={4} />
              <input value={newSchedule} onChange={(event) => setNewSchedule(event.target.value)} placeholder="interval:3600 or cron:0 9 * * 1-5" />
              <div className="flex-row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <select value={newPriority} onChange={(event) => setNewPriority(event.target.value as typeof newPriority)}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                  <option value="critical">Critical</option>
                </select>
                <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <input type="checkbox" checked={startPaused} onChange={(event) => setStartPaused(event.target.checked)} />
                  Start paused
                </label>
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() => createWorkflowAutomationMut.mutate()}
                  disabled={createWorkflowAutomationMut.isPending || !newName.trim() || !newPrompt.trim() || !newSchedule.trim()}
                >
                  Create
                </button>
              </div>
            </CreatePanel>
          )}

          {mode === "workforces" && (
            <WorkforceControlPanel
              selectedId={selectedId}
              projectId={workforceProjectId}
              dryRun={workforceDryRun}
              detach={workforceDetach}
              dashboard={workforceDashboardQ.data}
              dashboardLoading={workforceDashboardQ.isLoading}
              runPending={runMut.isPending}
              deployPending={deployWorkforceMut.isPending}
              continuePending={continueWorkforceMut.isPending}
              promotePending={promoteLessonMut.isPending}
              proposalPending={reviewProposalMut.isPending || rejectProposalMut.isPending}
              onProjectIdChange={setWorkforceProjectId}
              onDryRunChange={setWorkforceDryRun}
              onDetachChange={setWorkforceDetach}
              onRun={() => runMut.mutate()}
              onDeploy={() => deployWorkforceMut.mutate()}
              onContinueRun={(runId) => continueWorkforceMut.mutate(runId)}
              onPromoteLesson={(lessonId) => promoteLessonMut.mutate(lessonId)}
              onReviewProposal={(proposalId) => reviewProposalMut.mutate(proposalId)}
              onRejectProposal={(proposalId) => rejectProposalMut.mutate(proposalId)}
            />
          )}

          {detailQ.isLoading && selectedId ? (
            <div className="empty">
              <span className="empty-icon">…</span>
              Loading details…
            </div>
          ) : detailQ.error ? (
            <div className="empty">
              <span className="empty-icon">⚠</span>
              {String((detailQ.error as Error).message || "Failed to load details.")}
            </div>
          ) : mode === "backgroundSessions" && detailQ.data ? (
            <BackgroundSessionDetailView
              detail={detailQ.data as Awaited<ReturnType<typeof api.backgroundSession>>}
              onResume={() => resumeMut.mutate()}
              onPause={() => pauseMut.mutate()}
              onCancel={() => cancelBackgroundMut.mutate()}
              onBranch={(payload) => branchBackgroundMut.mutate(payload)}
              resumePending={resumeMut.isPending}
              pausePending={pauseMut.isPending}
              cancelPending={cancelBackgroundMut.isPending}
              branchPending={branchBackgroundMut.isPending}
            />
          ) : mode === "workforces" && detailQ.data ? (
            <WorkforceDetailView
              detail={(detailQ.data as { workforce: WorkforceDetail }).workforce}
              dashboard={workforceDashboardQ.data}
            />
          ) : detailQ.data ? (
            <>
              <pre className="json-block" style={{ margin: 16 }}>
                {JSON.stringify(detailQ.data, null, 2)}
              </pre>
              <div className="flex-row" style={{ padding: "0 16px 16px", flexWrap: "wrap", gap: 8 }}>
                <button className="btn btn-primary btn-sm" onClick={() => runMut.mutate()} disabled={runMut.isPending}>
                  {mode === "integrations" ? "Sync now" : "Run now"}
                </button>
                {mode !== "integrations" ? (
                  <>
                    <button className="btn btn-ghost btn-sm" onClick={() => pauseMut.mutate()}>Pause</button>
                    <button className="btn btn-ghost btn-sm" onClick={() => resumeMut.mutate()}>Resume</button>
                    {(mode === "sessionAutomations" || mode === "workflowAutomations") && (
                      <button className="btn btn-danger btn-sm" onClick={() => deleteMut.mutate()}>
                        Delete
                      </button>
                    )}
                  </>
                ) : (
                  <button className="btn btn-ghost btn-sm" onClick={() => testMut.mutate()}>Test</button>
                )}
              </div>
            </>
          ) : (
            <div className="empty">
              <span className="empty-icon">⚙</span>
              Select an item to inspect and control it.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function rowIdForMode(mode: OperationMode, record: Record<string, unknown>, fallback: string): string {
  if (mode === "backgroundSessions") return String(record.session_id ?? fallback);
  if (mode === "workforces") return String(record.id ?? fallback);
  return String(record.integration_id ?? record.automation_id ?? fallback);
}

function titleForMode(mode: OperationMode, record: Record<string, unknown>, fallback: string): string {
  if (mode === "backgroundSessions") {
    return String(record.title ?? record.goal ?? record.session_id ?? fallback);
  }
  if (mode === "workforces") return String(record.title ?? record.id ?? fallback);
  return String(record.name ?? record.integration_type ?? fallback);
}

function subtitleForMode(mode: OperationMode, record: Record<string, unknown>): string {
  if (mode === "backgroundSessions") {
    const bits = [
      String(record.engine ?? "").trim(),
      String(record.runner_kind ?? "").trim(),
      String(record.goal ?? "").trim(),
    ].filter(Boolean);
    return bits.join(" · ");
  }
  if (mode === "workforces") {
    const roles = Array.isArray(record.roles) ? record.roles.length : 0;
    return [
      String(record.schedule ?? "").trim(),
      roles ? `${roles} roles` : "",
      String(record.source_path ?? "").trim(),
    ].filter(Boolean).join(" · ");
  }
  return String(record.schedule ?? record.source ?? record.integration_type ?? "");
}

function statusForMode(mode: OperationMode, record: Record<string, unknown>): string {
  if (mode === "backgroundSessions") return String(record.status ?? "unknown");
  if (mode === "workforces") return "ready";
  return String(record.status ?? record.latest_run_status ?? "unknown");
}

function invalidateMode(
  mode: OperationMode,
  selectedId: string | null,
  queryClient: ReturnType<typeof useQueryClient>,
) {
  queryClient.invalidateQueries({ queryKey: [queryKeyForMode(mode)] });
  if (selectedId) {
    queryClient.invalidateQueries({ queryKey: [mode, "detail", selectedId] });
  }
}

function modeLabel(value: OperationMode) {
  if (value === "live") return "Live autopilot";
  if (value === "backgroundSessions") return "Background sessions";
  if (value === "sessionAutomations") return "Session automations";
  if (value === "workflowAutomations") return "Workflow automations";
  if (value === "workforces") return "Workforces";
  if (value === "automations") return "Integration automations";
  return "Integrations";
}

function queryKeyForMode(mode: OperationMode): string {
  if (mode === "backgroundSessions") return "background-sessions";
  if (mode === "sessionAutomations") return "session-automations";
  if (mode === "workflowAutomations") return "workflow-automations";
  if (mode === "workforces") return "workforces";
  if (mode === "automations") return "automations";
  return "integrations";
}

function isOperationMode(value: string): value is OperationMode {
  return value === "live"
    || value === "backgroundSessions"
    || value === "sessionAutomations"
    || value === "workflowAutomations"
    || value === "workforces"
    || value === "automations"
    || value === "integrations";
}

function selectedWorkforceProjectIds(value: string): string[] {
  return value.split(",").map(item => item.trim()).filter(Boolean);
}

function canContinueWorkforceRun(run: WorkforceRunRecord): boolean {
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

function WorkforceGroupedList({
  rows,
  selectedId,
  onSelect,
}: {
  rows: Array<Record<string, unknown>>;
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  if (!rows.length) {
    return (
      <div className="empty">
        <span className="empty-icon">⚙</span>
        No workforces available.
      </div>
    );
  }
  const groups = new Map<string, Array<Record<string, unknown>>>();
  for (const row of rows) {
    const tags = Array.isArray(row.tags) ? row.tags.map(String).filter(Boolean) : [];
    const group = tags.find(tag => tag !== "local") || tags[0] || "general";
    groups.set(group, [...(groups.get(group) ?? []), row]);
  }
  return (
    <div className="list-stack">
      {Array.from(groups.entries()).map(([tag, groupRows]) => (
        <section key={tag} className="list-stack" aria-label={`${tag} workforces`}>
          <div className="list-item-sub" style={{ padding: "4px 6px", textTransform: "uppercase" }}>
            {tag}
          </div>
          {groupRows.map((record, index) => {
            const id = rowIdForMode("workforces", record, String(index));
            return (
              <button
                key={id}
                className={`list-item interactive ${selectedId === id ? "selected" : ""}`}
                onClick={() => onSelect(id)}
              >
                <div className="list-item-main">
                  <div className="list-item-title">{titleForMode("workforces", record, id)}</div>
                  <div className="list-item-sub">{subtitleForMode("workforces", record)}</div>
                </div>
                <StatusBadge value={statusForMode("workforces", record)} />
              </button>
            );
          })}
        </section>
      ))}
    </div>
  );
}

function WorkforceControlPanel({
  selectedId,
  projectId,
  dryRun,
  detach,
  dashboard,
  dashboardLoading,
  runPending,
  deployPending,
  continuePending,
  promotePending,
  proposalPending,
  onProjectIdChange,
  onDryRunChange,
  onDetachChange,
  onRun,
  onDeploy,
  onContinueRun,
  onPromoteLesson,
  onReviewProposal,
  onRejectProposal,
}: {
  selectedId: string | null;
  projectId: string;
  dryRun: boolean;
  detach: boolean;
  dashboard?: WorkforceDashboard;
  dashboardLoading: boolean;
  runPending: boolean;
  deployPending: boolean;
  continuePending: boolean;
  promotePending: boolean;
  proposalPending: boolean;
  onProjectIdChange: (value: string) => void;
  onDryRunChange: (value: boolean) => void;
  onDetachChange: (value: boolean) => void;
  onRun: () => void;
  onDeploy: () => void;
  onContinueRun: (runId: string) => void;
  onPromoteLesson: (lessonId: string) => void;
  onReviewProposal: (proposalId: string) => void;
  onRejectProposal: (proposalId: string) => void;
}) {
  const summary = dashboard?.summary ?? {};
  const lessons = dashboard?.lessons ?? [];
  const runs = dashboard?.runs ?? [];
  const proposals = dashboard?.proposals ?? [];

  return (
    <CreatePanel
      title="Workforce control"
      description="Run, schedule, and review local role-backed AI workforces. External side effects stay disabled in v1."
    >
      <div className="list-stack">
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Dashboard</div>
            <div className="list-item-sub">
              {dashboardLoading
                ? "Loading workforce dashboard"
                : [
                    `${Number(summary.run_count ?? runs.length)} runs`,
                    `${Number(summary.lesson_count ?? lessons.length)} lessons`,
                    `${Number(summary.proposal_count ?? proposals.length)} proposals`,
                    `${Number(summary.pending_lesson_count ?? lessons.filter(row => row.status === "proposed").length)} pending`,
                  ].join(" · ")}
            </div>
          </div>
          <StatusBadge value={selectedId ? "ready" : "select"} />
        </div>
      </div>

      <input
        value={projectId}
        onChange={(event) => onProjectIdChange(event.target.value)}
        placeholder="Optional project id, or comma-separated ids"
      />
      <div className="flex-row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <input type="checkbox" checked={dryRun} onChange={(event) => onDryRunChange(event.target.checked)} />
          Dry run
        </label>
        <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <input type="checkbox" checked={detach} onChange={(event) => onDetachChange(event.target.checked)} />
          Detach role sessions
        </label>
        <button className="btn btn-primary btn-sm" onClick={onRun} disabled={!selectedId || runPending}>
          Run selected
        </button>
        <button className="btn btn-ghost btn-sm" onClick={onDeploy} disabled={!selectedId || deployPending}>
          Deploy schedule
        </button>
      </div>

      <section>
        <h3 style={{ margin: "8px 0 10px" }}>Recent Runs</h3>
        <div className="list-stack">
          {runs.slice(0, 4).map(run => (
            <div key={run.run_id} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{run.title || run.run_id}</div>
                <div className="list-item-sub">
                  {[
                    run.run_id,
                    run.dashboard_uri ? `dashboard ${run.dashboard_uri}` : "",
                    run.selected_project_ids.length ? `${run.selected_project_ids.length} projects` : "",
                  ].filter(Boolean).join(" · ")}
                </div>
              </div>
              <div className="flex-row" style={{ gap: 8, alignItems: "center" }}>
                <StatusBadge value={run.status} />
                {canContinueWorkforceRun(run) ? (
                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={() => onContinueRun(run.run_id)}
                    disabled={continuePending}
                  >
                    Continue run
                  </button>
                ) : null}
              </div>
            </div>
          ))}
          {!runs.length && (
            <div className="empty small">No workforce runs recorded yet.</div>
          )}
        </div>
      </section>

      <section>
        <h3 style={{ margin: "8px 0 10px" }}>Review Proposals</h3>
        <div className="list-stack">
          {proposals.slice(0, 6).map(proposal => (
            <WorkforceProposalRow
              key={proposal.proposal_id}
              proposal={proposal}
              pending={proposalPending}
              onReview={onReviewProposal}
              onReject={onRejectProposal}
            />
          ))}
          {!proposals.length && (
            <div className="empty small">No workforce proposals recorded yet.</div>
          )}
        </div>
      </section>

      <section>
        <h3 style={{ margin: "8px 0 10px" }}>Lesson Proposals</h3>
        <div className="list-stack">
          {lessons.slice(0, 5).map(lesson => (
            <WorkforceLessonRow
              key={lesson.lesson_id}
              lesson={lesson}
              promotePending={promotePending}
              onPromoteLesson={onPromoteLesson}
            />
          ))}
          {!lessons.length && (
            <div className="empty small">No workforce lessons proposed yet.</div>
          )}
        </div>
      </section>
    </CreatePanel>
  );
}

function WorkforceLessonRow({
  lesson,
  promotePending,
  onPromoteLesson,
}: {
  lesson: WorkforceLesson;
  promotePending: boolean;
  onPromoteLesson: (lessonId: string) => void;
}) {
  return (
    <div className="list-item">
      <div className="list-item-main">
        <div className="list-item-title">{lesson.title}</div>
        <div className="list-item-sub">
          {[lesson.lesson_id, lesson.project_id ? `project ${lesson.project_id}` : "", lesson.body].filter(Boolean).join(" · ")}
        </div>
      </div>
      <div className="flex-row" style={{ gap: 8, alignItems: "center" }}>
        <StatusBadge value={lesson.status} />
        {lesson.status !== "promoted" ? (
          <button className="btn btn-ghost btn-sm" onClick={() => onPromoteLesson(lesson.lesson_id)} disabled={promotePending}>
            Promote
          </button>
        ) : null}
      </div>
    </div>
  );
}

function WorkforceProposalRow({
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
          {[
            proposal.proposal_id,
            proposal.kind,
            proposal.role_id ? `role ${proposal.role_id}` : "",
            proposal.target_ref ? `target ${proposal.target_ref}` : "",
          ].filter(Boolean).join(" · ")}
        </div>
      </div>
      <div className="flex-row" style={{ gap: 8, alignItems: "center" }}>
        <StatusBadge value={proposal.status} />
        {proposal.status === "proposed" ? (
          <>
            <button className="btn btn-ghost btn-sm" onClick={() => onReview(proposal.proposal_id)} disabled={pending}>
              Review
            </button>
            <button className="btn btn-ghost btn-sm" onClick={() => onReject(proposal.proposal_id)} disabled={pending}>
              Reject
            </button>
          </>
        ) : null}
      </div>
    </div>
  );
}

function WorkforceDetailView({
  detail,
  dashboard,
}: {
  detail: WorkforceDetail;
  dashboard?: WorkforceDashboard;
}) {
  const roleRunsByRole = new Map<string, Array<Record<string, unknown>>>();
  for (const run of dashboard?.runs ?? []) {
    for (const roleRun of run.role_runs ?? []) {
      const roleId = String(roleRun.role_id ?? "");
      if (!roleId) continue;
      const rows = roleRunsByRole.get(roleId) ?? [];
      rows.push(roleRun);
      roleRunsByRole.set(roleId, rows);
    }
  }

  return (
    <div style={{ padding: 16, display: "grid", gap: 16 }}>
      <div className="list-stack">
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">{detail.title}</div>
            <div className="list-item-sub">
              {[detail.id, `v${detail.version}`, detail.schedule ?? "manual", detail.source_path].filter(Boolean).join(" · ")}
            </div>
          </div>
          <StatusBadge value="ready" />
        </div>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Provider policy</div>
            <div className="list-item-sub">
              {[
                `primary ${String(detail.provider_policy?.primary ?? "local")}`,
                Array.isArray(detail.provider_policy?.fallbacks) && detail.provider_policy.fallbacks.length
                  ? `fallbacks ${detail.provider_policy.fallbacks.join(", ")}`
                  : "no fallbacks configured",
              ].join(" · ")}
            </div>
          </div>
        </div>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Memory artifacts</div>
            <div className="list-item-sub">
              {Object.entries(detail.memory ?? {})
                .filter(([, enabled]) => Boolean(enabled))
                .map(([name]) => name.replace("_", " "))
                .join(" · ") || "No generated memory artifacts enabled."}
            </div>
          </div>
        </div>
      </div>

      <section>
        <h3 style={{ margin: "0 0 10px" }}>Roles</h3>
        <div className="list-stack">
          {detail.roles.map(role => {
            const roleRuns = roleRunsByRole.get(role.id) ?? [];
            return (
              <div key={role.id} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{role.id}</div>
                  <div className="list-item-sub">
                    {[
                      role.goal,
                      `${role.engine ?? "native"}/${role.runner_kind ?? "chat"}`,
                      role.provider ? `provider ${role.provider}` : "",
                      role.write_capable ? "write capable" : "review only",
                      roleRuns.length ? `${roleRuns.length} role runs` : "",
                    ].filter(Boolean).join(" · ")}
                  </div>
                </div>
                <StatusBadge value={role.write_capable ? "governed" : "review"} />
              </div>
            );
          })}
        </div>
      </section>

      <pre className="json-block" style={{ margin: 0 }}>
        {JSON.stringify({ workforce: detail, dashboard }, null, 2)}
      </pre>
    </div>
  );
}

function BackgroundSessionDetailView({
  detail,
  onResume,
  onPause,
  onCancel,
  onBranch,
  resumePending,
  pausePending,
  cancelPending,
  branchPending,
}: {
  detail: Awaited<ReturnType<typeof api.backgroundSession>>;
  onResume: () => void;
  onPause: () => void;
  onCancel: () => void;
  onBranch: (payload: { from_event_id?: number; resume_cursor?: string }) => void;
  resumePending: boolean;
  pausePending: boolean;
  cancelPending: boolean;
  branchPending: boolean;
}) {
  const session = detail.session;
  const checkpoints = detail.checkpoints ?? [];
  const artifacts = detail.artifacts ?? detail.chat?.background_artifacts ?? [];
  const resumePoints = detail.chat?.resume_points ?? [];
  const subagents = detail.chat?.subagents ?? [];

  return (
    <div style={{ padding: 16, display: "grid", gap: 16 }}>
      <div className="list-stack">
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">{String(session.title || session.session_id)}</div>
            <div className="list-item-sub">{String(session.goal || "No goal recorded.")}</div>
          </div>
          <StatusBadge value={String(session.status || "unknown")} />
        </div>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Runtime</div>
            <div className="list-item-sub">
              {[
                String(session.engine || "").trim(),
                String(session.runner_kind || "").trim(),
                String(session.provider || "").trim(),
                String(session.model || "").trim(),
              ].filter(Boolean).join(" · ")}
            </div>
          </div>
        </div>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Workspace and control</div>
            <div className="list-item-sub">
              {[
                session.cwd ? `cwd ${session.cwd}` : "",
                session.workspace_id ? `workspace ${session.workspace_id}` : "",
                session.approval_request_id ? `approval ${session.approval_request_id}` : "",
                `attempts ${session.attempt_count ?? 0}/${session.max_retries ?? 0}`,
                session.expires_at ? `expires ${session.expires_at}` : "",
              ].filter(Boolean).join(" · ") || "No extra workspace or approval metadata."}
            </div>
          </div>
        </div>
        {artifacts.length ? (
          <div className="list-item">
            <div className="list-item-main">
              <div className="list-item-title">Artifacts</div>
              <div className="list-item-sub">
                {artifacts.slice(0, 4).map((artifact) => `${artifact.artifact_type}:${artifact.role || "artifact"}`).join(" · ")}
              </div>
            </div>
          </div>
        ) : null}
        {session.last_error ? (
          <div className="list-item">
            <div className="list-item-main">
              <div className="list-item-title">Last error</div>
              <div className="list-item-sub">{String(session.last_error)}</div>
            </div>
          </div>
        ) : null}
        {session.last_output ? (
          <div className="list-item">
            <div className="list-item-main">
              <div className="list-item-title">Last output</div>
              <div className="list-item-sub">{String(session.last_output)}</div>
            </div>
          </div>
        ) : null}
      </div>

      <div className="flex-row" style={{ flexWrap: "wrap", gap: 8 }}>
        <button className="btn btn-primary btn-sm" onClick={onResume} disabled={resumePending}>
          Resume session
        </button>
        <button className="btn btn-ghost btn-sm" onClick={onPause} disabled={pausePending}>
          Pause session
        </button>
        <button className="btn btn-danger btn-sm" onClick={onCancel} disabled={cancelPending}>
          Cancel session
        </button>
      </div>

      <section>
        <h3 style={{ margin: "0 0 10px" }}>Checkpoints</h3>
        <div className="list-stack">
          {checkpoints.length ? checkpoints.map((checkpoint) => (
            <div key={String(checkpoint.checkpoint_id ?? `${checkpoint.session_id}:${checkpoint.sequence}`)} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{String(checkpoint.summary_text || checkpoint.checkpoint_type)}</div>
                <div className="list-item-sub">
                  {[checkpoint.checkpoint_type, checkpoint.created_at, checkpoint.resume_cursor].filter(Boolean).join(" · ")}
                </div>
              </div>
              <StatusBadge value={String(checkpoint.status || "unknown")} />
            </div>
          )) : (
            <div className="empty">
              <span className="empty-icon">🧭</span>
              No checkpoints recorded yet.
            </div>
          )}
        </div>
      </section>

      <section>
        <h3 style={{ margin: "0 0 10px" }}>Resume Points</h3>
        <div className="list-stack">
          {resumePoints.length ? resumePoints.map((point, index) => (
            <div key={String(point.event_id ?? point.resume_cursor ?? index)} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{String(point.summary_text ?? point.checkpoint_type ?? "Resume point")}</div>
                <div className="list-item-sub">
                  {[
                    String(point.checkpoint_type ?? "").trim(),
                    String(point.status ?? "").trim(),
                    String(point.resume_cursor ?? "").trim(),
                  ].filter(Boolean).join(" · ")}
                </div>
              </div>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => onBranch({
                  from_event_id: typeof point.event_id === "number" ? point.event_id : undefined,
                  resume_cursor: typeof point.resume_cursor === "string" ? point.resume_cursor : undefined,
                })}
                disabled={branchPending}
              >
                Branch from this point
              </button>
            </div>
          )) : (
            <div className="empty">
              <span className="empty-icon">↺</span>
              No resume points available.
            </div>
          )}
        </div>
      </section>

      <section>
        <h3 style={{ margin: "0 0 10px" }}>Delegated Work</h3>
        <div className="list-stack">
          {subagents.length ? subagents.map((subagent, index) => (
            <div key={String(subagent.agent_id ?? subagent.run_id ?? index)} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">{String(subagent.agent_id ?? subagent.run_id ?? "subagent")}</div>
                <div className="list-item-sub">
                  {[
                    String(subagent.status ?? "").trim(),
                    String(subagent.agent_type ?? "").trim(),
                    String(subagent.summary ?? subagent.last_message ?? "").trim(),
                  ].filter(Boolean).join(" · ")}
                </div>
              </div>
              <StatusBadge value={String(subagent.status ?? "unknown")} />
            </div>
          )) : (
            <div className="empty">
              <span className="empty-icon">⋯</span>
              No delegated work recorded for this session.
            </div>
          )}
        </div>
      </section>

      <pre className="json-block" style={{ margin: 0 }}>
        {JSON.stringify(detail, null, 2)}
      </pre>
    </div>
  );
}

function CreatePanel({
  title,
  description,
  actionLabel,
  actionPending = false,
  onAction,
  children,
}: {
  title: string;
  description: string;
  actionLabel?: string;
  actionPending?: boolean;
  onAction?: () => void;
  children: ReactNode;
}) {
  return (
    <div style={{ padding: 16, display: "grid", gap: 10 }}>
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{title}</div>
          <div className="list-item-sub">{description}</div>
        </div>
        {actionLabel && onAction ? (
          <button className="btn btn-ghost btn-sm" onClick={onAction} disabled={actionPending}>
            {actionLabel}
          </button>
        ) : null}
      </div>
      {children}
    </div>
  );
}

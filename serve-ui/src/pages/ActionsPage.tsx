import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { StatusBadge } from "../components/StatusBadge";
import { useToast } from "../components/Toast";
import { useWsEvents } from "../lib/ws-provider";

type ActionTab = "approvals" | "runs" | "automations" | "integrations";
type ExtendedActionTab = ActionTab | "workflowAutomations";

function rowIdForTab(tab: ExtendedActionTab, record: Record<string, unknown>, fallback: string) {
  if (tab === "runs") {
    return String(record.trace_id ?? record.run_id ?? fallback);
  }
  return String(
    record.request_id
    ?? record.automation_id
    ?? record.integration_id
    ?? record.run_id
    ?? record.trace_id
    ?? fallback,
  );
}

export default function ActionsPage() {
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<ExtendedActionTab>("approvals");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const { addToast } = useToast();

  const approvalsQ = useQuery({ queryKey: ["approvals"], queryFn: () => api.approvals("pending") });
  const runsQ = useQuery({ queryKey: ["runs"], queryFn: api.runs });
  const workflowAutomationsQ = useQuery({ queryKey: ["workflow-automations"], queryFn: api.workflowAutomations });
  const automationsQ = useQuery({ queryKey: ["automations"], queryFn: api.automations });
  const integrationsQ = useQuery({ queryKey: ["integrations"], queryFn: api.integrations });

  // Realtime: approvals + runs + decisions push-drive these queries.
  useWsEvents({
    types: [
      "approval.created",
      "approval.resolved",
      "decision.emitted",
      "session.completed",
      "session.failed",
    ],
    onEvent: (event) => {
      if (event.event_type.startsWith("approval.")) {
        queryClient.invalidateQueries({ queryKey: ["approvals"] });
      }
      if (event.event_type.startsWith("session.") || event.event_type.startsWith("decision.")) {
        queryClient.invalidateQueries({ queryKey: ["runs"] });
      }
    },
  });

  const rows = useMemo(() => {
    if (tab === "approvals") return approvalsQ.data?.approvals ?? [];
    if (tab === "runs") return runsQ.data?.runs ?? [];
    if (tab === "workflowAutomations") return workflowAutomationsQ.data?.automations ?? [];
    if (tab === "automations") return automationsQ.data?.automations ?? [];
    return integrationsQ.data?.integrations ?? [];
  }, [approvalsQ.data, runsQ.data, workflowAutomationsQ.data, automationsQ.data, integrationsQ.data, tab]);

  const detailQ = useQuery({
    queryKey: ["actions-detail", tab, selectedId],
    queryFn: async () => {
      if (!selectedId) return null;
      if (tab === "runs") return api.runDetail(selectedId);
      if (tab === "workflowAutomations") return api.workflowAutomation(selectedId);
      if (tab === "automations") return api.automation(selectedId);
      if (tab === "integrations") return api.integration(selectedId);
      return (await api.approval(selectedId)).approval;
    },
    enabled: Boolean(selectedId),
  });

  function listQueryKeyForTab(value: ExtendedActionTab): string[] {
    if (value === "workflowAutomations") return ["workflow-automations"];
    return [value];
  }

  const approveMut = useMutation({
    mutationFn: ({ persist }: { persist: boolean }) => api.approve(selectedId!, persist),
    onSuccess: () => {
      addToast("Approved", "success");
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
      updateRoute("approvals", null);
    },
  });
  const denyMut = useMutation({
    mutationFn: () => api.deny(selectedId!),
    onSuccess: () => {
      addToast("Denied", "info");
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
      updateRoute("approvals", null);
    },
  });
  const runMut = useMutation({
    mutationFn: () => {
      if (tab === "workflowAutomations") return api.workflowAutomationRun(selectedId!);
      if (tab === "automations") return api.automationRun(selectedId!);
      return api.integrationSync(selectedId!);
    },
    onSuccess: () => {
      addToast("Action triggered", "success");
      queryClient.invalidateQueries({ queryKey: listQueryKeyForTab(tab) });
    },
  });

  const requestedTab = params.get("tab");
  const requestedId = params.get("id")?.trim() ?? "";

  useEffect(() => {
    const nextTab = requestedTab === "runs"
      || requestedTab === "workflowAutomations"
      || requestedTab === "automations"
      || requestedTab === "integrations"
      || requestedTab === "approvals"
      ? requestedTab
      : "approvals";
    if (tab !== nextTab) setTab(nextTab);
    const nextSelectedId = requestedId || null;
    if (selectedId !== nextSelectedId) setSelectedId(nextSelectedId);
  }, [requestedId, requestedTab, selectedId, tab]);

  function updateRoute(nextTab: ExtendedActionTab, nextId?: string | null) {
    const nextParams = new URLSearchParams(params);
    nextParams.set("tab", nextTab);
    const normalizedId = nextId?.trim();
    if (normalizedId) nextParams.set("id", normalizedId);
    else nextParams.delete("id");
    setParams(nextParams, { replace: true });
  }

  return (
    <div className="page-grid">
      <div className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Actions
          </div>
          <h1>One place for requests, approvals, execution, and governed runs.</h1>
          <p>Review what will happen, why it is needed, what data it touches, and what changed after the run completes.</p>
        </div>
        <div className="metrics-grid">
          {[
            { label: "Action requests", value: approvalsQ.data?.approvals.length ?? 0 },
            { label: "Runs", value: runsQ.data?.runs.length ?? 0 },
            { label: "Workflow automations", value: workflowAutomationsQ.data?.automations.length ?? 0 },
            { label: "Automations", value: automationsQ.data?.automations.length ?? 0 },
            { label: "Integrations", value: integrationsQ.data?.integrations.length ?? 0 },
          ].map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{metric.value}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="split-layout" style={{ gridColumn: "1 / -1", minHeight: 680 }}>
        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header">
            <h2>Action Objects</h2>
            <div className="seg">
              {(["approvals", "runs", "workflowAutomations", "automations", "integrations"] as ExtendedActionTab[]).map(value => (
                <button key={value} className={tab === value ? "active" : ""} onClick={() => updateRoute(value, null)}>
                  {value === "workflowAutomations" ? "workflow automations" : value}
                </button>
              ))}
            </div>
          </div>
          <div className="card-body" style={{ flex: 1, overflow: "auto" }}>
            <div className="list-stack">
              {rows.map((row, i) => {
                const record = row as Record<string, unknown>;
                const id = rowIdForTab(tab, record, String(i));
                const title = String(
                  record.tool_name
                  ?? record.goal
                  ?? record.name
                  ?? record.run_purpose
                  ?? id,
                );
                const subtitle = String(
                  record.reason
                  ?? record.summary
                  ?? record.schedule
                  ?? record.user_visible_status
                  ?? record.integration_type
                  ?? record.latest_run_status
                  ?? "",
                );
                const status = String(record.status ?? record.latest_run_status ?? "unknown");
                return (
                  <button
                    key={id}
                    className={`list-item interactive ${selectedId === id ? "selected" : ""}`}
                    onClick={() => updateRoute(tab, id)}
                  >
                    <div className="list-item-main">
                      <div className="list-item-title">{title}</div>
                      <div className="list-item-sub">{subtitle}</div>
                    </div>
                    <StatusBadge value={status} />
                  </button>
                );
              })}
              {!rows.length && (
                <div className="empty"><span className="empty-icon">⚙</span>No {tab} available.</div>
              )}
            </div>
          </div>
        </div>

        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Review and Control</h2></div>
          <div style={{ flex: 1, overflow: "auto" }}>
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
            ) : detailQ.data ? (
              <>
                {tab === "approvals" && (
                  <div style={{ padding: "16px 16px 0" }}>
                    <div className="list-stack">
                      <div className="list-item">
                        <div className="list-item-main">
                          <div className="list-item-title">What will happen</div>
                          <div className="list-item-sub">{String((detailQ.data as Record<string, unknown>).tool_name ?? "")}</div>
                        </div>
                      </div>
                      <div className="list-item">
                        <div className="list-item-main">
                          <div className="list-item-title">Why it is needed</div>
                          <div className="list-item-sub">{String(((detailQ.data as Record<string, unknown>).payload as Record<string, unknown> | undefined)?.reason ?? "")}</div>
                        </div>
                      </div>
                    </div>
                  </div>
                )}
                <pre className="json-block" style={{ margin: 16 }}>
                  {JSON.stringify(detailQ.data, null, 2)}
                </pre>
                <div className="flex-row" style={{ padding: "0 16px 16px", gap: 8, flexWrap: "wrap" }}>
                  {tab === "approvals" && (
                    <>
                      <button className="btn btn-primary btn-sm" onClick={() => approveMut.mutate({ persist: false })}>Approve once</button>
                      <button className="btn btn-ghost btn-sm" onClick={() => approveMut.mutate({ persist: true })}>Always allow</button>
                      <button className="btn btn-danger btn-sm" onClick={() => denyMut.mutate()}>Deny</button>
                    </>
                  )}
                  {(tab === "workflowAutomations" || tab === "automations" || tab === "integrations") && (
                    <button className="btn btn-primary btn-sm" onClick={() => runMut.mutate()} disabled={runMut.isPending}>
                      {tab === "integrations" ? "Sync now" : "Run now"}
                    </button>
                  )}
                </div>
              </>
            ) : (
              <div className="empty">
                <span className="empty-icon">🛡</span>
                Select an item to inspect its consequences, controls, and execution details.
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

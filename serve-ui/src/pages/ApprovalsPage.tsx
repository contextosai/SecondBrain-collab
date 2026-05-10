import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { useWsEvents } from "../lib/ws-provider";
import { DeepLinkButton } from "../components/DeepLinkButton";
import { EntityInspector } from "../components/EntityInspector";
import { EntityList } from "../components/EntityList";
import { StatusBadge } from "../components/StatusBadge";
import { WorkspaceNotice } from "../components/WorkspaceNotice";
import { useToast } from "../components/Toast";
import type { ApprovalRequest } from "../types";

type Scope = "agent" | "person" | "global";

function display(value: unknown, fallback = "—") {
  return typeof value === "string" && value.trim() ? value.trim() : fallback;
}

function approvalTitle(approval: ApprovalRequest) {
  return approval.display || approval.preview_title || approval.tool_name || approval.request_id;
}

function approvalSideEffect(approval: ApprovalRequest) {
  return approval.preview_text
    || approval.command_display
    || approval.reason
    || approval.subject
    || `Run ${approval.tool_name || "the requested tool action"}.`;
}

function approvalPayload(approval: ApprovalRequest) {
  return approval.tool_arguments
    ?? approval.tool_args
    ?? approval.payload
    ?? {};
}

function canPersist(approval: ApprovalRequest) {
  return approval.persist_rule_supported !== false;
}

export default function ApprovalsPage() {
  const [params, setParams] = useSearchParams();
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const selectedId = params.get("id")?.trim() || null;
  const [scope, setScope] = useState<Scope>("person");
  const [copyState, setCopyState] = useState("");

  const approvalsQ = useQuery({
    queryKey: ["approvals", "page"],
    queryFn: () => api.approvals("pending"),
    refetchInterval: 10000,
  });
  const detailQ = useQuery({
    queryKey: ["approval", selectedId],
    queryFn: async () => (await api.approval(selectedId!)).approval,
    enabled: Boolean(selectedId),
  });

  useWsEvents({
    types: ["approval.created", "approval.resolved", "session.status", "session.completed", "session.failed"],
    onEvent: () => {
      queryClient.invalidateQueries({ queryKey: ["approvals", "page"] });
      if (selectedId) queryClient.invalidateQueries({ queryKey: ["approval", selectedId] });
      queryClient.invalidateQueries({ queryKey: ["bootstrap"] });
    },
  });

  const approvals = approvalsQ.data?.approvals ?? [];

  useEffect(() => {
    if (selectedId || !approvals.length) return;
    const next = new URLSearchParams(params);
    next.set("id", approvals[0].request_id);
    setParams(next, { replace: true });
  }, [approvals, params, selectedId, setParams]);

  useEffect(() => {
    const detail = detailQ.data;
    if (!detail) return;
    setScope(detail.default_rule_scope ?? "person");
  }, [detailQ.data?.request_id]);

  const approval = detailQ.data ?? approvals.find(item => item.request_id === selectedId) ?? null;
  const rows = useMemo(() => approvals.map(item => ({
    id: item.request_id,
    title: approvalTitle(item),
    subtitle: item.reason || item.subject || item.command_display || item.created_at,
    status: item.status,
    meta: item.preview_kind || item.agent_id,
  })), [approvals]);

  function updateSelected(id: string | null) {
    const next = new URLSearchParams(params);
    if (id) next.set("id", id);
    else next.delete("id");
    setParams(next, { replace: true });
  }

  function invalidate() {
    queryClient.invalidateQueries({ queryKey: ["approvals", "page"] });
    queryClient.invalidateQueries({ queryKey: ["approvals"] });
    queryClient.invalidateQueries({ queryKey: ["work-summary"] });
    queryClient.invalidateQueries({ queryKey: ["bootstrap"] });
    if (selectedId) queryClient.invalidateQueries({ queryKey: ["approval", selectedId] });
  }

  const approveMut = useMutation({
    mutationFn: ({ persistRule }: { persistRule: boolean }) =>
      api.approve(String(selectedId), { persistRule, scope }),
    onSuccess: (_, variables) => {
      addToast(variables.persistRule ? "Approved and rule saved" : "Approved once", "success");
      invalidate();
      updateSelected(null);
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Approval failed", "error"),
  });
  const denyMut = useMutation({
    mutationFn: () => api.deny(String(selectedId), scope),
    onSuccess: () => {
      addToast("Approval denied", "info");
      invalidate();
      updateSelected(null);
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Deny failed", "error"),
  });

  async function copyApproval() {
    if (!approval) return;
    const body = approval.command_display || JSON.stringify(approvalPayload(approval), null, 2);
    try {
      await navigator.clipboard.writeText(body);
      setCopyState("Copied");
    } catch {
      setCopyState("Copy unavailable");
    }
    window.setTimeout(() => setCopyState(""), 1400);
  }

  return (
    <div className="approvals-page">
      <section className="agent-strip compact" aria-label="Approvals posture">
        <div>
          <div className="section-eyebrow">Approvals</div>
          <h1>Review blocked side effects before an agent continues.</h1>
        </div>
        <div className="agent-posture-grid compact">
          <div className={`agent-posture-card ${approvals.length ? "tone-warn" : "tone-good"}`}>
            <span>Pending</span>
            <strong>{approvals.length}</strong>
          </div>
          <div className="agent-posture-card tone-neutral">
            <span>Default scope</span>
            <strong>{scope}</strong>
          </div>
        </div>
      </section>

      {approvalsQ.isError && (
        <WorkspaceNotice title="Approval inbox is unavailable" tone="error">
          Verify the local daemon and approval policy service, then retry.
        </WorkspaceNotice>
      )}

      <div className="work-layout approvals-layout">
        <section className="card work-rail">
          <div className="card-header">
            <h2>Pending</h2>
            <span className="badge badge-pending">{approvals.length}</span>
          </div>
          <div className="card-body work-list">
            <EntityList
              rows={rows}
              selectedId={selectedId}
              empty="No pending approvals."
              onSelect={(id) => updateSelected(id)}
            />
          </div>
        </section>

        <EntityInspector
          title="Decision Workspace"
          subtitle={selectedId ?? "Select a blocked request to review."}
          actions={selectedId ? <DeepLinkButton href={`${window.location.origin}/approvals?id=${encodeURIComponent(selectedId)}`} /> : null}
        >
          {detailQ.isLoading && selectedId ? (
            <div className="empty">Loading approval...</div>
          ) : approval ? (
            <ApprovalDetail
              approval={approval}
              scope={scope}
              setScope={setScope}
              approving={approveMut.isPending}
              denying={denyMut.isPending}
              onApproveOnce={() => approveMut.mutate({ persistRule: false })}
              onAlwaysAllow={() => approveMut.mutate({ persistRule: true })}
              onDeny={() => denyMut.mutate()}
              onCopy={copyApproval}
              copyState={copyState}
            />
          ) : (
            <div className="empty">Select an approval request.</div>
          )}
        </EntityInspector>
      </div>
    </div>
  );
}

function ApprovalDetail({
  approval,
  scope,
  setScope,
  approving,
  denying,
  onApproveOnce,
  onAlwaysAllow,
  onDeny,
  onCopy,
  copyState,
}: {
  approval: ApprovalRequest;
  scope: Scope;
  setScope: (scope: Scope) => void;
  approving: boolean;
  denying: boolean;
  onApproveOnce: () => void;
  onAlwaysAllow: () => void;
  onDeny: () => void;
  onCopy: () => void;
  copyState: string;
}) {
  const payload = approvalPayload(approval);
  const scopeOptions = approval.rule_scope_options?.length
    ? approval.rule_scope_options
    : [
        { value: "agent" as const, label: "Agent", description: "Remember only for this agent." },
        { value: "person" as const, label: "Person", description: "Remember for your local operator identity." },
        { value: "global" as const, label: "Global", description: "Remember across the local runtime." },
      ];

  return (
    <div className="approval-detail">
      <div className="approval-decision-path" aria-label="Approval review workflow">
        <div className="active"><strong>1</strong><span>Impact</span></div>
        <div className="active"><strong>2</strong><span>Scope</span></div>
        <div><strong>3</strong><span>Decision</span></div>
      </div>

      <div className="approval-impact-card">
        <div className="approval-impact-head">
          <div>
            <div className="section-eyebrow">Why now</div>
            <h2>{approvalTitle(approval)}</h2>
          </div>
          <StatusBadge value={approval.status} />
        </div>
        <p>{display(approval.reason, "Policy requires review before this action can continue.")}</p>
      </div>

      <section className="detail-section">
        <h3>Impact Preview</h3>
        <div className="approval-preview">
          <strong>This action will:</strong>
          <p>{approvalSideEffect(approval)}</p>
          {approval.preview_kind && <span className="badge badge-info">{approval.preview_kind}</span>}
        </div>
      </section>

      <section className="detail-section">
        <h3>Command Context</h3>
        <div className="kv-grid">
          <KV label="tool">{display(approval.tool_name)}</KV>
          <KV label="cwd">{display(approval.cwd)}</KV>
          <KV label="command">{display(approval.command_display)}</KV>
          <KV label="agent">{display(approval.agent_id)}</KV>
          <KV label="session">{display(approval.session_id)}</KV>
          <KV label="background">{display(approval.background_session_id)}</KV>
        </div>
      </section>

      <section className="detail-section">
        <h3>Policy Scope</h3>
        <div className="approval-scope-grid">
          {scopeOptions.map(option => (
            <label key={option.value} className={`approval-scope-option ${scope === option.value ? "active" : ""}`}>
              <input
                type="radio"
                name="approval-scope"
                checked={scope === option.value}
                onChange={() => setScope(option.value)}
              />
              <strong>{option.label}</strong>
              <span>{option.description}</span>
            </label>
          ))}
        </div>
      </section>

      <section className="detail-section">
        <h3>Resolution</h3>
        <div className="approval-resolution-bar">
          <div>
            <strong>Choose how this blocked action should proceed.</strong>
            <span>Approving once resumes this request only. Saving a rule uses the selected policy scope.</span>
          </div>
          <button className="btn btn-primary" disabled={approving} onClick={onApproveOnce}>Approve once</button>
          <button className="btn btn-ghost" disabled={approving || !canPersist(approval)} onClick={onAlwaysAllow}>Always allow</button>
          <button className="btn btn-danger" disabled={denying} onClick={onDeny}>Deny</button>
          <button className="btn btn-ghost" onClick={onCopy}>{copyState || "Copy command/payload"}</button>
        </div>
      </section>

      <section className="detail-section">
        <h3>Related Surfaces</h3>
        <div className="approval-actions">
          {approval.session_id && <Link className="btn btn-ghost btn-sm" to={`/conversations/${approval.session_id}`}>Open chat</Link>}
          {approval.background_session_id && <Link className="btn btn-ghost btn-sm" to={`/agents?session=${approval.background_session_id}`}>Open agent</Link>}
          <Link className="btn btn-ghost btn-sm" to="/runner">Open runner</Link>
        </div>
      </section>

      <details className="diagnostic-details">
        <summary>Raw approval payload</summary>
        <pre className="json-block">{JSON.stringify(payload, null, 2)}</pre>
      </details>
    </div>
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

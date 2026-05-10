import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { capabilityLabel, capabilityState, capabilityTone, normalizeProviderOptions } from "../lib/providers";
import { StatusBadge } from "../components/StatusBadge";
import { WorkspaceNotice } from "../components/WorkspaceNotice";
import { useToast } from "../components/Toast";
import type {
  ApprovalLedgerRecord,
  ContextBudgetActionResponse,
  ContextDoctorReport,
  ModelDeveloperDiagnostics,
  PolicySimulation,
  ProviderCapability,
  ProviderRouteDecision,
} from "../types";

function countReady(providers: ProviderCapability[]) {
  return providers.filter(row => Boolean(row.setup_requirements?.ready)).length;
}

function capabilityBadgeClass(state: string) {
  const tone = capabilityTone(state);
  if (tone === "ok") return "badge-ok";
  if (tone === "error") return "badge-error";
  if (tone === "warn") return "badge-pending";
  return "badge-info";
}

function asText(value: unknown, fallback = "—") {
  const text = String(value ?? "").trim();
  return text || fallback;
}

function routeLabel(row: ProviderRouteDecision) {
  return `${asText(row.requested_provider)}/${asText(row.requested_model)} -> ${asText(row.actual_provider)}/${asText(row.actual_model)}`;
}

export default function DiagnosticsPage() {
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const [command, setCommand] = useState("rm -rf out");
  const [approvalMode, setApprovalMode] = useState("safe");
  const [providerFilter, setProviderFilter] = useState("");
  const [contextBudgetResult, setContextBudgetResult] = useState<ContextBudgetActionResponse | null>(null);
  const diagnosticsQ = useQuery({
    queryKey: ["model-developer-diagnostics"],
    queryFn: api.modelDeveloperDiagnostics,
    refetchInterval: 15000,
  });
  const replayEvidenceQ = useQuery({
    queryKey: ["quality-replay-evidence-links"],
    queryFn: api.replayEvidenceLinks,
  });
  const policyMut = useMutation({
    mutationFn: () =>
      api.policySimulate({
        command,
        approval_mode: approvalMode,
        persist: true,
      }),
    onSuccess: () => {
      addToast("Policy simulation recorded", "success");
      queryClient.invalidateQueries({ queryKey: ["model-developer-diagnostics"] });
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Policy simulation failed", "error"),
  });
  const onContextBudgetAction = (message: string, result: ContextBudgetActionResponse) => {
    setContextBudgetResult(result);
    addToast(message, "success");
    queryClient.invalidateQueries({ queryKey: ["model-developer-diagnostics"] });
  };
  const writeRankHintsMut = useMutation({
    mutationFn: api.writeContextRankHints,
    onSuccess: result => onContextBudgetAction("Context rank hints written", result),
    onError: error => addToast(error instanceof Error ? error.message : "Rank hint write failed", "error"),
  });
  const previewCleanupMut = useMutation({
    mutationFn: () => api.cleanupContextRankHints(false),
    onSuccess: result => onContextBudgetAction("Context rank hint cleanup previewed", result),
    onError: error => addToast(error instanceof Error ? error.message : "Rank hint cleanup preview failed", "error"),
  });
  const applyCleanupMut = useMutation({
    mutationFn: () => api.cleanupContextRankHints(true),
    onSuccess: result => onContextBudgetAction("Context rank hint cleanup applied", result),
    onError: error => addToast(error instanceof Error ? error.message : "Rank hint cleanup failed", "error"),
  });

  const data = diagnosticsQ.data;
  const providerRows = data?.providers.matrix ?? [];
  const providerCapabilityRows = normalizeProviderOptions(providerRows)
    .filter(provider => {
      const q = providerFilter.trim().toLowerCase();
      if (!q) return true;
      return `${provider.name} ${provider.family} ${provider.default_model ?? ""}`.toLowerCase().includes(q);
    });
  const providerRoutes = data?.providers.routes ?? [];
  const approvals = data?.approvals_ledger.approvals ?? [];
  const memorySummary = data?.memory_review_summary;
  const policy = policyMut.data?.policy_simulation;
  const contextDoctor = contextBudgetResult?.context_doctor ?? data?.context_doctor;

  const cards = useMemo(() => diagnosticCards(data), [data]);

  return (
    <div className="page-grid diagnostics-page">
      <section className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="section-eyebrow">Model Diagnostics</div>
          <h1>Runtime, context, provider, approval, replay, and memory evidence.</h1>
          <p>Current local evidence for debugging model behavior and operator trust decisions.</p>
        </div>
        <div className="metrics-grid">
          {cards.map(card => (
            <div key={card.label} className="metric">
              <div className="metric-label">{card.label}</div>
              <div className="metric-value">{card.value}</div>
            </div>
          ))}
        </div>
      </section>

      {diagnosticsQ.isError && (
        <WorkspaceNotice title="Diagnostics are unavailable" tone="error">
          Verify the local daemon and state database, then retry.
        </WorkspaceNotice>
      )}

      <ContextBudgetManager
        doctor={contextDoctor}
        onWriteRankHints={() => writeRankHintsMut.mutate()}
        onPreviewCleanup={() => previewCleanupMut.mutate()}
        onApplyCleanup={() => applyCleanupMut.mutate()}
        writePending={writeRankHintsMut.isPending}
        previewPending={previewCleanupMut.isPending}
        applyPending={applyCleanupMut.isPending}
      />

      <section className="card">
        <div className="card-header">
          <h2>Providers</h2>
          <span className="badge badge-info">{countReady(providerRows)}/{providerRows.length} ready</span>
        </div>
        <div className="card-body">
          <div className="diagnostic-form" style={{ marginBottom: 10 }}>
            <input
              value={providerFilter}
              onChange={event => setProviderFilter(event.target.value)}
              placeholder="Filter providers"
            />
          </div>
          <div className="provider-matrix-list">
            {providerCapabilityRows.map(provider => (
              <div key={provider.name} className="provider-matrix-row">
                <div className="provider-matrix-main">
                  <div className="list-item-title">{provider.name}</div>
                  <div className="list-item-sub">
                    {provider.family} · {provider.default_model ?? "default model unset"}
                  </div>
                  <div className="provider-capability-strip">
                    {provider.local_offline && <span className="badge badge-info">local/offline</span>}
                    {["streaming", "tool_calls", "structured_output", "model_discovery", "reasoning_controls", "thinking_trace", "prompt_caching", "usage_reporting"].map(key => {
                      const state = capabilityState(provider, key);
                      return (
                        <span key={key} className={`badge ${capabilityBadgeClass(state)}`}>
                          {key.replace(/_/g, " ")}:{capabilityLabel(state)}
                        </span>
                      );
                    })}
                  </div>
                </div>
                <StatusBadge value={provider.setup_requirements?.ready ? "ready" : "setup"} />
              </div>
            ))}
            {!providerCapabilityRows.length && <div className="empty small">No providers match this filter.</div>}
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Provider Routes</h2>
          <span className="badge badge-info">{providerRoutes.length}</span>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {providerRoutes.slice(0, 8).map((route, index) => (
              <div key={`${route.created_at}:${index}`} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{routeLabel(route)}</div>
                  <div className="list-item-sub">
                    fallbacks {route.fallback_count} · cost ${route.cost_usd.toFixed(4)}
                  </div>
                </div>
                <StatusBadge value={route.event_type.replace("turn.", "")} />
              </div>
            ))}
            {!providerRoutes.length && <div className="empty small">No recent provider route decisions.</div>}
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Policy Simulation</h2>
          <StatusBadge value={policy?.decision ?? "idle"} />
        </div>
        <div className="card-body">
          <div className="diagnostic-form">
            <input
              value={command}
              onChange={event => setCommand(event.target.value)}
              placeholder="Command to dry-run"
            />
            <select value={approvalMode} onChange={event => setApprovalMode(event.target.value)}>
              <option value="safe">safe</option>
              <option value="read_only">read_only</option>
              <option value="full">full</option>
            </select>
            <button
              className="btn btn-primary btn-sm"
              onClick={() => policyMut.mutate()}
              disabled={policyMut.isPending || !command.trim()}
            >
              Simulate
            </button>
          </div>
          {policy ? <PolicyResult policy={policy} /> : <div className="empty small">No simulation run yet.</div>}
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Approval Ledger</h2>
          <span className="badge badge-info">{approvals.length}</span>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {approvals.slice(0, 8).map(row => (
              <ApprovalLedgerRow key={row.request_id} row={row} />
            ))}
            {!approvals.length && <div className="empty small">No approval ledger records.</div>}
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Memory Review</h2>
          <span className="badge badge-pending">{memorySummary?.pending_count ?? 0} pending</span>
        </div>
        <div className="card-body">
          <div className="kv-grid compact">
            <KV label="proposals">{String(memorySummary?.count ?? 0)}</KV>
            <KV label="applied">{String(memorySummary?.applied_memory_ids.length ?? 0)}</KV>
            <KV label="facts">{String(memorySummary?.promotion_evidence.facts ?? 0)}</KV>
            <KV label="evidence">{String(memorySummary?.promotion_evidence.evidence_links ?? 0)}</KV>
          </div>
          <div className="list-stack">
            {(memorySummary?.proposals ?? []).slice(0, 6).map((proposal, index) => (
              <div key={String(proposal.proposal_id ?? index)} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{String(proposal.task_id ?? proposal.proposal_id ?? "proposal")}</div>
                  <div className="list-item-sub">
                    confidence {String((proposal.confidence as Record<string, unknown> | undefined)?.avg ?? "—")}
                  </div>
                </div>
                <StatusBadge value={String(proposal.status ?? "pending_review")} />
              </div>
            ))}
            {!memorySummary?.proposals?.length && <div className="empty small">No memory review proposals.</div>}
          </div>
        </div>
      </section>

      <section className="card" style={{ gridColumn: "1 / -1" }}>
        <div className="card-header">
          <h2>Replay Evidence Links</h2>
          <span className="badge badge-info">{replayEvidenceQ.data?.evidence_links.length ?? 0}</span>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {(replayEvidenceQ.data?.evidence_links ?? []).slice(0, 8).map((link, index) => (
              <div key={String(link.link_id ?? index)} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{String(link.replay_case_id ?? "replay case")}</div>
                  <div className="list-item-sub">
                    {[
                      String(link.source_quality_run_id ?? "").trim(),
                      String(link.trace_id ?? "").trim(),
                      String(link.session_id ?? "").trim(),
                    ].filter(Boolean).join(" · ") || "source evidence"}
                  </div>
                </div>
                <StatusBadge value={String(link.promotion_state ?? "proposed")} />
              </div>
            ))}
            {!replayEvidenceQ.data?.evidence_links?.length && (
              <div className="empty small">No replay evidence links yet.</div>
            )}
          </div>
        </div>
      </section>

      <details className="diagnostic-details" style={{ gridColumn: "1 / -1" }}>
        <summary>Raw diagnostics payload</summary>
        <pre className="json-block">{JSON.stringify(diagnosticsQ.data ?? {}, null, 2)}</pre>
      </details>
    </div>
  );
}

function diagnosticCards(data: ModelDeveloperDiagnostics | undefined) {
  return [
    { label: "Context", value: data?.context_doctor.status ?? "—" },
    { label: "Providers", value: data ? `${countReady(data.providers.matrix)}/${data.providers.matrix.length}` : "—" },
    { label: "Routes", value: String(data?.providers.routes.length ?? 0) },
    { label: "Approvals", value: String(data?.approvals_ledger.count ?? 0) },
    { label: "Memory", value: String(data?.memory_review_summary.pending_count ?? 0) },
  ];
}

function ContextBudgetManager({
  doctor,
  onWriteRankHints,
  onPreviewCleanup,
  onApplyCleanup,
  writePending,
  previewPending,
  applyPending,
}: {
  doctor?: ContextDoctorReport;
  onWriteRankHints: () => void;
  onPreviewCleanup: () => void;
  onApplyCleanup: () => void;
  writePending: boolean;
  previewPending: boolean;
  applyPending: boolean;
}) {
  const budget = doctor?.context_budget ?? {};
  const maxTokens = asNumber(budget.max_tokens);
  const usedTokens = asNumber(budget.used_tokens_estimate) ?? 0;
  const reservedTokens = asNumber(budget.reserved_for_reasoning_estimate) ?? 0;
  const usagePercent = maxTokens ? Math.min(100, Math.round((usedTokens / maxTokens) * 100)) : null;
  const topSources = asRecordArray(budget.top_token_consuming_sources).slice(0, 5);
  const lowValue = asRecordArray(budget.low_value_retrieved_chunks).slice(0, 4);
  const duplicates = asRecordArray(budget.duplicate_context).slice(0, 4);
  const staleMemories = asRecordArray(budget.stale_memories).slice(0, 4);
  const pruning = asArray(budget.recommended_pruning).slice(0, 4);
  const cleanup = doctor?.rank_hints_cleanup;
  const pending = writePending || previewPending || applyPending;

  return (
    <section className="card context-budget-card">
      <div className="card-header">
        <div>
          <h2>Context Budget Manager</h2>
          <div className="section-subtle">Token pressure, source ranking, and pruning signals.</div>
        </div>
        <StatusBadge value={doctor?.status ?? "unknown"} />
      </div>
      <div className="card-body">
        <div className="kv-grid compact">
          <KV label="used">{formatNumber(usedTokens)}</KV>
          <KV label="max">{maxTokens ? formatNumber(maxTokens) : "unset"}</KV>
          <KV label="reserved">{formatNumber(reservedTokens)}</KV>
          <KV label="rank hints">{formatNumber(doctor?.rank_hints?.hint_count ?? 0)}</KV>
        </div>

        <div className="context-budget-meter" aria-label="Context token usage">
          <div className="context-budget-meter-header">
            <span>Token pressure</span>
            <strong>{usagePercent == null ? "unknown" : `${usagePercent}%`}</strong>
          </div>
          <div className="context-budget-bar">
            <div className="context-budget-fill" style={{ width: `${usagePercent ?? 0}%` }} />
          </div>
        </div>

        <div className="context-budget-actions">
          <button
            className="btn btn-primary btn-sm"
            onClick={onWriteRankHints}
            disabled={pending}
          >
            {writePending ? "Writing..." : "Write rank hints"}
          </button>
          <button
            className="btn btn-ghost btn-sm"
            onClick={onPreviewCleanup}
            disabled={pending}
          >
            {previewPending ? "Previewing..." : "Preview cleanup"}
          </button>
          <button
            className="btn btn-ghost btn-sm"
            onClick={onApplyCleanup}
            disabled={pending}
          >
            {applyPending ? "Applying..." : "Apply cleanup"}
          </button>
        </div>

        {doctor?.rank_hints_path && (
          <div className="empty small">Rank hints path: {doctor.rank_hints_path}</div>
        )}
        {cleanup && (
          <div className="kv-grid compact">
            <KV label="cleanup">{cleanup.mode}</KV>
            <KV label="resolved">{formatNumber(cleanup.resolved_count ?? 0)}</KV>
            <KV label="preserved">{formatNumber(cleanup.preserved_unmanaged_count ?? 0)}</KV>
            <KV label="resulting">{formatNumber(cleanup.resulting_count ?? 0)}</KV>
          </div>
        )}

        <BudgetRows
          title="Top token-consuming sources"
          rows={topSources}
          empty="No promoted context sources found."
        />
        <BudgetRows
          title="Low-value retrieved chunks"
          rows={lowValue}
          empty="No low-value retrieved chunks detected."
        />
        <BudgetDuplicateRows rows={duplicates} />
        <BudgetRows
          title="Stale memories"
          rows={staleMemories}
          empty="No stale memories detected."
        />

        <div className="context-budget-section">
          <h3>Recommended pruning</h3>
          <div className="list-stack">
            {pruning.map((item, index) => (
              <div key={`${String(item)}:${index}`} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{typeof item === "string" ? item : rowTitle(item)}</div>
                  {typeof item !== "string" && <div className="list-item-sub">{rowSubtitle(item)}</div>}
                </div>
              </div>
            ))}
            {!pruning.length && <div className="empty small">No pruning recommendations.</div>}
          </div>
        </div>

        <div className="context-budget-section">
          <h3>Freshness warnings</h3>
          <div className="list-stack">
            {(doctor?.warnings ?? []).slice(0, 5).map(warning => (
              <div key={warning} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{warning}</div>
                  <div className="list-item-sub">Context freshness warning</div>
                </div>
                <StatusBadge value="warning" />
              </div>
            ))}
            {!doctor?.warnings?.length && <div className="empty small">No context doctor warnings.</div>}
          </div>
        </div>
      </div>
    </section>
  );
}

function BudgetRows({
  title,
  rows,
  empty,
}: {
  title: string;
  rows: Array<Record<string, unknown>>;
  empty: string;
}) {
  return (
    <div className="context-budget-section">
      <h3>{title}</h3>
      <div className="list-stack">
        {rows.map((row, index) => (
          <div key={`${rowTitle(row)}:${index}`} className="list-item">
            <div className="list-item-main">
              <div className="list-item-title">{rowTitle(row)}</div>
              <div className="list-item-sub">{rowSubtitle(row)}</div>
            </div>
            {row.token_cost != null && <span className="badge badge-info">{formatNumber(row.token_cost)} tokens</span>}
          </div>
        ))}
        {!rows.length && <div className="empty small">{empty}</div>}
      </div>
    </div>
  );
}

function BudgetDuplicateRows({ rows }: { rows: Array<Record<string, unknown>> }) {
  return (
    <div className="context-budget-section">
      <h3>Duplicate context</h3>
      <div className="list-stack">
        {rows.map((row, index) => {
          const items = asRecordArray(row.items).slice(0, 3);
          return (
            <div key={`${String(row.duplicate_key ?? index)}`} className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">
                  {String(row.duplicate_key ?? "duplicate group")}
                </div>
                <div className="list-item-sub">
                  {items.map(item => rowTitle(item)).join(" · ") || "duplicate promoted context"}
                </div>
              </div>
              <span className="badge badge-pending">{formatNumber(row.count ?? items.length)} copies</span>
            </div>
          );
        })}
        {!rows.length && <div className="empty small">No duplicate context groups detected.</div>}
      </div>
    </div>
  );
}

function asNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim()) {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function asRecordArray(value: unknown): Array<Record<string, unknown>> {
  return Array.isArray(value) ? value.filter((row): row is Record<string, unknown> => Boolean(row) && typeof row === "object" && !Array.isArray(row)) : [];
}

function rowTitle(row: Record<string, unknown>) {
  return asText(row.title ?? row.source ?? row.path ?? row.memory_id ?? row.id ?? row.reason, "context source");
}

function rowSubtitle(row: Record<string, unknown>) {
  const bits = [
    row.type ? `type ${String(row.type)}` : "",
    row.score != null ? `score ${String(row.score)}` : "",
    row.importance != null ? `importance ${String(row.importance)}` : "",
    asText(row.why_included ?? row.reason, ""),
  ].filter(Boolean);
  return bits.join(" · ") || asText(row.source ?? row.path ?? row.source_key, "source details unavailable");
}

function formatNumber(value: unknown) {
  const numeric = asNumber(value);
  return numeric == null ? "0" : Math.round(numeric).toLocaleString();
}

function PolicyResult({ policy }: { policy: PolicySimulation }) {
  return (
    <div className="list-stack">
      <div className="list-item">
        <div className="list-item-main">
          <div className="list-item-title">{policy.action_class}</div>
          <div className="list-item-sub">
            {policy.input_kind} · approval required {policy.approval_required ? "yes" : "no"}
          </div>
        </div>
        <StatusBadge value={policy.decision} />
      </div>
      {!!policy.reasons.length && (
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Reasons</div>
            <div className="list-item-sub">{policy.reasons.join(" · ")}</div>
          </div>
        </div>
      )}
    </div>
  );
}

function ApprovalLedgerRow({ row }: { row: ApprovalLedgerRecord }) {
  return (
    <div className="list-item">
      <div className="list-item-main">
        <div className="list-item-title">{row.source_surface || row.request_id}</div>
        <div className="list-item-sub">
          {[row.action_class, row.actor, row.rationale].filter(Boolean).join(" · ") || row.request_id}
        </div>
      </div>
      <StatusBadge value={row.decision || "unknown"} />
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

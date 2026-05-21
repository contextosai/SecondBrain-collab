import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../lib/api";
import {
  createInitialStreamState, mergeMessages, normalizeQuotaPayload, reduceStreamEvent,
} from "../lib/chat";
import type { LiveToolCall } from "../lib/chat";
import type {
  ApprovalMode, ChatSendRequest, ChatSessionDetail, ChatStreamEnvelope, PermissionMode,
  ConversationMode,
  ImprovementRunReport,
  ImprovementSessionRunRequest,
  ImprovementStreamEnvelope,
  ProjectSummary, QuotaBudgetPayload, QuotaPayload, QuotaRiskPayload,
  SessionInspectionEvent,
  SessionImprovementIteration,
  SessionImprovementSummary,
  SessionOverview, StreamEvent, ThinkLevel, WebMode,
} from "../types";
import { MarkdownBlock } from "../components/MarkdownBlock";
import { ProviderModelPicker } from "../components/ProviderModelPicker";
import { ToolCallCard } from "../components/ToolCallCard";
import { useToast } from "../components/Toast";
import { useWsEvents } from "../lib/ws-provider";

const CONVERSATION_MODES = [
  { id: "ask", label: "Ask", hint: "Grounded Q&A over your knowledge and memory." },
  { id: "plan", label: "Plan", hint: "Break work into practical next steps." },
  { id: "decide", label: "Decide", hint: "Compare tradeoffs and recommend a path." },
  { id: "reflect", label: "Reflect", hint: "Review what happened and what should change." },
  { id: "execute", label: "Execute", hint: "Move from plan to supervised action." },
  { id: "brief", label: "Brief Me", hint: "Produce a concise situational briefing." },
] as const;

type InspectorTab = "runtime" | "quota" | "tools" | "context" | "subagents" | "diagnostics" | "quality";

const INSPECTOR_TABS: Array<{ id: InspectorTab; label: string }> = [
  { id: "runtime", label: "State" },
  { id: "quota", label: "Quota" },
  { id: "tools", label: "Tools" },
  { id: "context", label: "Context" },
  { id: "subagents", label: "Delegation" },
  { id: "diagnostics", label: "Diagnostics" },
  { id: "quality", label: "Quality" },
];

// ── helpers ──────────────────────────────────────────────────────────

function fmtTime(ts?: string) {
  if (!ts) return "";
  try { return new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }
  catch { return ""; }
}

function fmtShort(ts: string) {
  try { return new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }); }
  catch { return ts; }
}

function fmtScore(value?: number | null) {
  return value == null ? "—" : value.toFixed(1);
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.map(item => String(item)) : [];
}

function asNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : null;
}

function asTraceText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function isAbortError(value: unknown): boolean {
  return Boolean(
    value
    && typeof value === "object"
    && "name" in value
    && String((value as { name?: unknown }).name) === "AbortError",
  );
}

function traceCharCount(value: unknown, text: string): number {
  return asNumber(value) ?? text.length;
}

function fmtInt(value: number | null | undefined) {
  return value == null || !Number.isFinite(value)
    ? "—"
    : new Intl.NumberFormat().format(Math.round(value));
}

function fmtUsd(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "unknown";
  return `$${value.toFixed(value > 0 && value < 0.01 ? 4 : 2)}`;
}

function fmtPct(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? "—" : `${value.toFixed(1)}%`;
}

function clampPct(value: number) {
  return Math.max(0, Math.min(100, value));
}

function quotaBudget(quota: QuotaPayload | null | undefined): QuotaBudgetPayload | null {
  return quota?.budget ?? quota?.decision?.budget ?? null;
}

function quotaBudgetValue(
  budget: QuotaBudgetPayload | null | undefined,
  key: keyof QuotaBudgetPayload,
): number | null {
  return asNumber(budget?.[key]);
}

function quotaTotalTokens(budget: QuotaBudgetPayload | null | undefined) {
  const explicit = quotaBudgetValue(budget, "total_tokens");
  if (explicit != null) return explicit;
  const input = quotaBudgetValue(budget, "input_tokens") ?? 0;
  const output = quotaBudgetValue(budget, "output_tokens") ?? 0;
  return input + output;
}

function quotaCostUsd(budget: QuotaBudgetPayload | null | undefined) {
  return quotaBudgetValue(budget, "cost_usd") ?? quotaBudgetValue(budget, "estimated_cost_usd");
}

function quotaUsageKnown(budget: QuotaBudgetPayload | null | undefined, fallback?: boolean | null) {
  return typeof budget?.usage_available === "boolean" ? budget.usage_available : (fallback ?? null);
}

function usageBadgeText(summary: ReturnType<typeof turnSummaryFromMetadata> | ReturnType<typeof turnSummaryFromStream> | null) {
  if (!summary) return null;
  if (summary.usageAvailable === false) return "usage unavailable";
  const total = summary.inputTokens + summary.outputTokens;
  const cacheTotal = summary.cacheReadTokens + summary.cacheCreationTokens;
  if (total <= 0 && cacheTotal <= 0 && summary.costUsd == null) return null;
  const parts = [`↑${fmtInt(summary.inputTokens)}`, `↓${fmtInt(summary.outputTokens)} tok`];
  if (summary.cacheReadTokens > 0) parts.push(`cache read ${fmtInt(summary.cacheReadTokens)}`);
  if (summary.cacheCreationTokens > 0) parts.push(`cache write ${fmtInt(summary.cacheCreationTokens)}`);
  if (summary.costUsd != null) parts.push(fmtUsd(summary.costUsd));
  const actual = [summary.actualProvider, summary.actualModel].filter(Boolean).join("/");
  const requested = [summary.requestedProvider, summary.requestedModel].filter(Boolean).join("/");
  if (actual && requested && actual !== requested) parts.push(`${requested} -> ${actual}`);
  else if (actual) parts.push(actual);
  return parts.join(" · ");
}

function quotaTone(status: string | undefined) {
  if (status === "blocked" || status === "paused") return "bad";
  if (status === "approval_required" || status === "warned") return "warn";
  return "good";
}

function inspectionPayloads(rows?: SessionInspectionEvent[]): Record<string, unknown>[] {
  return (rows ?? []).map(row => row.payload);
}

function inspectionPayloadsByType(
  rows: SessionInspectionEvent[] | undefined,
  eventType: string,
): Record<string, unknown>[] {
  return (rows ?? [])
    .filter(row => row.type === eventType)
    .map(row => row.payload);
}

function isWebMode(value: unknown): value is WebMode {
  return value === "on" || value === "off" || value === "auto";
}

function isThinkLevel(value: unknown): value is ThinkLevel {
  return value === "off" || value === "low" || value === "medium" || value === "high";
}

function isPermissionMode(value: unknown): value is PermissionMode {
  return value === "ask"
    || value === "plan"
    || value === "auto_edit"
    || value === "bypass"
    || value === "read_only"
    || value === "safe"
    || value === "full";
}

function isApprovalMode(value: unknown): value is ApprovalMode {
  return value === "read_only" || value === "safe" || value === "full";
}

function asWebCitations(value: unknown): Array<{ title: string; url?: string; snippet?: string }> {
  if (!Array.isArray(value)) return [];
  return value
    .map(item => asRecord(item))
    .filter((item): item is Record<string, unknown> => Boolean(item))
    .map(item => ({
      title: String(item.title ?? item.url ?? "web source"),
      url: typeof item.url === "string" ? item.url : undefined,
      snippet: typeof item.snippet === "string" ? item.snippet : undefined,
    }));
}

function turnSummaryFromMetadata(metadata: unknown) {
  const meta = asRecord(metadata);
  const turn = asRecord(meta?.turn_summary) ?? meta;
  if (!turn) return null;
  const thinkingText = asTraceText(turn.thinking_text);
  const reflectionText = asTraceText(turn.reflection_text);
  return {
    localCitations: asStringArray(turn.local_citations),
    webCitations: asWebCitations(turn.web_citations),
    contextPack: asRecord(turn.context_pack),
    inputTokens: Number(turn.input_tokens ?? 0),
    outputTokens: Number(turn.output_tokens ?? 0),
    cacheReadTokens: Number(turn.cache_read_tokens ?? turn.cache_read_input_tokens ?? 0),
    cacheCreationTokens: Number(
      turn.cache_creation_tokens ?? turn.cache_creation_input_tokens ?? 0,
    ),
    costUsd: turn.cost_usd != null || turn.estimated_cost_usd != null
      ? Number(turn.cost_usd ?? turn.estimated_cost_usd)
      : null,
    usageAvailable: typeof turn.usage_available === "boolean" ? turn.usage_available : null,
    requestedProvider: String(turn.requested_provider ?? turn.provider ?? ""),
    requestedModel: String(turn.requested_model ?? turn.model ?? ""),
    actualProvider: String(turn.actual_provider ?? turn.provider ?? ""),
    actualModel: String(turn.actual_model ?? turn.model ?? ""),
    quota: normalizeQuotaPayload(turn.quota, turn),
    thinkingText,
    reflectionText,
    thinkingCharCount: traceCharCount(turn.thinking_char_count, thinkingText),
    reflectionCharCount: traceCharCount(turn.reflection_char_count, reflectionText),
    toolsUsed: asStringArray(turn.tools_used),
    approvalReason: typeof turn.approval_reason === "string" ? turn.approval_reason : "",
    approvalRequestId: typeof turn.approval_request_id === "string" ? turn.approval_request_id : "",
    cognitionSummary: asRecord(turn.cognition_summary),
    focusState: asRecord(turn.focus_state),
    guardrailStatus: asRecord(turn.guardrail_status),
    memoryEffects: asRecord(turn.memory_effects),
    nextActions: asStringArray(turn.next_actions),
    decisionRecordIds: asStringArray(turn.decision_record_ids),
    selectedSkills: asStringArray(turn.selected_skills),
    skillExplain: asRecord(turn.skill_explain),
    uncertainty: turn.uncertainty,
  };
}

function turnSummaryFromStream(streamState: ReturnType<typeof createInitialStreamState>) {
  return {
    localCitations: streamState.localCitations,
    webCitations: streamState.webCitations,
    contextPack: asRecord(streamState.retrieval?.context_pack),
    inputTokens: streamState.inputTokens,
    outputTokens: streamState.outputTokens,
    cacheReadTokens: streamState.cacheReadTokens,
    cacheCreationTokens: streamState.cacheCreationTokens,
    costUsd: streamState.costUsd,
    usageAvailable: streamState.usageAvailable,
    requestedProvider: String(streamState.sessionState?.provider ?? ""),
    requestedModel: String(streamState.sessionState?.model ?? ""),
    actualProvider: String(streamState.sessionState?.provider ?? ""),
    actualModel: String(streamState.sessionState?.model ?? ""),
    quota: streamState.quota,
    thinkingText: streamState.thinkingText.trim(),
    reflectionText: streamState.reflection.trim(),
    thinkingCharCount: streamState.thinkingText.trim().length,
    reflectionCharCount: streamState.reflection.trim().length,
    toolsUsed: streamState.liveTools.map(tool => tool.name),
    approvalReason: String(streamState.approval?.reason ?? ""),
    approvalRequestId: String(streamState.approval?.request_id ?? ""),
    cognitionSummary: asRecord(streamState.antahkarana?.cognition_summary),
    focusState: asRecord(streamState.antahkarana?.focus_state),
    guardrailStatus: asRecord(streamState.antahkarana?.guardrail_status),
    memoryEffects: asRecord(streamState.antahkarana?.memory_effects),
    nextActions: asStringArray(streamState.antahkarana?.next_actions),
    decisionRecordIds: asStringArray(streamState.antahkarana?.decision_record_ids),
    selectedSkills: streamState.selectedSkills,
    skillExplain: asRecord(streamState.skillExplain),
    uncertainty: streamState.antahkarana?.uncertainty,
  };
}

function TurnArtifacts({
  summary,
}: {
  summary: ReturnType<typeof turnSummaryFromMetadata> | ReturnType<typeof turnSummaryFromStream> | null;
}) {
  if (!summary) return null;
  const contextBits: string[] = [];
  if (summary.localCitations.length) contextBits.push(`${summary.localCitations.length} local`);
  if (summary.webCitations.length) contextBits.push(`${summary.webCitations.length} web`);
  const factCount = Array.isArray(summary.contextPack?.relevant_facts)
    ? summary.contextPack.relevant_facts.length
    : 0;
  if (factCount) contextBits.push(`${factCount} facts`);
  const headline = String(summary.cognitionSummary?.headline ?? "").trim();
  const confidence = summary.cognitionSummary?.confidence;
  const focus = String(summary.focusState?.focus_content ?? "").trim();
  const guardrailState = String(summary.guardrailStatus?.state ?? "").trim();
  const guardrailReason = String(summary.guardrailStatus?.reason ?? "").trim();
  const memoryId = String(summary.memoryEffects?.memory_id ?? "").trim();
  const karmaId = String(summary.memoryEffects?.karma_id ?? "").trim();
  const workingKeys = asStringArray(summary.memoryEffects?.working_memory_keys).slice(0, 4);
  const decisionRecordIds = summary.decisionRecordIds.slice(0, 3);
  const traceBits: string[] = [];
  if (summary.thinkingText) traceBits.push(`thinking ${fmtInt(summary.thinkingCharCount)} chars`);
  if (summary.reflectionText) traceBits.push(`reflection ${fmtInt(summary.reflectionCharCount)} chars`);
  const turnQuotaBudget = quotaBudget(summary.quota);
  const turnQuotaDecision = summary.quota?.decision;
  const turnQuotaBits: string[] = [];
  if (turnQuotaDecision?.status) turnQuotaBits.push(`status ${turnQuotaDecision.status}`);
  if (turnQuotaBudget) {
    const totalTokens = quotaTotalTokens(turnQuotaBudget);
    const remainingTokens = quotaBudgetValue(turnQuotaBudget, "remaining_session_tokens");
    const costUsd = quotaCostUsd(turnQuotaBudget);
    const contextPct = quotaBudgetValue(turnQuotaBudget, "context_usage_pct");
    if (totalTokens > 0) turnQuotaBits.push(`${fmtInt(totalTokens)} tokens`);
    if (remainingTokens != null) turnQuotaBits.push(`${fmtInt(remainingTokens)} remaining`);
    if (costUsd != null) turnQuotaBits.push(fmtUsd(costUsd));
    if (contextPct != null) turnQuotaBits.push(`context ${fmtPct(contextPct)}`);
    if (quotaUsageKnown(turnQuotaBudget, summary.usageAvailable) === false) {
      turnQuotaBits.push("usage unavailable");
    }
  } else if (summary.usageAvailable === false) {
    turnQuotaBits.push("usage unavailable");
  }
  const hasArtifacts = Boolean(
    contextBits.length ||
    summary.toolsUsed.length ||
    summary.selectedSkills.length ||
    headline ||
    traceBits.length ||
    turnQuotaBits.length ||
    summary.approvalReason ||
    memoryId ||
    karmaId ||
    workingKeys.length ||
    summary.nextActions.length ||
    summary.decisionRecordIds.length,
  );
  if (!hasArtifacts) return null;
  return (
    <div className="citations" style={{ marginTop: 10 }}>
      <div className="citations-label">Turn Summary</div>
      <div className="citations-list">
        {contextBits.length > 0 && (
          <div className="citation-local">context: {contextBits.join(" · ")}</div>
        )}
        {summary.toolsUsed.length > 0 && (
          <div className="citation-local">tools: {summary.toolsUsed.join(", ")}</div>
        )}
        {summary.selectedSkills.length > 0 && (
          <div className="citation-local">skills: {summary.selectedSkills.join(", ")}</div>
        )}
        {traceBits.length > 0 && (
          <div className="citation-local">trace: {traceBits.join(" · ")}</div>
        )}
        {turnQuotaBits.length > 0 && (
          <div className="citation-local">quota: {turnQuotaBits.join(" · ")}</div>
        )}
        {headline && (
          <div className="citation-local">
            cognition: {headline}
            {confidence != null ? ` · confidence ${String(confidence)}` : ""}
            {summary.uncertainty != null ? ` · uncertainty ${String(summary.uncertainty)}` : ""}
          </div>
        )}
        {focus && <div className="citation-local">focus: {focus}</div>}
        {guardrailState === "blocked" && (
          <div className="citation-local">guardrail: blocked{guardrailReason ? ` · ${guardrailReason}` : ""}</div>
        )}
        {summary.approvalReason && (
          <div className="citation-local">approval: {summary.approvalReason}</div>
        )}
        {(memoryId || karmaId || workingKeys.length > 0) && (
          <div className="citation-local">
            memory:
            {memoryId ? ` ${memoryId}` : " none"}
            {karmaId ? ` · action ${karmaId}` : ""}
            {workingKeys.length ? ` · working ${workingKeys.join(", ")}` : ""}
          </div>
        )}
        {decisionRecordIds.length > 0 && (
          <div className="citation-local">decisions: {decisionRecordIds.join(", ")}</div>
        )}
        {summary.nextActions.slice(0, 2).map(action => (
          <div key={action} className="citation-local">next: {action}</div>
        ))}
      </div>
    </div>
  );
}

function QuotaMeter({
  label,
  value,
  max,
  valueLabel,
  maxLabel,
  tone = "good",
}: {
  label: string;
  value: number | null;
  max: number | null;
  valueLabel: string;
  maxLabel: string;
  tone?: "good" | "warn" | "bad";
}) {
  const pct = value != null && max != null && max > 0 ? clampPct((value / max) * 100) : null;
  return (
    <div className={`quota-meter quota-meter-${tone}`}>
      <div className="quota-meter-head">
        <span>{label}</span>
        <span>{valueLabel}{max != null ? ` / ${maxLabel}` : ""}</span>
      </div>
      <div className="quota-bar" aria-hidden="true">
        <div
          className="quota-bar-fill"
          style={{ width: `${pct ?? 0}%`, minWidth: pct != null && pct > 0 ? undefined : 0 }}
        />
      </div>
    </div>
  );
}

function QuotaRiskRows({ rows, empty }: { rows: QuotaRiskPayload[]; empty: string }) {
  if (!rows.length) return <div className="citation-local">{empty}</div>;
  return (
    <>
      {rows.map((row, index) => (
        <div key={`${String(row.code ?? row.label ?? "quota")}-${index}`} className="quota-risk-row">
          <div>
            <strong>{String(row.label ?? row.code ?? "Quota signal")}</strong>
            <span>{String(row.detail ?? "")}</span>
          </div>
          <span className={`badge badge-${String(row.severity ?? "warning") === "critical" ? "error" : "pending"}`}>
            {String(row.severity ?? "warning")}
          </span>
        </div>
      ))}
    </>
  );
}

function QuotaInspectorCard({
  quota,
  live,
}: {
  quota: QuotaPayload | null | undefined;
  live: boolean;
}) {
  const budget = quotaBudget(quota);
  const decision = quota?.decision;
  const status = decision?.status ?? "allowed";
  const tone = quotaTone(status);
  const totalTokens = quotaTotalTokens(budget);
  const maxTokens = quotaBudgetValue(budget, "max_session_tokens");
  const remainingTokens = quotaBudgetValue(budget, "remaining_session_tokens");
  const costUsd = quotaCostUsd(budget);
  const maxCostUsd = quotaBudgetValue(budget, "max_cost_usd");
  const remainingCostUsd = quotaBudgetValue(budget, "remaining_cost_usd");
  const contextPct = quotaBudgetValue(budget, "context_usage_pct");
  const maxContextPct = quotaBudgetValue(budget, "max_context_usage_pct");
  const usageKnown = quotaUsageKnown(budget);
  const warnings = decision?.warnings ?? [];
  const breaches = decision?.breaches ?? [];

  return (
    <div className="inspector-card">
      <div className="inspector-card-header row-between">
        <span>{live ? "Live quota" : "Session quota"}</span>
        <span className={`badge badge-${tone === "bad" ? "error" : tone === "warn" ? "pending" : "ok"}`}>
          {status.replace(/_/g, " ")}
        </span>
      </div>
      <div className="inspector-card-body quota-panel">
        {!budget && (
          <div className="citation-local">No quota usage has been recorded for this session yet.</div>
        )}
        {budget && (
          <>
            <QuotaMeter
              label="Session tokens"
              value={totalTokens}
              max={maxTokens}
              valueLabel={fmtInt(totalTokens)}
              maxLabel={fmtInt(maxTokens)}
              tone={tone}
            />
            <QuotaMeter
              label="Cost"
              value={costUsd}
              max={maxCostUsd}
              valueLabel={fmtUsd(costUsd)}
              maxLabel={fmtUsd(maxCostUsd)}
              tone={tone}
            />
            <QuotaMeter
              label="Context"
              value={contextPct}
              max={maxContextPct}
              valueLabel={fmtPct(contextPct)}
              maxLabel={fmtPct(maxContextPct)}
              tone={contextPct != null && maxContextPct != null && contextPct >= maxContextPct ? "bad" : tone}
            />
            <div className="quota-facts">
              <span>input {fmtInt(quotaBudgetValue(budget, "input_tokens"))}</span>
              <span>output {fmtInt(quotaBudgetValue(budget, "output_tokens"))}</span>
              <span>cache read {fmtInt(quotaBudgetValue(budget, "cache_read_tokens"))}</span>
              <span>cache write {fmtInt(quotaBudgetValue(budget, "cache_creation_tokens"))}</span>
              {remainingTokens != null && <span>token room {fmtInt(remainingTokens)}</span>}
              {remainingCostUsd != null && <span>cost room {fmtUsd(remainingCostUsd)}</span>}
              {usageKnown === false && <span>usage unavailable</span>}
            </div>
          </>
        )}
        {decision?.reason && <div className="citation-local">decision: {decision.reason}</div>}
        <QuotaRiskRows rows={breaches} empty="No hard quota breaches." />
        <QuotaRiskRows rows={warnings} empty="No quota warnings." />
      </div>
    </div>
  );
}

function TraceInspectorCard({
  summary,
  live,
}: {
  summary: ReturnType<typeof turnSummaryFromMetadata> | ReturnType<typeof turnSummaryFromStream> | null;
  live: boolean;
}) {
  if (!summary) return null;
  const hasThinking = Boolean(summary.thinkingText);
  const hasReflection = Boolean(summary.reflectionText);
  const hasTrace = hasThinking || hasReflection;
  return (
    <div className="inspector-card">
      <div className="inspector-card-header row-between">
        <span>Thinking traces</span>
        <span className={`badge badge-${hasTrace ? "ok" : "info"}`}>
          {live ? "live" : hasTrace ? "available" : "none"}
        </span>
      </div>
      <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
        <div className="citations-list">
          {hasThinking && (
            <div className="citation-local">thinking: {fmtInt(summary.thinkingCharCount)} chars</div>
          )}
          {hasReflection && (
            <div className="citation-local">reflection: {fmtInt(summary.reflectionCharCount)} chars</div>
          )}
          {!hasTrace && (
            <div className="citation-local">No provider/runtime thinking trace for this turn.</div>
          )}
        </div>
      </div>
    </div>
  );
}

interface SessionGroup { label: string; items: SessionOverview[]; }

function groupByDate(sessions: SessionOverview[]): SessionGroup[] {
  const now = new Date();
  const t0  = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const buckets: [string, number][] = [
    ["Today",            t0],
    ["Yesterday",        t0 - 86400_000],
    ["Previous 7 days",  t0 - 7  * 86400_000],
    ["Previous 30 days", t0 - 30 * 86400_000],
  ];
  const groups: SessionGroup[] = buckets.map(([label]) => ({ label, items: [] }));
  const older: SessionGroup = { label: "Older", items: [] };
  for (const s of sessions) {
    const d = new Date(s.updated_at || s.created_at || 0).getTime();
    let placed = false;
    for (let i = 0; i < buckets.length; i++) {
      if (d >= buckets[i][1]) { groups[i].items.push(s); placed = true; break; }
    }
    if (!placed) older.items.push(s);
  }
  return [...groups, older].filter(g => g.items.length > 0);
}

function bestImprovementIteration(summary: SessionImprovementSummary | null | undefined) {
  if (!summary) return null;
  return summary.iterations.find(item => item.iteration === summary.best_iteration)
    ?? summary.iterations[summary.iterations.length - 1]
    ?? null;
}

function improvementEventLabel(event: ImprovementStreamEnvelope): string | null {
  switch (event.type) {
    case "improvement_started":
      return `Started ${String(event.payload.route ?? "session")} improvement`;
    case "improvement_iteration":
      return `Iteration ${String(event.payload.iteration ?? "?")} · ${String(event.payload.status ?? "unknown")}`;
    case "improvement_completed":
      return `Completed${event.payload.thresholds_met ? " · thresholds met" : ""}`;
    case "improvement_error":
      return `Error: ${String(event.payload.message ?? "unknown")}`;
    default:
      return null;
  }
}

function latestPersistedSessionStateEvent(detail: ChatSessionDetail | undefined) {
  if (!detail) return null;
  for (let index = detail.events.length - 1; index >= 0; index -= 1) {
    const event = detail.events[index];
    if (event.type !== "session_state") continue;
    return event;
  }
  return null;
}

function latestPersistedSessionState(detail: ChatSessionDetail | undefined) {
  return asRecord(latestPersistedSessionStateEvent(detail)?.payload);
}

function latestPersistedPlanArtifact(detail: ChatSessionDetail | undefined) {
  if (!detail) return null;
  for (let index = detail.events.length - 1; index >= 0; index -= 1) {
    const event = detail.events[index];
    if (event.type !== "plan_artifact") continue;
    return asRecord(event.payload);
  }
  return null;
}

function mergeControlsFromSessionState(
  current: {
    provider: string;
    model: string;
    web_mode: WebMode;
    top_k: number;
    agent_profile: string;
    project_id: string;
    permission_mode: PermissionMode;
    approval_mode: ApprovalMode;
    think_level: ThinkLevel;
    antahkarana_enabled: boolean;
    skills_enabled: boolean;
    skills_debug: boolean;
    tool_sets: string[];
  },
  payload: Record<string, unknown> | null,
) {
  if (!payload) return current;
  const topK = asNumber(payload.top_k);
  return {
    ...current,
    provider: typeof payload.provider === "string" ? payload.provider : current.provider,
    model: typeof payload.model === "string" ? payload.model : current.model,
    web_mode: isWebMode(payload.web_mode) ? payload.web_mode : current.web_mode,
    top_k: topK != null ? Math.max(1, Math.min(50, Math.round(topK))) : current.top_k,
    agent_profile: typeof payload.agent_profile === "string"
      ? payload.agent_profile
      : current.agent_profile,
    project_id: typeof payload.project_id === "string" ? payload.project_id : current.project_id,
    permission_mode: isPermissionMode(payload.permission_mode)
      ? payload.permission_mode
      : current.permission_mode,
    approval_mode: isApprovalMode(payload.approval_mode)
      ? payload.approval_mode
      : current.approval_mode,
    think_level: isThinkLevel(payload.think_level) ? payload.think_level : current.think_level,
    antahkarana_enabled: typeof payload.antahkarana_enabled === "boolean"
      ? payload.antahkarana_enabled
      : current.antahkarana_enabled,
    skills_enabled: typeof payload.skills_enabled === "boolean"
      ? payload.skills_enabled
      : current.skills_enabled,
    skills_debug: typeof payload.skills_debug === "boolean"
      ? payload.skills_debug
      : current.skills_debug,
    tool_sets: asStringArray(payload.tool_sets).length > 0
      ? asStringArray(payload.tool_sets)
      : current.tool_sets,
  };
}

// ── ThinkingBlock ────────────────────────────────────────────────────

function ThinkingBlock({
  text,
  label,
  streaming,
  variant = "thinking",
}: {
  text: string;
  label: string;
  streaming: boolean;
  variant?: "thinking" | "reflection";
}) {
  const [open, setOpen] = useState(false);
  if (!text) return null;
  return (
    <div className={`thinking-block thinking-block-${variant} ${open ? "open" : ""}`}>
      <button className="thinking-block-toggle" onClick={() => setOpen(v => !v)}>
        <div className={`thinking-block-icon${streaming ? "" : " done"}`} />
        <span className="thinking-block-label">{label}</span>
        <span className="thinking-block-chevron">▼</span>
      </button>
      {open && <div className="thinking-block-body">{text}</div>}
    </div>
  );
}

function LiveTurnTracePanel({
  streamState,
}: {
  streamState: ReturnType<typeof createInitialStreamState>;
}) {
  const steps = streamState.stepProgress.slice(-4);
  const timeline = streamState.timeline
    .filter(event => event.type !== "thinking")
    .slice(-6);
  const latest = timeline[timeline.length - 1];
  const hasRows = steps.length > 0 || timeline.length > 0;
  return (
    <div className="live-trace-panel">
      <div className="live-trace-head">
        <span>Working</span>
        <span>{latest?.label ?? "Starting runtime"}</span>
      </div>
      {streamState.thinkingText && (
        <ThinkingBlock
          text={streamState.thinkingText}
          label="Thinking…"
          streaming={true}
          variant="thinking"
        />
      )}
      <div className="live-trace-rows">
        {steps.map((step, index) => (
          <div key={`step-${String(step.step_id ?? index)}-${index}`} className="live-trace-row">
            <span className="live-trace-dot" />
            <span>
              step {String(step.step_id ?? "?")} · {String(step.status ?? "updated")}
              {String(step.description ?? "").trim() ? ` · ${String(step.description)}` : ""}
            </span>
          </div>
        ))}
        {timeline.map((event, index) => (
          <div key={`${event.ts}-${event.type}-${index}`} className="live-trace-row">
            <span className={`live-trace-dot ${event.type === "context_warning" || event.type === "approval_required" ? "warn" : ""}`} />
            <span>{event.label}</span>
          </div>
        ))}
        {!hasRows && !streamState.thinkingText && (
          <div className="live-trace-row">
            <span className="live-trace-dot" />
            <span>Starting turn runtime…</span>
          </div>
        )}
      </div>
    </div>
  );
}

// ── LiveToolCard ─────────────────────────────────────────────────────

function LiveToolCard({ tool }: { tool: LiveToolCall }) {
  const [open, setOpen] = useState(false);
  const outcomeStatus = String(tool.outcome?.status ?? tool.status);
  const elapsedMs = tool.outcome?.elapsed_ms;
  const summary = typeof tool.outcome?.summary === "string"
    ? tool.outcome.summary
    : typeof tool.outcome?.error === "string"
    ? tool.outcome.error
    : "";
  return (
    <div>
      <div className="live-tool" onClick={() => setOpen(v => !v)}>
        {tool.status === "pending"
          ? <div className="live-tool-spinner" />
          : <div className="live-tool-check">✓</div>
        }
        <span className="live-tool-name">{tool.name}</span>
        <span className="live-tool-status">
          {tool.status === "pending"
            ? "running…"
            : outcomeStatus === "ok"
            ? "done"
            : outcomeStatus}
        </span>
        {typeof elapsedMs === "number" && (
          <span style={{ fontSize: "0.68rem", color: "var(--text-subtle)" }}>{elapsedMs}ms</span>
        )}
        <span style={{ fontSize: "0.6rem", color: "var(--text-subtle)" }}>{open ? "▲" : "▼"}</span>
      </div>
      {!open && summary && (
        <div className="live-tool-body" style={{ marginTop: 4, paddingTop: 8, paddingBottom: 8 }}>
          {summary}
        </div>
      )}
      {open && (
        <div className="live-tool-body">
          <div style={{ fontWeight: 700, marginBottom: 4, fontSize: "0.68rem", textTransform: "uppercase", letterSpacing: "0.06em" }}>
            trace
          </div>
          <div style={{ marginBottom: 8 }}>
            call: {tool.toolCallId}
            {" · "}status: {outcomeStatus}
            {typeof elapsedMs === "number" ? ` · ${elapsedMs}ms` : ""}
          </div>
          {tool.arguments != null && (
            <>
              <div style={{ fontWeight: 700, marginBottom: 4, fontSize: "0.68rem", textTransform: "uppercase", letterSpacing: "0.06em" }}>args</div>
              {JSON.stringify(tool.arguments, null, 2)}
            </>
          )}
          {tool.result != null && (
            <>
              <div style={{ fontWeight: 700, margin: "8px 0 4px", fontSize: "0.68rem", textTransform: "uppercase", letterSpacing: "0.06em" }}>result</div>
              {typeof tool.result === "string" ? tool.result : JSON.stringify(tool.result, null, 2)}
            </>
          )}
          {tool.outcome != null && (
            <>
              <div style={{ fontWeight: 700, margin: "8px 0 4px", fontSize: "0.68rem", textTransform: "uppercase", letterSpacing: "0.06em" }}>outcome</div>
              {JSON.stringify(tool.outcome, null, 2)}
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ── main component ────────────────────────────────────────────────────

export default function ChatPage() {
  const { sessionId: urlSessionId } = useParams<{ sessionId?: string }>();
  const navigate        = useNavigate();
  const queryClient     = useQueryClient();
  const { addToast }    = useToast();

  const bootstrapQ = useQuery({ queryKey: ["bootstrap"], queryFn: api.bootstrap });
  const sessionsQ  = useQuery({
    queryKey: ["sessions"],
    queryFn: async () => (await api.sessions()).sessions as unknown as SessionOverview[],
    // Realtime: WS `session.*` events invalidate this key. No poll fallback —
    // the WS client's heartbeat watchdog + visibility-resume path covers the
    // "laptop slept" scenario by triggering a full invalidate on reconnect.
  });
  const projectsQ = useQuery({
    queryKey: ["projects", "chat"],
    queryFn: async () => (await api.projects()).projects as ProjectSummary[],
  });

  // Subscribe to session lifecycle events and invalidate the list.
  useWsEvents({
    types: [
      "session.created",
      "session.status",
      "session.completed",
      "session.failed",
      "session.swept",
    ],
    onEvent: (event) => {
      queryClient.invalidateQueries({ queryKey: ["sessions"] });
      const sid = (event.payload as { session_id?: string })?.session_id;
      if (sid) {
        queryClient.invalidateQueries({ queryKey: ["chat-session", sid] });
      }
    },
  });

  // ── local state ──
  const [selectedId, setSelectedId]   = useState<string | null>(urlSessionId ?? null);
  const [isNewChat, setIsNewChat]     = useState(!urlSessionId);
  const [sessionSearch, setSearch]    = useState("");
  const [draft, setDraft]             = useState("");
  const [showInspector, setInspector] = useState(true);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("runtime");
  const [showControls, setShowCtrls]  = useState(false);
  const [conversationMode, setConversationMode] = useState<ConversationMode>("ask");
  const [isNearBottom, setNearBottom] = useState(true);
  const [isStreaming, setStreaming]    = useState(false);
  const [pendingUserText, setPending] = useState("");
  const [streamState, setStream]      = useState(createInitialStreamState(urlSessionId ?? null));
  const [showImprovementModal, setShowImprovementModal] = useState(false);
  const [isImproving, setIsImproving] = useState(false);
  const [improvementBatchId, setImprovementBatchId] = useState<string | null>(null);
  const [improvementReport, setImprovementReport] = useState<ImprovementRunReport | null>(null);
  const [improvementIterations, setImprovementIterations] = useState<SessionImprovementIteration[]>([]);
  const [improvementLog, setImprovementLog] = useState<StreamEvent[]>([]);
  const [improvementError, setImprovementError] = useState<string | null>(null);
  const [controls, setControls]       = useState({
    provider: "", model: "",
    web_mode: "auto" as WebMode,
    top_k: 8, agent_profile: "",
    project_id: "",
    permission_mode: "ask" as PermissionMode,
    approval_mode: "safe" as ApprovalMode,
    think_level: "medium" as ThinkLevel,
    antahkarana_enabled: true,
    skills_enabled: true,
    skills_debug: false,
    tool_sets: [] as string[],
  });

  const msgsRef         = useRef<HTMLDivElement>(null);
  const textareaRef     = useRef<HTMLTextAreaElement>(null);
  const autoSelectedRef = useRef(false);
  const detailControlsSyncedRef = useRef<string | null>(null);
  const activeChatAbortRef = useRef<AbortController | null>(null);
  const activeChatSessionRef = useRef<string | null>(urlSessionId ?? null);
  const stopRequestedRef = useRef(false);
  const providerCatalog = useMemo(
    () => new Map((bootstrapQ.data?.runtime.providers ?? []).map(provider => [provider.name, provider])),
    [bootstrapQ.data?.runtime.providers],
  );
  const profileCatalog = useMemo(
    () => new Map((bootstrapQ.data?.runtime.agent_profiles ?? []).map(profile => [profile.name, profile])),
    [bootstrapQ.data?.runtime.agent_profiles],
  );
  const availableToolSets = useMemo(() => {
    const values = new Set<string>();
    for (const profile of bootstrapQ.data?.runtime.agent_profiles ?? []) {
      for (const toolSet of profile.tool_sets ?? []) values.add(toolSet);
    }
    for (const toolSet of controls.tool_sets) values.add(toolSet);
    return Array.from(values).sort((a, b) => a.localeCompare(b));
  }, [bootstrapQ.data?.runtime.agent_profiles, controls.tool_sets]);
  const selectedProject = useMemo(
    () => (projectsQ.data ?? []).find(project => project.project_id === controls.project_id) ?? null,
    [projectsQ.data, controls.project_id],
  );

  // ── seed controls from bootstrap ──
  useEffect(() => {
    const b = bootstrapQ.data;
    if (!b) return;
    const defaultProfile = b.runtime.agent_profiles.find(profile => profile.name === b.runtime.default_profile);
    setControls(c => ({
      ...c,
      provider: c.provider || b.runtime.default_provider,
      model: c.model || b.runtime.providers.find(provider => provider.name === (c.provider || b.runtime.default_provider))?.default_model || c.model,
      agent_profile: c.agent_profile || b.runtime.default_profile,
      web_mode: c.agent_profile ? c.web_mode : (defaultProfile?.web_mode ?? c.web_mode),
      top_k: c.agent_profile ? c.top_k : (defaultProfile?.top_k ?? c.top_k),
      think_level: c.agent_profile ? c.think_level : (defaultProfile?.think_level ?? c.think_level),
      tool_sets: c.tool_sets.length > 0 ? c.tool_sets : (defaultProfile?.tool_sets ?? c.tool_sets),
    }));
  }, [bootstrapQ.data]);

  // ── URL → state sync (e.g. user pastes /conversations/abc123 in address bar) ──
  useEffect(() => {
    if (urlSessionId) {
      setSelectedId(urlSessionId);
      setIsNewChat(false);
      autoSelectedRef.current = true;
    } else {
      // /conversations with no session → new chat; don't auto-select yet
    }
  }, [urlSessionId]);

  useEffect(() => {
    return () => {
      stopRequestedRef.current = true;
      activeChatAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const payload = asRecord(streamState.sessionState);
    if (!payload) return;
    setControls(current => mergeControlsFromSessionState(current, payload));
  }, [streamState.sessionState]);

  // ── one-time auto-select first session on initial /conversations load ──
  useEffect(() => {
    if (!autoSelectedRef.current && !urlSessionId && sessionsQ.data?.length) {
      autoSelectedRef.current = true;
      const first = sessionsQ.data[0];
      setSelectedId(first.session_id);
      setIsNewChat(false);
      navigate(`/conversations/${first.session_id}`, { replace: true });
    }
  }, [sessionsQ.data, urlSessionId, navigate]);

  const detailQ = useQuery({
    queryKey: ["chat-session", selectedId],
    queryFn: () => api.sessionDetail(selectedId!),
    enabled: Boolean(selectedId),
    refetchInterval: query => {
      const data = query.state.data as ChatSessionDetail | undefined;
      const status = data?.background_session?.status;
      if (data?.active_turn && data.active_turn.status !== "completed") {
        return 3000;
      }
      if (status && ["queued", "running", "recovering", "awaiting_approval"].includes(status)) {
        return 3000;
      }
      return 12000;
    },
  });
  const backgroundSession = detailQ.data?.background_session ?? null;
  const activeTurn = detailQ.data?.active_turn ?? null;
  const canStopActiveTurn = isStreaming || Boolean(activeTurn);

  useEffect(() => {
    if (!selectedId || isNewChat || isStreaming) return;
    if (!backgroundSession || !["queued", "running", "recovering", "awaiting_approval", "paused"].includes(backgroundSession.status)) {
      return;
    }
    const controller = new AbortController();
    api.streamBackgroundSessionEvents(
      selectedId,
      ev => {
        setStream(current => reduceStreamEvent(current, ev));
      },
      { signal: controller.signal },
    ).catch(() => {
      // Query refetch remains the fallback for background sessions.
    });
    return () => controller.abort();
  }, [selectedId, isNewChat, isStreaming, backgroundSession?.status]);

  useEffect(() => {
    if (!selectedId || isNewChat || !detailQ.data) return;
    const persistedEvent = latestPersistedSessionStateEvent(detailQ.data);
    const syncKey = [
      selectedId,
      String(persistedEvent?.event_id ?? "none"),
      detailQ.data.session.provider,
      detailQ.data.session.model,
      detailQ.data.session.web_mode,
    ].join(":");
    if (detailControlsSyncedRef.current === syncKey) return;
    detailControlsSyncedRef.current = syncKey;
    const persisted = asRecord(persistedEvent?.payload);
    setControls(current => mergeControlsFromSessionState(
      {
        ...current,
        provider: detailQ.data.session.provider || current.provider,
        model: detailQ.data.session.model || current.model,
        web_mode: isWebMode(detailQ.data.session.web_mode)
          ? detailQ.data.session.web_mode
          : current.web_mode,
      },
      persisted,
    ));
  }, [selectedId, isNewChat, detailQ.data]);

  // ── messages: clear when new-chat so stale detailQ never leaks ──
  const messages = useMemo(() => {
    const base = (selectedId && !isNewChat) ? (detailQ.data?.messages ?? []) : [];
    if (!pendingUserText) return base;
    return mergeMessages(base, pendingUserText, streamState);
  }, [selectedId, isNewChat, detailQ.data?.messages, pendingUserText, streamState]);

  // ── auto-scroll ──
  useEffect(() => {
    if (!isNearBottom) return;
    const el = msgsRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, isNearBottom]);

  useEffect(() => {
    if (isStreaming) {
      setNearBottom(true);
      const el = msgsRef.current;
      if (el) el.scrollTop = el.scrollHeight;
    }
  }, [isStreaming]);

  function onScroll() {
    const el = msgsRef.current;
    if (!el) return;
    setNearBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 120);
  }

  // ── mutations ──
  // ── delete session ──
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const deleteMut = useMutation({
    mutationFn: (sid: string) => api.deleteSession(sid),
    onSuccess: (_, sid) => {
      addToast("Conversation deleted", "success");
      queryClient.invalidateQueries({ queryKey: ["sessions"] });
      if (selectedId === sid) startNewChat();
      setConfirmDeleteId(null);
    },
    onError: () => addToast("Delete failed", "error"),
  });

  const approveMut = useMutation({
    mutationFn: ({ persist }: { persist: boolean }) =>
      api.approve(String(streamState.approval?.request_id), persist),
    onSuccess: async (_, { persist }) => {
      addToast(persist ? "Approved — rule saved" : "Approved once", "success");
      const controller = new AbortController();
      activeChatAbortRef.current = controller;
      activeChatSessionRef.current = selectedId;
      stopRequestedRef.current = false;
      setStreaming(true);
      setStream(createInitialStreamState(selectedId));
      try {
        await api.resumeChat(String(streamState.approval?.request_id), ev => {
          if (ev.type === "session" && ev.payload.session_id) {
            activeChatSessionRef.current = String(ev.payload.session_id);
          }
          setStream(s => reduceStreamEvent(s, ev));
        }, { signal: controller.signal });
      } catch (error) {
        if (stopRequestedRef.current || isAbortError(error)) {
          markTurnStopped();
        } else {
          const message = error instanceof Error ? error.message : "Resume failed.";
          setStream(current => ({ ...current, error: message, completed: true }));
          addToast("Resume failed", "error");
        }
      } finally {
        if (activeChatAbortRef.current === controller) {
          activeChatAbortRef.current = null;
        }
        activeChatSessionRef.current = null;
        stopRequestedRef.current = false;
        setStreaming(false);
        invalidateAll(selectedId);
      }
    },
    onError: () => addToast("Approval failed", "error"),
  });

  const denyMut = useMutation({
    mutationFn: () => api.deny(String(streamState.approval?.request_id)),
    onSuccess: () => {
      addToast("Denied", "info");
      setStream(s => ({ ...s, approval: null }));
      invalidateAll(selectedId);
    },
  });

  function invalidateAll(sid: string | null) {
    queryClient.invalidateQueries({ queryKey: ["chat-session", sid] });
    queryClient.invalidateQueries({ queryKey: ["sessions"] });
    queryClient.invalidateQueries({ queryKey: ["approvals"] });
    queryClient.invalidateQueries({ queryKey: ["bootstrap"] });
  }

  function markTurnStopped(message = "Turn stopped by operator.") {
    setStream(current => ({
      ...current,
      error: current.error ?? message,
      completed: true,
    }));
  }

  function stopActiveTurn() {
    if (!isStreaming && !activeChatAbortRef.current && !activeTurn) return;
    if (stopRequestedRef.current) return;
    stopRequestedRef.current = true;
    const activeSessionId = activeChatSessionRef.current ?? selectedId ?? activeTurn?.session_id ?? null;
    activeChatAbortRef.current?.abort();
    activeChatAbortRef.current = null;
    if (activeSessionId) {
      void api.cancelChatTurn(activeSessionId).catch(() => {
        // The local abort is enough to release the UI; the server may already
        // have observed the disconnect and cancelled the turn.
      });
    }
    markTurnStopped();
    setStreaming(false);
    setPending("");
    addToast("Turn stop requested", "info");
    invalidateAll(activeSessionId);
  }

  const resumeBackgroundMut = useMutation({
    mutationFn: () => api.resumeBackgroundSession(String(selectedId), true),
    onSuccess: () => {
      addToast("Background session resumed", "success");
      invalidateAll(selectedId);
    },
    onError: () => addToast("Resume failed", "error"),
  });

  const cancelBackgroundMut = useMutation({
    mutationFn: () => api.cancelBackgroundSession(String(selectedId)),
    onSuccess: () => {
      addToast("Background session cancelled", "info");
      invalidateAll(selectedId);
    },
    onError: () => addToast("Cancel failed", "error"),
  });

  const branchBackgroundMut = useMutation({
    mutationFn: ({ eventId, resumeCursor }: { eventId?: number; resumeCursor?: string }) =>
      api.resumeBackgroundSession(String(selectedId), {
        detach: true,
        from_event_id: eventId,
        resume_cursor: resumeCursor,
      }),
    onSuccess: (payload) => {
      const nextSessionId = String(payload.session.session_id ?? "");
      addToast(payload.branched ? "Agent branch launched" : "Background session resumed", "success");
      invalidateAll(selectedId);
      if (nextSessionId) navigate(`/conversations/${encodeURIComponent(nextSessionId)}`);
    },
    onError: () => addToast("Branch failed", "error"),
  });

  const approveBackgroundMut = useMutation({
    mutationFn: () => api.approve(String(backgroundSession?.approval_request_id), false),
    onSuccess: () => {
      addToast("Approved", "success");
      invalidateAll(selectedId);
    },
    onError: () => addToast("Approval failed", "error"),
  });

  function resetImprovementState() {
    setShowImprovementModal(false);
    setIsImproving(false);
    setImprovementBatchId(null);
    setImprovementReport(null);
    setImprovementIterations([]);
    setImprovementLog([]);
    setImprovementError(null);
  }

  function appendImprovementEvent(ev: ImprovementStreamEnvelope) {
    const label = improvementEventLabel(ev);
    if (!label) return;
    setImprovementLog(prev => [...prev, {
      ts: new Date().toISOString(),
      type: ev.type,
      label,
    }]);
  }

  async function improveSession() {
    if (!selectedId || isNewChat || isImproving) return;
    const payload: ImprovementSessionRunRequest = {
      session_id: selectedId,
      provider: controls.provider || null,
      stream: true,
    };
    setShowImprovementModal(true);
    setIsImproving(true);
    setImprovementBatchId(null);
    setImprovementReport(null);
    setImprovementIterations([]);
    setImprovementLog([]);
    setImprovementError(null);
    try {
      await api.runSessionImprovement(payload, ev => {
        appendImprovementEvent(ev);
        if (ev.type === "improvement_started") {
          setImprovementBatchId(String(ev.payload.batch_id ?? ""));
        }
        if (ev.type === "improvement_iteration") {
          const iterationPayload = { ...ev.payload };
          delete iterationPayload.batch_id;
          delete iterationPayload.session_id;
          setImprovementIterations(prev => [
            ...prev,
            iterationPayload as unknown as SessionImprovementIteration,
          ]);
        }
        if (ev.type === "improvement_completed") {
          setImprovementBatchId(String(ev.payload.batch_id ?? ""));
          const reportPayload = asRecord(ev.payload.report);
          if (reportPayload) {
            const report = reportPayload as unknown as ImprovementRunReport;
            setImprovementReport(report);
            if (report.session_summary?.iterations?.length) {
              setImprovementIterations(report.session_summary.iterations);
            }
            addToast(
              report.session_summary?.thresholds_met
                ? "Session improvement reached both thresholds"
                : "Session improvement completed",
              "success",
            );
          }
        }
        if (ev.type === "improvement_error") {
          setImprovementError(String(ev.payload.message ?? "Session improvement failed."));
        }
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : "Session improvement failed.";
      setImprovementError(message);
      addToast("Session improvement failed", "error");
    } finally {
      setIsImproving(false);
    }
  }

  // ── send ──
  async function send(overrides?: {
    text?: string;
    conversation_mode?: ConversationMode;
    apply_plan_id?: string | null;
    permission_mode?: PermissionMode;
    approval_mode?: ApprovalMode;
  }) {
    const text = (overrides?.text ?? draft).trim();
    if (!text || isStreaming) return;
    const payloadConversationMode = overrides?.conversation_mode ?? conversationMode;
    const payloadPermissionMode = overrides?.permission_mode
      ?? (payloadConversationMode === "execute" && controls.permission_mode === "plan"
        ? "ask"
        : controls.permission_mode);
    const payloadApprovalMode = overrides?.approval_mode
      ?? (payloadConversationMode === "execute" && controls.approval_mode === "read_only"
        ? "safe"
        : controls.approval_mode);
    const payload: ChatSendRequest = {
      message: text,
      session_id: isNewChat ? null : selectedId,
      project_id: controls.project_id || null,
      provider: controls.provider,
      model: controls.model || null,
      web_mode: controls.web_mode,
      top_k: controls.top_k,
      agent_profile: controls.agent_profile,
      conversation_mode: payloadConversationMode,
      apply_plan_id: overrides?.apply_plan_id ?? null,
      permission_mode: payloadPermissionMode,
      approval_mode: payloadApprovalMode,
      think_level: controls.think_level,
      antahkarana_enabled: controls.antahkarana_enabled,
      skills_enabled: controls.skills_enabled,
      skills_debug: controls.skills_debug,
      tool_sets: controls.tool_sets,
      stream: true,
    };
    setDraft("");
    setPending(text);
    setStream(createInitialStreamState(isNewChat ? null : selectedId));
    setStreaming(true);
    setNearBottom(true);
    setIsNewChat(false);

    let resolvedId = isNewChat ? null : selectedId;
    const controller = new AbortController();
    activeChatAbortRef.current = controller;
    activeChatSessionRef.current = resolvedId;
    stopRequestedRef.current = false;
    try {
      await api.sendChat(payload, (ev: ChatStreamEnvelope) => {
        // Capture new session ID from server
        if (ev.type === "session" && ev.payload.session_id) {
          resolvedId = String(ev.payload.session_id);
          activeChatSessionRef.current = resolvedId;
          setSelectedId(resolvedId);
          // Update URL immediately so it shows the session ID
          navigate(`/conversations/${resolvedId}`, { replace: true });
        }
        setStream(s => reduceStreamEvent(s, ev));
      }, { signal: controller.signal });
    } catch (error) {
      if (stopRequestedRef.current || isAbortError(error)) {
        markTurnStopped();
      } else {
        const message = error instanceof Error ? error.message : "Chat request failed.";
        setStream(current => ({ ...current, error: message, completed: true }));
        addToast("Chat request failed", "error");
      }
    } finally {
      if (activeChatAbortRef.current === controller) {
        activeChatAbortRef.current = null;
      }
      activeChatSessionRef.current = null;
      stopRequestedRef.current = false;
      setStreaming(false);
      setPending("");
      invalidateAll(resolvedId);
    }
  }

  function onKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  }

  function copyMsg(content: string) {
    navigator.clipboard.writeText(content).then(() => addToast("Copied", "success"));
  }

  function copySessionUrl() {
    if (!selectedId) return;
    navigator.clipboard.writeText(`${window.location.origin}/conversations/${selectedId}`)
      .then(() => addToast("Session URL copied", "success"));
  }

  // ── session navigation ──
  function selectSession(id: string) {
    resetImprovementState();
    setSelectedId(id);
    detailControlsSyncedRef.current = null;
    setIsNewChat(false);
    setPending("");
    setStream(createInitialStreamState(id));
    navigate(`/conversations/${id}`, { replace: false });
  }

  function startNewChat() {
    resetImprovementState();
    setSelectedId(null);
    detailControlsSyncedRef.current = null;
    setIsNewChat(true);
    setPending("");
    setStream(createInitialStreamState(null));
    setSearch("");
    navigate("/conversations", { replace: false });
    setTimeout(() => textareaRef.current?.focus(), 60);
  }

  // ── session grouping ──
  const groups = useMemo(() => {
    const all = sessionsQ.data ?? [];
    const filtered = sessionSearch
      ? all.filter(s =>
          (s.title || s.session_id).toLowerCase().includes(sessionSearch.toLowerCase()) ||
          (s.last_message_preview ?? "").toLowerCase().includes(sessionSearch.toLowerCase()))
      : all;
    return groupByDate(filtered);
  }, [sessionsQ.data, sessionSearch]);

  const showThinking   = isStreaming && !streamState.assistantText && !streamState.error && !streamState.approval && !streamState.liveTools.length;
  const isEmptyNewChat = isNewChat && !pendingUserText && !isStreaming;
  const latestEvent    = streamState.timeline.length > 0 ? streamState.timeline[streamState.timeline.length - 1] : null;
  const improvementSummary = improvementReport?.session_summary ?? null;
  const improvementBest = bestImprovementIteration(improvementSummary);
  const displayedImprovementIterations = improvementSummary?.iterations?.length
    ? improvementSummary.iterations
    : improvementIterations;
  const effectiveSessionState = asRecord(streamState.sessionState) ?? latestPersistedSessionState(detailQ.data);
  const latestAssistantMessage = [...messages].reverse().find(message => message.role === "assistant") ?? null;
  const latestTurnSummary = latestAssistantMessage
    ? turnSummaryFromMetadata(latestAssistantMessage.metadata)
    : null;
  const activeTraceSummary = isStreaming ? turnSummaryFromStream(streamState) : latestTurnSummary;
  const checkpointRows = streamState.checkpoints.length > 0
    ? streamState.checkpoints
    : (detailQ.data?.checkpoints ?? []);
  const resumePoints = detailQ.data?.resume_points ?? [];
  const subagentRows = streamState.subagentEvents.length > 0
    ? streamState.subagentEvents
    : (detailQ.data?.subagents ?? []);
  const activePlanArtifact = asRecord(streamState.planArtifact)
    ?? latestPersistedPlanArtifact(detailQ.data);
  const inspection = detailQ.data?.inspection;
  const persistedDiagnosticRows = [
    ...(inspection?.recent_tool_outcomes ?? []),
    ...(inspection?.policy_decisions ?? []),
    ...(inspection?.compaction_warnings ?? []),
    ...(inspection?.transport_diagnostics ?? []),
    ...(inspection?.loop_warnings ?? []),
  ];
  const toolOutcomeItems = streamState.liveTools
    .map(tool => tool.outcome)
    .filter((item): item is Record<string, unknown> => Boolean(item));
  const diagnosticToolOutcomes = toolOutcomeItems.length > 0
    ? toolOutcomeItems
    : inspectionPayloads(inspection?.recent_tool_outcomes);
  const diagnosticContextWarnings = streamState.contextWarnings.length > 0
    ? streamState.contextWarnings
    : inspectionPayloadsByType(inspection?.compaction_warnings, "context_warning");
  const diagnosticContextCompactions = streamState.contextCompactions.length > 0
    ? streamState.contextCompactions
    : inspectionPayloadsByType(inspection?.compaction_warnings, "context_compacted");
  const diagnosticPolicyDecisions = streamState.policyDecisions.length > 0
    ? streamState.policyDecisions
    : inspectionPayloads(inspection?.policy_decisions);
  const diagnosticTransportDiagnostics = streamState.transportDiagnostics.length > 0
    ? streamState.transportDiagnostics
    : inspectionPayloads(inspection?.transport_diagnostics);
  const diagnosticLoopWarnings = streamState.loopWarnings.length > 0
    ? streamState.loopWarnings
    : inspectionPayloads(inspection?.loop_warnings);
  const activeQuota = isStreaming && streamState.quota
    ? streamState.quota
    : (detailQ.data?.quota ?? streamState.quota);
  const diagnosticRawEvents = streamState.rawDiagnosticEvents.length > 0
    ? streamState.rawDiagnosticEvents
    : persistedDiagnosticRows;
  const diagnosticEventCount = streamState.rawDiagnosticEvents.length || persistedDiagnosticRows.length;
  const hasDiagnostics = streamState.toolSelections.length > 0
    || diagnosticToolOutcomes.length > 0
    || diagnosticContextWarnings.length > 0
    || diagnosticContextCompactions.length > 0
    || streamState.stepProgress.length > 0
    || diagnosticPolicyDecisions.length > 0
    || streamState.hookEvents.length > 0
    || streamState.sandboxNotices.length > 0
    || diagnosticTransportDiagnostics.length > 0
    || diagnosticLoopWarnings.length > 0;
  const skillExplain = (isStreaming ? turnSummaryFromStream(streamState) : latestTurnSummary)?.skillExplain;
  const skillDecisions = Array.isArray(skillExplain?.decisions)
    ? skillExplain.decisions
        .map(item => asRecord(item))
        .filter((item): item is Record<string, unknown> => Boolean(item))
    : [];
  const showInspectorSection = (...tabs: InspectorTab[]) => tabs.includes(inspectorTab);

  // ── render ──────────────────────────────────────────────────────────
  return (
    <div className="chat-layout">

      {/* ════════════════════ Session rail ════════════════════════════ */}
      <div className="chat-sessions">
        <div className="chat-sessions-head">
          <button className="new-chat-btn" onClick={startNewChat}>
            <span>New chat</span>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round">
              <path d="M12 5H7a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-5"/>
              <path d="M18.375 2.625a1.875 1.875 0 1 1 2.652 2.652L12 14.25l-4 1 1-4Z"/>
            </svg>
          </button>
          <input
            type="search"
            style={{ width: "100%", fontSize: "0.8rem" }}
            placeholder="Search chats…"
            value={sessionSearch}
            onChange={e => setSearch(e.target.value)}
          />
        </div>

        <div className="chat-sessions-scroll">
          {isNewChat && (
            <button className="chat-session-item active" style={{ marginBottom: 6, borderLeft: "2px solid var(--accent)" }}>
              <span className="chat-session-title" style={{ color: "var(--accent)" }}>New conversation</span>
              <span className="chat-session-sub">—</span>
            </button>
          )}

          {groups.map(group => (
            <div key={group.label} className="session-group">
              <span className="session-group-label">{group.label}</span>
              {group.items.map(s => (
                <div key={s.session_id} className="chat-session-row">
                  {confirmDeleteId === s.session_id ? (
                    <div className="chat-session-confirm">
                      <span style={{ fontSize: "0.78rem", color: "var(--warn)" }}>Delete?</span>
                      <button
                        className="btn btn-danger btn-sm"
                        style={{ padding: "2px 8px", fontSize: "0.75rem" }}
                        onClick={() => deleteMut.mutate(s.session_id)}
                        disabled={deleteMut.isPending}
                      >
                        Yes
                      </button>
                      <button
                        className="btn btn-ghost btn-sm"
                        style={{ padding: "2px 8px", fontSize: "0.75rem" }}
                        onClick={() => setConfirmDeleteId(null)}
                      >
                        No
                      </button>
                    </div>
                  ) : (
                    <>
                      <button
                        className={`chat-session-item ${!isNewChat && selectedId === s.session_id ? "active" : ""}`}
                        onClick={() => selectSession(s.session_id)}
                      >
                        <span className="chat-session-title">
                          {s.title || s.session_id.slice(0, 24)}
                        </span>
                        {s.background_session && (
                          <span className="chat-session-sub" style={{ color: "var(--accent)", fontSize: "0.68rem" }}>
                            {String(s.background_session.engine)} · {String(s.background_session.status)}
                          </span>
                        )}
                        {s.last_message_preview && (
                          <span className="chat-session-sub">{s.last_message_preview}</span>
                        )}
                        {s.updated_at && (
                          <span className="chat-session-time">{fmtTime(s.updated_at)}</span>
                        )}
                      </button>
                      <button
                        className="session-delete-btn"
                        onClick={e => { e.stopPropagation(); setConfirmDeleteId(s.session_id); }}
                        title="Delete conversation"
                      >
                        ×
                      </button>
                    </>
                  )}
                </div>
              ))}
            </div>
          ))}

          {!groups.length && !isNewChat && (
            <div className="empty" style={{ paddingTop: 32 }}>
              <span className="empty-icon">💬</span>
              {sessionSearch ? "No matches." : "No chats yet."}
            </div>
          )}
        </div>
      </div>

      {/* ════════════════════ Chat main ════════════════════════════════ */}
      <div className="chat-main">

        {/* Header — session ID pill is the key new element */}
        <div className="chat-header">
          <div className="chat-header-info">
            <div className="chat-header-title" style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span>{isNewChat ? "New conversation" : (detailQ.data?.session?.title || "Conversation")}</span>
              {/* Session ID pill — clickable to copy URL */}
              {selectedId && !isNewChat && (
                <button
                  className="session-id-pill"
                  onClick={copySessionUrl}
                  title="Copy session URL"
                >
                  <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                    <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>
                    <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>
                  </svg>
                  {selectedId.slice(0, 8)}…
                </button>
              )}
            </div>
            <div className="chat-header-meta">
              {controls.provider || "—"}{controls.model ? ` · ${controls.model}` : ""}{controls.agent_profile ? ` · ${controls.agent_profile}` : ""}
              {selectedProject ? ` · ${selectedProject.name}` : ""}
              {backgroundSession ? ` · ${backgroundSession.engine}/${backgroundSession.runner_kind} · ${backgroundSession.status}` : ""}
            </div>
          </div>
          <div className="chat-header-actions">
            {canStopActiveTurn && (
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {isStreaming && (
                  <div className="thinking" style={{ gap: 4 }}>
                    <div className="thinking-dot" style={{ width: 6, height: 6 }} />
                    <div className="thinking-dot" style={{ width: 6, height: 6 }} />
                    <div className="thinking-dot" style={{ width: 6, height: 6 }} />
                  </div>
                )}
                {latestEvent && (
                  <span className="stream-status">
                    <span className="stream-status-dot" />
                    {latestEvent.label}
                  </span>
                )}
                {!isStreaming && activeTurn && (
                  <span className="stream-status">
                    <span className="stream-status-dot" />
                    turn {activeTurn.status}
                  </span>
                )}
                <button
                  className="btn btn-danger btn-sm"
                  onClick={stopActiveTurn}
                  title="Stop the active chat turn"
                >
                  Stop
                </button>
              </div>
            )}
            {selectedId && !isNewChat && (
              <button
                className={`btn btn-sm ${showImprovementModal ? "btn-primary" : "btn-ghost"}`}
                onClick={improveSession}
                disabled={canStopActiveTurn || isImproving}
                title="Run the session-scoped conversation improvement loop"
              >
                {isImproving ? "Improving…" : "Improve session"}
              </button>
            )}
            {backgroundSession && backgroundSession.status === "awaiting_approval" && (
              <>
                <button
                  className="btn btn-ghost btn-sm"
                  onClick={() => approveBackgroundMut.mutate()}
                  disabled={approveBackgroundMut.isPending}
                >
                  Approve
                </button>
                <button
                  className="btn btn-ghost btn-sm"
                  onClick={() => resumeBackgroundMut.mutate()}
                  disabled={resumeBackgroundMut.isPending}
                >
                  Resume
                </button>
              </>
            )}
            {backgroundSession && ["queued", "recovering", "failed"].includes(backgroundSession.status) && (
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => resumeBackgroundMut.mutate()}
                disabled={resumeBackgroundMut.isPending}
              >
                Resume
              </button>
            )}
            {backgroundSession && ["queued", "running", "recovering", "awaiting_approval"].includes(backgroundSession.status) && (
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => cancelBackgroundMut.mutate()}
                disabled={cancelBackgroundMut.isPending}
              >
                Cancel
              </button>
            )}
            <button className="btn btn-ghost btn-sm" onClick={() => setInspector(v => !v)} title="Toggle inspector">
              {showInspector ? "Hide tools" : "Show tools"}
            </button>
          </div>
        </div>

        {backgroundSession && (
          <div className="citations" style={{ marginBottom: 12 }}>
            <div className="citations-label">Background Session</div>
            <div className="citations-list">
              <div className="citation-local">status: {backgroundSession.status}</div>
              <div className="citation-local">engine: {backgroundSession.engine} · {backgroundSession.runner_kind}</div>
              {backgroundSession.workspace_id && (
                <div className="citation-local">workspace: {backgroundSession.workspace_id}</div>
              )}
              {backgroundSession.task_graph_id && (
                <div className="citation-local">task graph: {backgroundSession.task_graph_id}</div>
              )}
              {backgroundSession.last_error && (
                <div className="citation-local">error: {backgroundSession.last_error}</div>
              )}
            </div>
          </div>
        )}

        {/* Messages */}
        <div className="chat-messages-wrap">
          <div className="chat-messages" ref={msgsRef} onScroll={onScroll}>

            {isEmptyNewChat && (
              <div className="chat-welcome">
                <img className="chat-welcome-logo" src="/secondbrain-logo-256.png" alt="" aria-hidden="true" />
                <h2 className="chat-welcome-title">How can I help you today?</h2>
                <p className="chat-welcome-sub">
                  Ask, plan, decide, reflect, or execute from one conversation shell.
                </p>
              </div>
            )}

            {messages.map((msg, i) => {
              const isLastStreaming =
                isStreaming && msg.role === "assistant" && i === messages.length - 1;

              if (msg.role === "user") {
                return (
                  <div key={i} className="msg-row">
                    <div className="msg-user">
                      <div className="msg-user-bubble">
                        <MarkdownBlock content={msg.content} />
                      </div>
                    </div>
                    <div className="msg-actions">
                      <button className="btn btn-ghost btn-sm" onClick={() => copyMsg(msg.content)}>Copy</button>
                    </div>
                  </div>
                );
              }

              const showExtra = isLastStreaming;
              const turnSummary = showExtra ? turnSummaryFromStream(streamState) : turnSummaryFromMetadata(msg.metadata);
              const localCits = turnSummary?.localCitations ?? [];
              const webCits   = turnSummary?.webCitations ?? [];
              const usageLabel = usageBadgeText(turnSummary);
              const thinkingTrace = turnSummary?.thinkingText ?? "";
              const reflectionTrace = turnSummary?.reflectionText ?? "";
              const thinkingLive = isLastStreaming && !streamState.completed;

              return (
                <div key={i} className="msg-row">
                  <div className="msg-assistant">
                    <div className="msg-avatar">SB</div>
                    <div className="msg-body">
                      <div className="msg-meta">
                        <span className="msg-sender">SecondBrain</span>
                        {msg.created_at && <span className="msg-time">{fmtTime(msg.created_at)}</span>}
                        {usageLabel && <span className="usage-badge">{usageLabel}</span>}
                      </div>
                      {thinkingTrace && (
                        <ThinkingBlock
                          text={thinkingTrace}
                          label={thinkingLive ? "Thinking…" : "Thinking trace"}
                          streaming={thinkingLive}
                          variant="thinking"
                        />
                      )}
                      {/* Live tool calls during stream */}
                      {showExtra && streamState.liveTools.length > 0 && (
                        <div style={{ marginBottom: 6 }}>
                          {streamState.liveTools.map(t => (
                            <LiveToolCard key={t.toolCallId} tool={t} />
                          ))}
                        </div>
                      )}
                      <MarkdownBlock content={msg.content} />
                      <TurnArtifacts summary={turnSummary} />
                      {isLastStreaming && !streamState.completed && <span className="streaming-cursor" />}
                      {reflectionTrace && (
                        <ThinkingBlock
                          text={reflectionTrace}
                          label="Reflection"
                          streaming={false}
                          variant="reflection"
                        />
                      )}
                      {/* Citations */}
                      {(localCits.length > 0 || webCits.length > 0) && (
                        <div className="citations">
                          <div className="citations-label">Sources</div>
                          <div className="citations-list">
                            {localCits.map((c, ci) => (
                              <div key={ci} className="citation-local">{c}</div>
                            ))}
                            {webCits.map((c, ci) => (
                              <div key={ci} className="citation-web">
                                {c.url
                                  ? <a href={c.url} target="_blank" rel="noreferrer">{c.title || c.url}</a>
                                  : <strong>{c.title}</strong>
                                }
                                {c.snippet && <div className="citation-web-snippet">{c.snippet}</div>}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="msg-actions">
                    <button className="btn btn-ghost btn-sm" onClick={() => copyMsg(msg.content)}>Copy</button>
                  </div>
                </div>
              );
            })}

            {/* Live tool calls before response text */}
            {isStreaming && !streamState.assistantText && streamState.liveTools.length > 0 && (
              <div className="msg-row">
                <div className="msg-assistant">
                  <div className="msg-avatar">SB</div>
                  <div className="msg-body">
                    <LiveTurnTracePanel streamState={streamState} />
                    {streamState.liveTools.map(t => (
                      <LiveToolCard key={t.toolCallId} tool={t} />
                    ))}
                  </div>
                </div>
              </div>
            )}

            {/* Thinking dots + live status (no text, no tools yet) */}
            {showThinking && (
              <div className="msg-row">
                <div className="msg-assistant">
                  <div className="msg-avatar">SB</div>
                  <div className="msg-body">
                    <LiveTurnTracePanel streamState={streamState} />
                  </div>
                </div>
              </div>
            )}

            {!messages.length && !showThinking && !isEmptyNewChat && (
              <div className="empty" style={{ flex: 1, justifyContent: "center" }}>
                <span className="empty-icon">💬</span>
                <span>No messages in this session yet.</span>
              </div>
            )}
          </div>

          {!isNearBottom && (
            <button className="scroll-fab" onClick={() => { msgsRef.current?.scrollTo({ top: msgsRef.current.scrollHeight, behavior: "smooth" }); setNearBottom(true); }}>↓</button>
          )}
        </div>

        {streamState.error && <div className="banner banner-error">{streamState.error}</div>}

        {streamState.approval && (
          <div className="banner banner-warn">
            <h4>Approval required</h4>
            <p>{String(streamState.approval.reason ?? "This turn wants a write-capable tool.")}</p>
            <div className="banner-actions">
              <button className="btn btn-primary btn-sm" onClick={() => approveMut.mutate({ persist: false })} disabled={approveMut.isPending}>Approve once</button>
              <button className="btn btn-ghost btn-sm" onClick={() => approveMut.mutate({ persist: true })} disabled={approveMut.isPending}>Always allow</button>
              <button className="btn btn-danger btn-sm" onClick={() => denyMut.mutate()}>Deny</button>
              {streamState.approval.request_id && (
                <Link className="btn btn-ghost btn-sm" to={`/approvals?id=${encodeURIComponent(String(streamState.approval.request_id))}`}>
                  Review details
                </Link>
              )}
            </div>
          </div>
        )}

        {activePlanArtifact && (
          <div className="banner">
            <h4>Plan ready</h4>
            <p>{String(activePlanArtifact.summary ?? activePlanArtifact.goal ?? "A plan artifact was saved for this session.")}</p>
            <div className="banner-actions">
              <button
                className="btn btn-primary btn-sm"
                type="button"
                onClick={() => send({
                  text: `Apply plan ${String(activePlanArtifact.plan_id ?? "")}`,
                  conversation_mode: "execute",
                  apply_plan_id: String(activePlanArtifact.plan_id ?? ""),
                  permission_mode: "ask",
                  approval_mode: "safe",
                })}
                disabled={isStreaming}
              >
                Apply
              </button>
            </div>
          </div>
        )}

        {/* Composer */}
        <div className="chat-composer">
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
            {CONVERSATION_MODES.map(mode => (
              <button
                key={mode.id}
                className={`btn btn-sm ${conversationMode === mode.id ? "btn-primary" : "btn-ghost"}`}
                onClick={() => setConversationMode(mode.id as ConversationMode)}
                title={mode.hint}
                type="button"
              >
                {mode.label}
              </button>
            ))}
          </div>
          <div className="muted" style={{ fontSize: "0.8rem", marginBottom: 10 }}>
            {CONVERSATION_MODES.find(mode => mode.id === conversationMode)?.hint}
          </div>
          <div className="muted" style={{ fontSize: "0.74rem", marginBottom: 10 }}>
            REPL slash commands work here too: try <code>/help</code>, <code>/status</code>, <code>/web on</code>, or <code>/rename sprint planning</code>.
          </div>
          {showControls && (
            <div className="composer-controls-panel">
              <ProviderModelPicker
                providers={bootstrapQ.data?.runtime.providers ?? []}
                provider={controls.provider}
                model={controls.model}
                compact
                thinkLevel={controls.think_level}
                toolSets={controls.tool_sets}
                webMode={controls.web_mode}
                onProviderChange={(nextProvider, defaultModel) => setControls(c => ({
                  ...c,
                  provider: nextProvider,
                  model: defaultModel,
                }))}
                onModelChange={nextModel => setControls(c => ({ ...c, model: nextModel }))}
              />
              <select className="ctrl-select" value={controls.agent_profile}
                onChange={e => setControls(c => {
                  const profile = profileCatalog.get(e.target.value);
                  if (!profile) return { ...c, agent_profile: e.target.value };
                  return {
                    ...c,
                    agent_profile: profile.name,
                    web_mode: profile.web_mode,
                    top_k: profile.top_k,
                    think_level: profile.think_level,
                    tool_sets: [...profile.tool_sets],
                  };
                })} title="Profile">
                {controls.agent_profile
                  && !(bootstrapQ.data?.runtime.agent_profiles ?? []).some(p => p.name === controls.agent_profile)
                  && <option value={controls.agent_profile}>{controls.agent_profile}</option>}
                {(bootstrapQ.data?.runtime.agent_profiles ?? []).map(p => (
                  <option key={p.name} value={p.name}>{p.name}</option>
                ))}
                {!bootstrapQ.data && !controls.agent_profile && <option value="">profile</option>}
              </select>
              <select
                className="ctrl-select"
                value={controls.project_id}
                onChange={e => setControls(c => ({ ...c, project_id: e.target.value }))}
                title="Project workspace"
              >
                <option value="">project:none</option>
                {(projectsQ.data ?? []).map(project => (
                  <option key={project.project_id} value={project.project_id}>
                    {project.name}
                  </option>
                ))}
              </select>
              <select className="ctrl-select" value={controls.think_level}
                onChange={e => setControls(c => ({ ...c, think_level: e.target.value as ThinkLevel }))} title="Think level">
                <option value="off">think:off</option>
                <option value="low">think:low</option>
                <option value="medium">think:med</option>
                <option value="high">think:high</option>
              </select>
              <select className="ctrl-select" value={controls.permission_mode}
                onChange={e => setControls(c => ({ ...c, permission_mode: e.target.value as PermissionMode }))} title="Permission mode">
                <option value="ask">ask</option>
                <option value="plan">plan</option>
                <option value="auto_edit">auto_edit</option>
                <option value="bypass">bypass</option>
              </select>
              <select className="ctrl-select" value={controls.approval_mode}
                onChange={e => setControls(c => ({ ...c, approval_mode: e.target.value as ApprovalMode }))} title="Approval mode">
                <option value="read_only">approval:read_only</option>
                <option value="safe">approval:safe</option>
                <option value="full">approval:full</option>
              </select>
              <select className="ctrl-select" value={controls.web_mode}
                onChange={e => setControls(c => ({ ...c, web_mode: e.target.value as WebMode }))} title="Web mode">
                <option value="auto">web:auto</option>
                <option value="on">web:on</option>
                <option value="off">web:off</option>
              </select>
              <input
                className="ctrl-input"
                type="number"
                min={1}
                max={50}
                value={controls.top_k}
                onChange={e => setControls(c => ({
                  ...c,
                  top_k: Math.max(1, Math.min(50, Number(e.target.value || 1))),
                }))}
                placeholder="top-k"
                title="Top-k"
              />
              <label className="ctrl-select" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <input
                  type="checkbox"
                  checked={controls.antahkarana_enabled}
                  onChange={e => setControls(c => ({ ...c, antahkarana_enabled: e.target.checked }))}
                  title="Antahkarana runtime responsibilities"
                />
                <span>runtime map</span>
              </label>
              <label className="ctrl-select" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <input
                  type="checkbox"
                  checked={controls.skills_enabled}
                  onChange={e => setControls(c => ({ ...c, skills_enabled: e.target.checked }))}
                  title="Skills routing"
                />
                <span>skills</span>
              </label>
              <label className="ctrl-select" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <input
                  type="checkbox"
                  checked={controls.skills_debug}
                  onChange={e => setControls(c => ({ ...c, skills_debug: e.target.checked }))}
                  title="Skills debug"
                />
                <span>skills debug</span>
              </label>
              {availableToolSets.length > 0 && (
                <div className="ctrl-select" style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span style={{ fontSize: "0.78rem", color: "var(--text-subtle)" }}>tool sets</span>
                  {availableToolSets.map(toolSet => (
                    <label key={toolSet} style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <input
                        type="checkbox"
                        checked={controls.tool_sets.includes(toolSet)}
                        onChange={event => setControls(current => ({
                          ...current,
                          tool_sets: event.target.checked
                            ? [...current.tool_sets, toolSet].sort((a, b) => a.localeCompare(b))
                            : current.tool_sets.filter(value => value !== toolSet),
                        }))}
                        title={`Tool set: ${toolSet}`}
                      />
                      <span>{toolSet}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>
          )}
          <div style={{ display: "flex", gap: 10, alignItems: "flex-end" }}>
            <textarea
              ref={textareaRef}
              value={draft}
              onChange={e => setDraft(e.target.value)}
              onKeyDown={onKey}
              placeholder={isNewChat
                ? `Start in ${CONVERSATION_MODES.find(mode => mode.id === conversationMode)?.label ?? "Ask"} mode…`
                : "Continue the conversation… (Enter to send, Shift+Enter for newline)"}
              disabled={canStopActiveTurn}
              rows={3}
              style={{ flex: 1, resize: "none", minHeight: 72, maxHeight: 200 }}
            />
            <div style={{ display: "flex", flexDirection: "column", gap: 6, flexShrink: 0 }}>
              <button
                className={`btn ${canStopActiveTurn ? "btn-danger" : "btn-primary"}`}
                style={{ height: 40, paddingLeft: 20, paddingRight: 20 }}
                onClick={canStopActiveTurn ? stopActiveTurn : send}
                disabled={!canStopActiveTurn && !draft.trim()}
              >
                {canStopActiveTurn ? "Stop" : "Send"}
              </button>
              <button className={`btn btn-sm ${showControls ? "btn-primary" : "btn-ghost"}`}
                onClick={() => setShowCtrls(v => !v)} style={{ height: 30, fontSize: "0.75rem" }}>
                Advanced
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* ════════════════════ Inspector ════════════════════════════════ */}
      {showInspector && (
        <div className="chat-inspector">
          <div className="chat-inspector-head">
            <h3>Inspector</h3>
            {detailQ.data && (
              <span className="muted" style={{ fontSize: "0.75rem" }}>
                {detailQ.data.stats.tool_call_count} calls
              </span>
            )}
          </div>
          <div className="chat-inspector-body">
            <div className="inspector-tabs">
              {INSPECTOR_TABS.map(tab => (
                <button
                  key={tab.id}
                  type="button"
                  className={inspectorTab === tab.id ? "active" : ""}
                  onClick={() => setInspectorTab(tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            {showInspectorSection("quota") && (
              <QuotaInspectorCard
                quota={activeQuota}
                live={Boolean(isStreaming && streamState.quota)}
              />
            )}

            {showInspectorSection("runtime") && activeTraceSummary && (
              <TraceInspectorCard
                summary={activeTraceSummary}
                live={isStreaming}
              />
            )}

            {/* Session ID card with direct copy */}
            {showInspectorSection("runtime") && selectedId && !isNewChat && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Session ID</span>
                  <button
                    className="btn btn-ghost btn-sm"
                    style={{ fontSize: "0.72rem", padding: "2px 8px" }}
                    onClick={copySessionUrl}
                    title="Copy shareable URL"
                  >
                    Copy URL
                  </button>
                </div>
                <div style={{ padding: "4px 14px 12px" }}>
                  <code style={{ fontSize: "0.72rem", color: "var(--text-muted)", wordBreak: "break-all" }}>
                    {selectedId}
                  </code>
                </div>
              </div>
            )}

            {/* Live stream event log */}
            {showInspectorSection("runtime") && streamState.timeline.length > 0 && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Turn timeline</span>
                  <span className="muted" style={{ fontSize: "0.72rem" }}>{streamState.timeline.length}</span>
                </div>
                <div className="stream-event-log">
                  {streamState.timeline.map((ev, i) => (
                    <div key={i} className="stream-event-row">
                      <span className="stream-event-time">{fmtShort(ev.ts)}</span>
                      <span className={`stream-event-label ${ev.type === "antahkarana" || ev.type === "retrieval" || ev.type === "context_compacted" ? "accent" : ev.type === "approval_required" || ev.type === "context_warning" ? "warn" : ""}`}>
                        {ev.label}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {showInspectorSection("runtime") && effectiveSessionState && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Session runtime</span>
                  <span className="muted" style={{ fontSize: "0.72rem" }}>
                    {String(effectiveSessionState.status ?? "active")}
                  </span>
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    <div className="citation-local">
                      provider: {String((effectiveSessionState.provider ?? controls.provider) || "—")}
                      {String((effectiveSessionState.model ?? controls.model) || "").trim()
                        ? ` · ${String(effectiveSessionState.model ?? controls.model)}`
                        : ""}
                    </div>
                    <div className="citation-local">
                      profile: {String((effectiveSessionState.agent_profile ?? controls.agent_profile) || "—")}
                    </div>
                    {(effectiveSessionState.project_id || controls.project_id) && (
                      <div className="citation-local">
                        project: {String(effectiveSessionState.project_id ?? controls.project_id)}
                      </div>
                    )}
                    <div className="citation-local">
                      web: {String(effectiveSessionState.web_mode ?? controls.web_mode)}
                      {" · "}permission: {String(effectiveSessionState.permission_mode ?? controls.permission_mode)}
                      {" · "}approval: {String(effectiveSessionState.approval_mode ?? controls.approval_mode)}
                    </div>
                    <div className="citation-local">
                      think: {String(effectiveSessionState.think_level ?? controls.think_level)}
                      {" · "}top-k: {String(effectiveSessionState.top_k ?? controls.top_k)}
                    </div>
                    <div className="citation-local">
                      antahkarana: {Boolean(effectiveSessionState.antahkarana_enabled) ? "on" : "off"}
                      {" · "}skills: {Boolean(effectiveSessionState.skills_enabled ?? true) ? "on" : "off"}
                      {Boolean(effectiveSessionState.skills_debug) ? " · debug:on" : ""}
                    </div>
                    {backgroundSession && (
                      <div className="citation-local">
                        engine: {backgroundSession.engine}
                        {" · "}runner: {backgroundSession.runner_kind}
                        {backgroundSession.workspace_id ? ` · workspace ${backgroundSession.workspace_id}` : ""}
                        {backgroundSession.task_graph_id ? ` · graph ${backgroundSession.task_graph_id}` : ""}
                      </div>
                    )}
                    {asStringArray(effectiveSessionState.tool_sets).length > 0 && (
                      <div className="citation-local">
                        tool sets: {asStringArray(effectiveSessionState.tool_sets).join(", ")}
                      </div>
                    )}
                    {asStringArray(effectiveSessionState.instruction_sources).length > 0 && (
                      <div className="citation-local">
                        instructions: {asStringArray(effectiveSessionState.instruction_sources).length}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}

            {showInspectorSection("runtime") && streamState.approval && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Approval</span>
                  <span className="badge badge-pending">waiting</span>
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    <div className="citation-local">
                      request: {String(streamState.approval.request_id ?? "—")}
                    </div>
                    <div className="citation-local">
                      tool: {String(streamState.approval.tool_name ?? "—")}
                    </div>
                    <div className="citation-local">
                      reason: {String(streamState.approval.reason ?? "Approval required")}
                    </div>
                  </div>
                </div>
              </div>
            )}

            {showInspectorSection("context") && skillDecisions.length > 0 && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Skill routing</span>
                  <span className="muted" style={{ fontSize: "0.72rem" }}>
                    {asStringArray(skillExplain?.selected).length} selected
                  </span>
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    {skillDecisions.map(decision => {
                      const skillName = String(decision.skill_name ?? "skill");
                      const selected = Boolean(decision.selected);
                      const score = typeof decision.score === "number"
                        ? decision.score.toFixed(3)
                        : String(decision.score ?? "—");
                      const matchedTriggers = asStringArray(decision.matched_triggers);
                      const matchedKeywords = asStringArray(decision.matched_keywords);
                      const penalties = asStringArray(decision.penalties);
                      return (
                        <div key={skillName} className="citation-local">
                          {selected ? "selected" : "rejected"}: {skillName} · score {score}
                          {matchedTriggers.length > 0 ? ` · triggers ${matchedTriggers.join(", ")}` : ""}
                          {matchedKeywords.length > 0 ? ` · keywords ${matchedKeywords.join(", ")}` : ""}
                          {penalties.length > 0 ? ` · penalties ${penalties.join(", ")}` : ""}
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            )}

            {/* Antahkarana */}
            {showInspectorSection("context") && (streamState.antahkarana || detailQ.data?.cognition) && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Antahkarana Runtime</span>
                  <span className={`badge badge-${String(((streamState.antahkarana ?? detailQ.data?.cognition)?.guardrail_status as Record<string, unknown> | undefined)?.state ?? "clear") === "blocked" ? "error" : "ok"}`}>
                    {String(((streamState.antahkarana ?? detailQ.data?.cognition)?.guardrail_status as Record<string, unknown> | undefined)?.state ?? "clear") === "blocked" ? "blocked" : "clear"}
                  </span>
                </div>
                <div className="inspector-card-body">
                  <pre className="json-block" style={{ margin: 10, borderRadius: 8 }}>
                    {JSON.stringify(streamState.antahkarana ?? detailQ.data?.cognition, null, 2)}
                  </pre>
                </div>
              </div>
            )}

            {showInspectorSection("context") && (streamState.antahkarana || detailQ.data?.cognition) && (
              <div className="inspector-card">
                <div className="inspector-card-header">Guardrails and Runtime Memory</div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    {asRecord((streamState.antahkarana ?? detailQ.data?.cognition)?.guardrail_status)?.state && (
                      <div className="citation-local">
                        guardrail: {String(asRecord((streamState.antahkarana ?? detailQ.data?.cognition)?.guardrail_status)?.state ?? "clear")}
                        {String(asRecord((streamState.antahkarana ?? detailQ.data?.cognition)?.guardrail_status)?.reason ?? "").trim()
                          ? ` · ${String(asRecord((streamState.antahkarana ?? detailQ.data?.cognition)?.guardrail_status)?.reason)}`
                          : ""}
                      </div>
                    )}
                    {asStringArray((streamState.antahkarana ?? detailQ.data?.cognition)?.decision_record_ids).map(item => (
                      <div key={item} className="citation-local">decision: {item}</div>
                    ))}
                    {asStringArray((streamState.antahkarana ?? detailQ.data?.cognition)?.next_actions).slice(0, 3).map(item => (
                      <div key={item} className="citation-local">next: {item}</div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {showInspectorSection("context") && (streamState.retrieval || latestTurnSummary?.contextPack) && (
              <div className="inspector-card">
                <div className="inspector-card-header">Retrieval context</div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 0" }}>
                  <div className="citations-list">
                    <div className="citation-local">
                      local citations: {(streamState.localCitations.length || latestTurnSummary?.localCitations.length || 0)}
                      {" · "}web citations: {(streamState.webCitations.length || latestTurnSummary?.webCitations.length || 0)}
                    </div>
                    {Array.isArray(asRecord(streamState.retrieval?.context_pack ?? latestTurnSummary?.contextPack)?.relevant_facts) && (
                      <div className="citation-local">
                        facts: {Array.isArray(asRecord(streamState.retrieval?.context_pack ?? latestTurnSummary?.contextPack)?.relevant_facts)
                          ? asRecord(streamState.retrieval?.context_pack ?? latestTurnSummary?.contextPack)?.relevant_facts?.length
                          : 0}
                      </div>
                    )}
                  </div>
                </div>
                <div className="inspector-card-body">
                  <pre className="json-block" style={{ margin: 10, borderRadius: 8 }}>
                    {JSON.stringify(streamState.retrieval ?? latestTurnSummary?.contextPack, null, 2)}
                  </pre>
                </div>
              </div>
            )}

            {showInspectorSection("subagents") && checkpointRows.length > 0 && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Checkpoints</span>
                  <span className="muted" style={{ fontSize: "0.72rem" }}>{checkpointRows.length}</span>
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    {checkpointRows.slice(-8).reverse().map((checkpoint, index) => (
                      <div key={`${checkpoint.sequence ?? index}`} className="citation-local">
                        {String(checkpoint.checkpoint_type ?? "checkpoint")}
                        {" · "}{String(checkpoint.status ?? "updated")}
                        {" · "}{String(checkpoint.summary_text ?? "state")}
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {showInspectorSection("subagents") && resumePoints.length > 0 && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Resume points</span>
                  <span className="muted" style={{ fontSize: "0.72rem" }}>{resumePoints.length}</span>
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    {resumePoints.slice(0, 8).map((point, index) => (
                      <div key={`${String(point.event_id ?? point.resume_cursor ?? index)}`} className="resume-point-row">
                        <div>
                          <strong>#{String(point.event_id ?? "—")}</strong>
                          <span>
                            {String(point.checkpoint_type ?? point.type ?? "resume")}
                            {" · "}{String(point.status ?? "ready")}
                            {" · "}{String(point.summary_text ?? "")}
                          </span>
                        </div>
                        <button
                          className="btn btn-ghost btn-sm"
                          disabled={branchBackgroundMut.isPending}
                          onClick={() => {
                            const numericEventId = Number(point.event_id);
                            branchBackgroundMut.mutate({
                              eventId: Number.isFinite(numericEventId) ? numericEventId : undefined,
                              resumeCursor: typeof point.resume_cursor === "string" ? point.resume_cursor : undefined,
                            });
                          }}
                        >
                          Branch
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {showInspectorSection("subagents") && subagentRows.length > 0 && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Subagents</span>
                  <span className="muted" style={{ fontSize: "0.72rem" }}>{subagentRows.length}</span>
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    {subagentRows.slice(0, 8).map((subagent, index) => (
                      <div key={`${String(subagent.agent_id ?? index)}`} className="citation-local">
                        {String(subagent.agent_id ?? "subagent")}
                        {" · "}{String(subagent.status ?? subagent.event_type ?? "updated")}
                        {String(asRecord(subagent.config)?.name ?? "").trim()
                          ? ` · ${String(asRecord(subagent.config)?.name)}`
                          : ""}
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {showInspectorSection("diagnostics") && hasDiagnostics && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Diagnostics</span>
                  <span className="muted" style={{ fontSize: "0.72rem" }}>{diagnosticEventCount}</span>
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    {streamState.toolSelections.slice(-2).map((item, index) => (
                      <div key={`tool-select-${index}`} className="citation-local">
                        tool selection: {String(item.selected_tools ?? "?")}/{String(item.total_tools ?? "?")}
                      </div>
                    ))}
                    {diagnosticToolOutcomes.slice(-3).map((item, index) => (
                      <div key={`tool-outcome-${index}`} className="citation-local">
                        tool {String(item.tool_name ?? "tool")}: {String(item.status ?? "ok")}
                        {String(item.reason ?? item.error ?? "").trim() ? ` · ${String(item.reason ?? item.error)}` : ""}
                      </div>
                    ))}
                    {diagnosticContextWarnings.slice(-2).map((item, index) => (
                      <div key={`context-warning-${index}`} className="citation-local">
                        context {String(item.level ?? "warning")}: {String(item.message ?? "")}
                      </div>
                    ))}
                    {diagnosticContextCompactions.slice(-2).map((item, index) => (
                      <div key={`context-compacted-${index}`} className="citation-local">
                        compacted: {String(item.original_count ?? item.before_messages ?? "?")} → {String(item.compacted_count ?? item.after_messages ?? "?")} · {String(item.tokens_saved ?? "?")} tokens
                      </div>
                    ))}
                    {streamState.stepProgress.slice(-4).map((item, index) => (
                      <div key={`step-progress-${index}`} className="citation-local">
                        step {String(item.step_id ?? "?")} · {String(item.status ?? "updated")} · wave {String(item.wave ?? "?")}
                      </div>
                    ))}
                    {diagnosticPolicyDecisions.slice(-3).map((item, index) => (
                      <div key={`policy-decision-${index}`} className="citation-local">
                        policy {String(item.outcome ?? "observed")}: {String(item.subject ?? "runtime")} · {String(item.reason ?? "")}
                      </div>
                    ))}
                    {streamState.hookEvents.slice(-3).map((item, index) => (
                      <div key={`hook-event-${index}`} className="citation-local">
                        hook {String(item.phase ?? "event")}: {String(item.tool_name ?? item.hook_name ?? "tool")}
                      </div>
                    ))}
                    {streamState.sandboxNotices.slice(-2).map((item, index) => (
                      <div key={`sandbox-notice-${index}`} className="citation-local">
                        sandbox: {String(item.resolved_backend ?? item.isolation ?? "local")} · {String(item.reason ?? "")}
                      </div>
                    ))}
                    {diagnosticTransportDiagnostics.slice(-2).map((item, index) => (
                      <div key={`transport-diag-${index}`} className="citation-local">
                        transport: {String(item.provider_requested ?? "?")} → {String(item.provider_actual ?? "?")}
                        {String(item.reason ?? "").trim() ? ` · ${String(item.reason)}` : ""}
                      </div>
                    ))}
                    {diagnosticLoopWarnings.slice(-2).map((item, index) => (
                      <div key={`loop-warning-${index}`} className="citation-local">
                        loop guard {String(item.status ?? "warning")}: {String(item.signal ?? "runtime")}
                        {String(item.reason ?? "").trim() ? ` · ${String(item.reason)}` : ""}
                      </div>
                    ))}
                  </div>
                  {diagnosticRawEvents.length > 0 && (
                    <pre className="json-block" style={{ marginTop: 10, borderRadius: 8 }}>
                      {JSON.stringify(diagnosticRawEvents.slice(-8), null, 2)}
                    </pre>
                  )}
                </div>
              </div>
            )}

            {/* Tool calls */}
            {showInspectorSection("tools") && (detailQ.data?.tool_calls ?? []).slice(0, 15).map(tc => (
              <ToolCallCard key={tc.id} toolCall={tc} />
            ))}

            {showInspectorSection("quality") && (
              <div className="inspector-card">
                <div className="inspector-card-header row-between">
                  <span>Quality and evals</span>
                  {selectedId && (
                    <button
                      className="btn btn-ghost btn-sm"
                      onClick={improveSession}
                      disabled={isStreaming || isImproving || isNewChat}
                    >
                      {isImproving ? "Improving..." : "Improve"}
                    </button>
                  )}
                </div>
                <div className="inspector-card-body" style={{ padding: "10px 14px 14px" }}>
                  <div className="citations-list">
                    {selectedId ? (
                      <>
                        <div className="citation-local">session: {selectedId}</div>
                        <div className="citation-local">
                          events: {detailQ.data?.stats.event_count ?? 0}
                          {" · "}tools: {detailQ.data?.stats.tool_call_count ?? 0}
                          {" · "}messages: {detailQ.data?.stats.message_count ?? 0}
                        </div>
                        {improvementSummary ? (
                          <div className="citation-local">
                            improvement: {improvementSummary.thresholds_met ? "thresholds met" : "completed"}
                            {improvementBest?.llm_judge_average != null ? ` · judge ${fmtScore(improvementBest.llm_judge_average)}` : ""}
                          </div>
                        ) : (
                          <div className="citation-local">No session improvement run attached yet.</div>
                        )}
                      </>
                    ) : (
                      <div className="citation-local">Select a persisted session to inspect quality receipts.</div>
                    )}
                  </div>
                </div>
              </div>
            )}

            {!selectedId && (
              <div className="empty">
                <span className="empty-icon">🔍</span>
                {isNewChat ? "Send your first message to start tracking." : "Select a session."}
              </div>
            )}
          </div>
        </div>
      )}

      {showImprovementModal && (
        <div className="improvement-modal-backdrop" onClick={() => setShowImprovementModal(false)}>
          <div className="improvement-modal" onClick={e => e.stopPropagation()}>
            <div className="improvement-modal-header">
              <div>
                <div className="improvement-modal-eyebrow">Session Improvement</div>
                <h3>
                  {detailQ.data?.session?.title || selectedId || "Conversation"}
                </h3>
                <div className="improvement-modal-subtle">
                  {improvementBatchId ? `batch ${improvementBatchId}` : "Preparing run"}
                </div>
              </div>
              <button className="btn btn-ghost btn-sm" onClick={() => setShowImprovementModal(false)}>
                Close
              </button>
            </div>

            <div className="improvement-modal-body">
              <div className="improvement-summary-grid">
                <div className="improvement-stat-card">
                  <span className="improvement-stat-label">Route</span>
                  <strong>{improvementSummary?.route ?? "—"}</strong>
                </div>
                <div className="improvement-stat-card">
                  <span className="improvement-stat-label">Baseline</span>
                  <strong>{fmtScore(improvementSummary?.baseline_deterministic_score)}</strong>
                </div>
                <div className="improvement-stat-card">
                  <span className="improvement-stat-label">Best Deterministic</span>
                  <strong>{fmtScore(improvementBest?.deterministic_score)}</strong>
                </div>
                <div className="improvement-stat-card">
                  <span className="improvement-stat-label">Best Judge</span>
                  <strong>{fmtScore(improvementBest?.llm_judge_average)}</strong>
                </div>
              </div>

              {(isImproving || improvementError || improvementSummary) && (
                <div className="improvement-status-row">
                  <span className={`badge badge-${improvementSummary?.thresholds_met ? "ok" : improvementError ? "error" : "pending"}`}>
                    {improvementSummary?.thresholds_met
                      ? "thresholds_met"
                      : improvementError
                        ? "error"
                        : isImproving
                          ? "running"
                          : "completed"}
                  </span>
                  {improvementSummary && (
                    <span className="muted">
                      targets {fmtScore(improvementSummary.metric_threshold)} / {fmtScore(improvementSummary.judge_threshold)}
                    </span>
                  )}
                </div>
              )}

              {improvementError && (
                <div className="banner banner-error" style={{ marginTop: 0 }}>
                  {improvementError}
                </div>
              )}

              {displayedImprovementIterations.length > 0 && (
                <div className="improvement-section">
                  <div className="improvement-section-head">
                    <h4>Iterations</h4>
                    <span className="muted">{displayedImprovementIterations.length}</span>
                  </div>
                  <div className="improvement-iteration-list">
                    {displayedImprovementIterations.map(item => (
                      <div key={`${item.iteration}-${item.run_id}`} className="improvement-iteration-card">
                        <div className="row-between">
                          <strong>Iteration {item.iteration}</strong>
                          <span className={`badge badge-${item.thresholds_met ? "ok" : item.guard_regressed ? "error" : "pending"}`}>
                            {item.status}
                          </span>
                        </div>
                        <div className="improvement-iteration-metrics">
                          <span>deterministic {fmtScore(item.deterministic_score)}</span>
                          <span>judge {fmtScore(item.llm_judge_average)}</span>
                          <span>replay {item.replay_passed == null ? "—" : item.replay_passed ? "pass" : "fail"}</span>
                        </div>
                        {item.judge_scores?.bottleneck && (
                          <div className="muted" style={{ fontSize: "0.78rem" }}>
                            bottleneck: {item.judge_scores.bottleneck}
                          </div>
                        )}
                        {item.notes.length > 0 && (
                          <div className="muted" style={{ fontSize: "0.78rem" }}>
                            {item.notes.join(" · ")}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {improvementSummary?.baseline_judge && (
                <div className="improvement-section">
                  <div className="improvement-section-head">
                    <h4>Judge Summary</h4>
                  </div>
                  <div className="improvement-judge-grid">
                    <span>helpfulness {fmtScore(improvementSummary.baseline_judge.helpfulness)}</span>
                    <span>groundedness {fmtScore(improvementSummary.baseline_judge.groundedness)}</span>
                    <span>tool restraint {fmtScore(improvementSummary.baseline_judge.tool_restraint)}</span>
                    <span>clarity {fmtScore(improvementSummary.baseline_judge.clarity)}</span>
                    <span>overall {fmtScore(improvementSummary.baseline_judge.overall_quality)}</span>
                  </div>
                  {improvementBest?.judge_scores?.rationale && (
                    <p className="muted" style={{ marginTop: 10 }}>
                      {improvementBest.judge_scores.rationale}
                    </p>
                  )}
                </div>
              )}

              {(improvementSummary?.remaining_risks?.length || improvementLog.length > 0) && (
                <div className="improvement-section">
                  <div className="improvement-section-head">
                    <h4>Run Log</h4>
                    <span className="muted">{improvementLog.length}</span>
                  </div>
                  {improvementLog.length > 0 && (
                    <div className="stream-event-log" style={{ paddingLeft: 0, paddingRight: 0 }}>
                      {improvementLog.map((ev, i) => (
                        <div key={`${ev.ts}-${i}`} className="stream-event-row">
                          <span className="stream-event-time">{fmtShort(ev.ts)}</span>
                          <span className={`stream-event-label ${ev.type === "improvement_error" ? "warn" : ev.type === "improvement_completed" ? "accent" : ""}`}>
                            {ev.label}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                  {improvementSummary?.remaining_risks?.length ? (
                    <div className="improvement-risk-list">
                      {improvementSummary.remaining_risks.map(risk => (
                        <div key={risk} className="citation-local">{risk}</div>
                      ))}
                    </div>
                  ) : null}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

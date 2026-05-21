import type { ChatMessage, ChatStreamEnvelope, QuotaPayload } from "../types";

// Event types this client explicitly handles in reduceStreamEvent.
// Unknown types trigger a console.warn so gaps are caught during development.
// Exported so App.tsx can diff against the server contract on startup.
export const HANDLED_EVENT_TYPES = new Set([
  "session", "session_state", "session_checkpoint", "policy_decision", "plan_artifact", "plan_applied", "hook_event", "sandbox_notice", "transport_diagnostic", "loop_warning", "subagent_event", "turn_start", "turn_start_tools", "token", "response",
  "thinking", "reflection",
  "tool_call", "tool_result", "tool_outcome", "tool_batch", "tool_selected",
  "tool_validation_error", "context_warning", "context_compacted", "step_progress",
  "usage", "retrieval", "antahkarana",
  "approval_required", "approval_applied",
  "turn_end", "completed", "error",
]);

export interface LiveToolCall {
  toolCallId: string;
  name: string;
  arguments: unknown;
  result?: unknown;
  outcome?: Record<string, unknown>;
  status: "pending" | "ok" | "error" | "timeout" | "denied" | "artifact";
}

export interface WebCitation {
  title: string;
  url?: string;
  snippet?: string;
}

export interface StreamEvent {
  ts: string;
  type: string;
  label: string;
  payload: Record<string, unknown>;
}

export interface ChatStreamState {
  sessionId: string | null;
  assistantText: string;
  thinkingText: string;
  reflection: string;
  liveTools: LiveToolCall[];
  localCitations: string[];
  webCitations: WebCitation[];
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheCreationTokens: number;
  costUsd: number | null;
  usageAvailable: boolean | null;
  quota: QuotaPayload | null;
  selectedSkills: string[];
  skillExplain: Record<string, unknown> | null;
  antahkarana: Record<string, unknown> | null;
  retrieval: Record<string, unknown> | null;
  approval: Record<string, unknown> | null;
  approvalApplied: Record<string, unknown> | null;
  planArtifact: Record<string, unknown> | null;
  planApplied: Record<string, unknown> | null;
  sessionState: Record<string, unknown> | null;
  checkpoints: Record<string, unknown>[];
  policyDecisions: Record<string, unknown>[];
  hookEvents: Record<string, unknown>[];
  sandboxNotices: Record<string, unknown>[];
  transportDiagnostics: Record<string, unknown>[];
  loopWarnings: Record<string, unknown>[];
  subagentEvents: Record<string, unknown>[];
  timeline: StreamEvent[];
  toolBatches: Record<string, unknown>[];
  contextWarnings: Record<string, unknown>[];
  contextCompactions: Record<string, unknown>[];
  toolValidationErrors: Record<string, unknown>[];
  toolSelections: Record<string, unknown>[];
  stepProgress: Record<string, unknown>[];
  rawDiagnosticEvents: ChatStreamEnvelope[];
  completed: boolean;
  error: string | null;
}

export function createInitialStreamState(sessionId?: string | null): ChatStreamState {
  return {
    sessionId: sessionId ?? null,
    assistantText: "",
    thinkingText: "",
    reflection: "",
    liveTools: [],
    localCitations: [],
    webCitations: [],
    inputTokens: 0,
    outputTokens: 0,
    cacheReadTokens: 0,
    cacheCreationTokens: 0,
    costUsd: null,
    usageAvailable: null,
    quota: null,
    selectedSkills: [],
    skillExplain: null,
    antahkarana: null,
    retrieval: null,
    approval: null,
    approvalApplied: null,
    planArtifact: null,
    planApplied: null,
    sessionState: null,
    checkpoints: [],
    policyDecisions: [],
    hookEvents: [],
    sandboxNotices: [],
    transportDiagnostics: [],
    loopWarnings: [],
    subagentEvents: [],
    timeline: [],
    toolBatches: [],
    contextWarnings: [],
    contextCompactions: [],
    toolValidationErrors: [],
    toolSelections: [],
    stepProgress: [],
    rawDiagnosticEvents: [],
    completed: false,
    error: null,
  };
}

function payloadRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function payloadText(value: unknown): string {
  return String(value ?? "").trim();
}

function toolCallIdFromPayload(payload: Record<string, unknown>, fallbackName = "tool"): string {
  const direct = String(payload.tool_call_id ?? payload.id ?? "").trim();
  if (direct) return direct;
  return `${fallbackName}:unknown`;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function appendTraceText(current: string, value: unknown): string {
  const next = String(value ?? "");
  if (!next) return current;
  if (!current) return next;
  return `${current}${current.endsWith("\n") ? "" : "\n\n"}${next}`;
}

function mergeTraceText(current: string, value: unknown): string {
  const next = String(value ?? "");
  if (!next) return current;
  if (!current) return next;
  if (current === next || current.includes(next)) return current;
  if (next.includes(current)) return next;
  return appendTraceText(current, next);
}

function usageAvailableFromPayload(
  payload: Record<string, unknown>,
  fallback: boolean | null,
): boolean | null {
  return Object.prototype.hasOwnProperty.call(payload, "usage_available")
    ? Boolean(payload.usage_available)
    : fallback;
}

function quotaHasEnvelope(payload: Record<string, unknown>): boolean {
  return ["policy", "ledger", "budget", "decision"].some(key => key in payload);
}

function payloadHasQuotaBudget(payload: Record<string, unknown>): boolean {
  return [
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "total_tokens",
    "cost_usd",
    "estimated_cost_usd",
    "usage_available",
    "max_session_tokens",
    "remaining_session_tokens",
    "max_cost_usd",
    "remaining_cost_usd",
    "context_usage_pct",
    "max_context_usage_pct",
  ].some(key => key in payload);
}

function quotaFromEventPayload(
  payload: Record<string, unknown>,
  fallback: QuotaPayload | null,
): QuotaPayload | null {
  const explicitQuota = asRecord(payload.quota);
  if (explicitQuota) {
    return normalizeQuotaPayload(explicitQuota, payloadHasQuotaBudget(payload) ? payload : undefined) ?? fallback;
  }
  if (payloadHasQuotaBudget(payload)) {
    return normalizeQuotaPayload(payload) ?? fallback;
  }
  return fallback;
}

export function normalizeQuotaPayload(
  value: unknown,
  usageFallback?: Record<string, unknown>,
): QuotaPayload | null {
  const payload = asRecord(value);
  const fallback = asRecord(usageFallback);
  if (!payload && !fallback) return null;

  if (payload && quotaHasEnvelope(payload)) {
    const budget = asRecord(payload.budget) ?? asRecord(asRecord(payload.decision)?.budget) ?? fallback;
    return {
      policy: asRecord(payload.policy) ?? undefined,
      ledger: (asRecord(payload.ledger) as QuotaPayload["ledger"] | null) ?? undefined,
      budget: (budget as QuotaPayload["budget"] | null) ?? undefined,
      decision: (asRecord(payload.decision) as QuotaPayload["decision"] | null) ?? undefined,
    };
  }

  return {
    budget: (payload ?? fallback) as QuotaPayload["budget"],
  };
}

function appendTimeline(state: ChatStreamState, event: ChatStreamEnvelope): ChatStreamState {
  const label = eventLabel(event);
  if (!label || event.type === "token" || event.type === "response") return state;
  return {
    ...state,
    timeline: [
      ...state.timeline,
      {
        ts: new Date().toISOString(),
        type: event.type,
        label,
        payload: event.payload,
      },
    ],
  };
}

function updateLiveTool(
  state: ChatStreamState,
  toolCallId: string,
  updater: (tool: LiveToolCall | null) => LiveToolCall,
): ChatStreamState {
  let matched = false;
  const liveTools = state.liveTools.map(tool => {
    if (tool.toolCallId !== toolCallId) return tool;
    matched = true;
    return updater(tool);
  });
  return {
    ...state,
    liveTools: matched ? liveTools : [...liveTools, updater(null)],
  };
}

export function reduceStreamEvent(state: ChatStreamState, event: ChatStreamEnvelope): ChatStreamState {
  const withTimeline = appendTimeline(state, event);
  switch (event.type) {
    case "session":
      return { ...withTimeline, sessionId: String(event.payload.session_id ?? state.sessionId ?? "") };
    case "turn_start":
      return withTimeline;
    case "turn_start_tools":
      return withTimeline;
    case "session_state":
      return { ...withTimeline, sessionState: event.payload };
    case "session_checkpoint":
      return { ...withTimeline, checkpoints: [...state.checkpoints, event.payload] };
    case "policy_decision":
      return {
        ...withTimeline,
        policyDecisions: [...state.policyDecisions, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "hook_event":
      return {
        ...withTimeline,
        hookEvents: [...state.hookEvents, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "sandbox_notice":
      return {
        ...withTimeline,
        sandboxNotices: [...state.sandboxNotices, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "transport_diagnostic":
      return {
        ...withTimeline,
        transportDiagnostics: [...state.transportDiagnostics, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "loop_warning":
      return {
        ...withTimeline,
        loopWarnings: [...state.loopWarnings, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "subagent_event":
      return {
        ...withTimeline,
        subagentEvents: [...state.subagentEvents, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "token":
      return { ...state, assistantText: `${state.assistantText}${String(event.payload.text ?? "")}` };
    case "response": {
      const nextText = String(event.payload.text ?? "").trim();
      return { ...state, assistantText: nextText || state.assistantText };
    }
    case "thinking":
      return { ...withTimeline, thinkingText: appendTraceText(state.thinkingText, event.payload.text) };
    case "reflection":
      return { ...withTimeline, reflection: appendTraceText(state.reflection, event.payload.text) };
    case "usage":
      return {
        ...withTimeline,
        inputTokens: Number(event.payload.input_tokens ?? state.inputTokens),
        outputTokens: Number(event.payload.output_tokens ?? state.outputTokens),
        cacheReadTokens: Number(
          event.payload.cache_read_tokens
            ?? event.payload.cache_read_input_tokens
            ?? state.cacheReadTokens,
        ),
        cacheCreationTokens: Number(
          event.payload.cache_creation_tokens
            ?? event.payload.cache_creation_input_tokens
            ?? state.cacheCreationTokens,
        ),
        costUsd: event.payload.cost_usd != null || event.payload.estimated_cost_usd != null
          ? Number(event.payload.cost_usd ?? event.payload.estimated_cost_usd)
          : state.costUsd,
        usageAvailable: usageAvailableFromPayload(event.payload, state.usageAvailable),
        quota: quotaFromEventPayload(event.payload, state.quota),
      };
    case "tool_call": {
      const toolCallId = toolCallIdFromPayload(event.payload, String(event.payload.name ?? "tool"));
      const newTool: LiveToolCall = {
        toolCallId,
        name: String(event.payload.name ?? "tool"),
        arguments: event.payload.arguments ?? {},
        status: "pending",
      };
      return updateLiveTool(withTimeline, toolCallId, current => ({
        ...(current ?? newTool),
        ...newTool,
      }));
    }
    case "tool_result": {
      const toolCallId = toolCallIdFromPayload(event.payload, String(event.payload.name ?? "tool"));
      const nextStatus = typeof event.payload.result === "object"
        && event.payload.result !== null
        && "error" in event.payload.result
        ? "error"
        : "ok";
      return updateLiveTool(withTimeline, toolCallId, current => ({
        toolCallId,
        name: String(event.payload.name ?? current?.name ?? "tool"),
        arguments: current?.arguments ?? {},
        outcome: current?.outcome,
        result: event.payload.result,
        status: nextStatus,
      }));
    }
    case "tool_outcome": {
      const toolCallId = toolCallIdFromPayload(event.payload, String(event.payload.tool_name ?? "tool"));
      const rawStatus = String(event.payload.status ?? "ok");
      const status = rawStatus === "timeout" || rawStatus === "denied" || rawStatus === "artifact" || rawStatus === "error"
        ? rawStatus
        : "ok";
      return updateLiveTool(withTimeline, toolCallId, current => ({
        toolCallId,
        name: String(event.payload.tool_name ?? current?.name ?? "tool"),
        arguments: current?.arguments ?? {},
        result: event.payload.result ?? current?.result,
        outcome: event.payload,
        status,
      }));
    }
    case "tool_batch":
      return {
        ...withTimeline,
        toolBatches: [...state.toolBatches, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "tool_selected":
      return {
        ...withTimeline,
        toolSelections: [...state.toolSelections, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "tool_validation_error":
      return {
        ...withTimeline,
        toolValidationErrors: [...state.toolValidationErrors, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "context_warning":
      return {
        ...withTimeline,
        contextWarnings: [...state.contextWarnings, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "context_compacted":
      return {
        ...withTimeline,
        contextCompactions: [...state.contextCompactions, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "step_progress":
      return {
        ...withTimeline,
        stepProgress: [...state.stepProgress, event.payload],
        rawDiagnosticEvents: [...state.rawDiagnosticEvents, event],
      };
    case "antahkarana":
      return { ...withTimeline, antahkarana: event.payload };
    case "retrieval":
      return { ...withTimeline, retrieval: event.payload };
    case "approval_required":
      return { ...withTimeline, approval: event.payload };
    case "approval_applied":
      return { ...withTimeline, approvalApplied: event.payload, approval: null };
    case "plan_artifact":
      return { ...withTimeline, planArtifact: event.payload };
    case "plan_applied":
      return { ...withTimeline, planApplied: event.payload };
    case "turn_end":
      return withTimeline;
    case "completed": {
      const local = (event.payload.local_citations as string[] | undefined) ?? state.localCitations;
      const web = (event.payload.web_citations as WebCitation[] | undefined) ?? state.webCitations;
      const inTok = Number(event.payload.input_tokens ?? state.inputTokens);
      const outTok = Number(event.payload.output_tokens ?? state.outputTokens);
      const cacheRead = Number(
        event.payload.cache_read_tokens
          ?? event.payload.cache_read_input_tokens
          ?? state.cacheReadTokens,
      );
      const cacheCreation = Number(
        event.payload.cache_creation_tokens
          ?? event.payload.cache_creation_input_tokens
          ?? state.cacheCreationTokens,
      );
      const completedText = String(event.payload.text ?? "").trim();
      return {
        ...withTimeline,
        assistantText: completedText || state.assistantText,
        localCitations: local,
        webCitations: web,
        inputTokens: inTok || state.inputTokens,
        outputTokens: outTok || state.outputTokens,
        cacheReadTokens: cacheRead || state.cacheReadTokens,
        cacheCreationTokens: cacheCreation || state.cacheCreationTokens,
        thinkingText: mergeTraceText(state.thinkingText, event.payload.thinking_text),
        reflection: mergeTraceText(state.reflection, event.payload.reflection_text),
        costUsd: event.payload.cost_usd != null || event.payload.estimated_cost_usd != null
          ? Number(event.payload.cost_usd ?? event.payload.estimated_cost_usd)
          : state.costUsd,
        usageAvailable: usageAvailableFromPayload(event.payload, state.usageAvailable),
        quota: quotaFromEventPayload(event.payload, state.quota),
        selectedSkills: (event.payload.selected_skills as string[] | undefined) ?? state.selectedSkills,
        skillExplain: (event.payload.skill_explain as Record<string, unknown> | undefined) ?? state.skillExplain,
        retrieval: event.payload.context_pack
          ? {
              ...(state.retrieval ?? {}),
              context_pack: event.payload.context_pack,
              local_citations: local,
              web_citations: web,
            }
          : state.retrieval,
        approval: null,
        planArtifact: (event.payload.plan_artifact as Record<string, unknown> | undefined) ?? state.planArtifact,
        planApplied: (event.payload.plan_applied as Record<string, unknown> | undefined) ?? state.planApplied,
        completed: true,
      };
    }
    case "error":
      return { ...withTimeline, error: String(event.payload.message ?? "Unknown error"), completed: true };
    default:
      if (!HANDLED_EVENT_TYPES.has(event.type)) {
        console.warn("[stream] unhandled event type — update reduceStreamEvent:", event.type, event.payload);
      }
      return state;
  }
}

/** Derive a human-readable one-liner for a stream event */
export function eventLabel(event: ChatStreamEnvelope): string | null {
  const p = event.payload;
  switch (event.type) {
    case "session": return `Session ${String(p.session_id ?? "").slice(0, 8)}… assigned`;
    case "turn_start": return `Turn ${String(p.turn_number ?? "?")} started`;
    case "turn_start_tools": return `Tool loop started with ${String(p.tool_count ?? "?")} tool${Number(p.tool_count ?? 0) === 1 ? "" : "s"}`;
    case "turn_end": return "Turn ended";
    case "retrieval": {
      const chunks = (p.chunks as unknown[])?.length ?? p.chunk_count ?? p.top_k;
      return chunks != null ? `Retrieved ${chunks} context chunks` : "Retrieval complete";
    }
    case "antahkarana": {
      const summary = payloadRecord(p.cognition_summary);
      const headline = payloadText(summary.headline);
      if (p.blocked) {
        return headline ? `Antahkarana guard blocked: ${headline}` : "Antahkarana guard blocked";
      }
      return headline
        ? `Antahkarana runtime checked: ${headline}`
        : "Antahkarana runtime responsibilities checked";
    }
    case "approval_required": return `Approval required: ${String(p.tool_name ?? p.reason ?? "tool call")}`;
    case "approval_applied": return `Approval applied: ${String(p.tool_name ?? "request")}`;
    case "plan_artifact": return `Plan saved: ${String(p.plan_id ?? "latest")}`;
    case "plan_applied": return `Plan applied: ${String(p.plan_id ?? "latest")}`;
    case "session_state": return `Session ${String(p.status ?? "updated")}`;
    case "session_checkpoint": return `Checkpoint: ${String(p.summary_text ?? p.checkpoint_type ?? "state")}`;
    case "policy_decision": return `Policy ${String(p.outcome ?? "observed")}: ${String(p.subject ?? "runtime")}`;
    case "hook_event": return `Hook ${String(p.phase ?? "event")}: ${String(p.tool_name ?? p.hook_name ?? "tool")}`;
    case "sandbox_notice": return `Sandbox: ${String(p.resolved_backend ?? p.isolation ?? "local")}`;
    case "transport_diagnostic": return `Transport ${String(p.status ?? "observed")}: ${String(p.provider_actual ?? p.kind ?? "runtime")}`;
    case "loop_warning": return `Loop guard ${String(p.status ?? "warning")}: ${String(p.signal ?? "runtime")}`;
    case "subagent_event": return `Subagent ${String(p.status ?? p.event_type ?? "updated")}: ${String(p.agent_id ?? "worker")}`;
    case "completed": return "Response complete";
    case "error": return `Error: ${String(p.message ?? "unknown")}`;
    case "thinking": return `Thinking (${String(p.text ?? "").length} chars)`;
    case "reflection": return `Reflection: ${String(p.text ?? "").slice(0, 60)}`;
    case "usage": {
      const cost = p.cost_usd ?? p.estimated_cost_usd;
      const costText = cost != null ? ` · $${Number(cost).toFixed(4)}` : "";
      return `Usage: ${p.input_tokens ?? "?"}→${p.output_tokens ?? "?"} tokens${costText}`;
    }
    case "tool_call": return `Tool called: ${String(p.name ?? p.tool_name ?? "tool")}`;
    case "tool_result": return `Tool result: ${String(p.name ?? p.tool_name ?? "tool")}`;
    case "tool_outcome": return `${String(p.tool_name ?? "tool")} → ${String(p.status ?? "ok")}`;
    case "tool_batch": return `${Number(p.tool_count ?? 0)} tool${Number(p.tool_count ?? 0) === 1 ? "" : "s"} in ${Boolean(p.parallel) ? "parallel" : "sequence"}`;
    case "tool_selected": return `Tool selection ${String(p.selected_tools ?? "?")}/${String(p.total_tools ?? "?")}`;
    case "tool_validation_error": return `Validation failed for ${String(p.tool_name ?? "tool")}`;
    case "context_warning": return `Context ${String(p.level ?? "warning")}: ${String(p.message ?? "").slice(0, 80)}`;
    case "context_compacted": return `Compacted context (${String(p.tokens_saved ?? "?")} tokens saved)`;
    case "step_progress": return `Step ${String(p.step_id ?? "?")} ${String(p.status ?? "updated")}`;
    default: return null;
  }
}

export function mergeMessages(messages: ChatMessage[], userText: string, stream: ChatStreamState) {
  const next = [...messages, { role: "user", content: userText }];
  if (stream.assistantText || stream.error || stream.approval) {
    next.push({
      role: "assistant",
      content:
        stream.error ??
        (stream.assistantText || "Approval required to continue this turn."),
    });
  }
  return next;
}

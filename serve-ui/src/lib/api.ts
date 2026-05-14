import type {
  ApprovalRequest,
  AgentHealthSnapshot,
  AgentHealthPolicy,
  AgentHealthStreamEnvelope,
  BackgroundSessionDetail,
  BackgroundSessionRecord,
  ChatSendRequest,
  ChatSessionDetail,
  ChatStreamEnvelope,
  CliSchema,
  CognitionSummary,
  ContentArtifactDetail,
  ContentArtifactSummary,
  ContentCommitSummary,
  ContentValidationResult,
  ContentVersionResponse,
  ContextBudgetActionResponse,
  ContextPackDetail,
  ContextPackSummary,
  DecisionDetail,
  DecisionSummary,
  HomeSummary,
  ImprovementRunReport,
  ImprovementSessionRunRequest,
  ImprovementStreamEnvelope,
  KnowledgeConvertResponse,
  KnowledgeConvertTarget,
  KnowledgeItemDetail,
  ModelDeveloperDiagnostics,
  PermissionExplanation,
  PolicySimulation,
  ProviderModelCatalog,
  ProjectDetail,
  ProjectSummary,
  PrivacyAudit,
  QualityGateDecision,
  QualityRunDetail,
  QualityRunSummary,
  QualitySuiteSummary,
  QualitySummaryResponse,
  SearchResultItem,
  SuperpowersStatus,
  TaskDetail,
  TaskSummary,
  UiBootstrap,
  WorkforceDashboard,
  WorkforceAuthoringPayload,
  WorkforceCapabilities,
  WorkforceDetail,
  WorkforceLesson,
  WorkforceProposal,
  WorkforceRunRecord,
  WorkforceSummary,
  WorkforceTemplate,
  WorkforceValidationResult,
  WorkPlanSummary,
  WorkSummary,
} from "../types";

export const TOKEN_KEY = "sb_token";
export const TOKEN_STORAGE_KEY = "sb_token_storage";
type TokenStorageMode = "session" | "local";

export class ApiError extends Error {
  status: number;
  body: string;

  constructor(message: string, status: number, body: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

export function extractServeToken(input: string): string {
  let token = String(input ?? "").trim();
  if (!token) return "";
  token = token.replace(/^Bearer\s+/i, "").trim();
  try {
    const parsed = JSON.parse(token) as unknown;
    if (typeof parsed === "string") return parsed.trim();
    if (parsed && typeof parsed === "object" && "token" in parsed) {
      return String((parsed as { token?: unknown }).token ?? "").trim();
    }
  } catch {
    /* fall through to copied JSON-line and quoted-token handling */
  }
  const match = token.match(/"token"\s*:\s*"((?:\\.|[^"\\])*)"/);
  if (match) {
    try {
      return JSON.parse(`"${match[1]}"`).trim();
    } catch {
      return match[1].trim();
    }
  }
  if (token.length >= 2 && token[0] === token[token.length - 1] && ["\"", "'"].includes(token[0])) {
    return token.slice(1, -1).trim();
  }
  return token;
}

function tokenStorage(mode: TokenStorageMode): Storage {
  return mode === "local" ? window.localStorage : window.sessionStorage;
}

function getTokenStorageMode(): TokenStorageMode {
  return window.localStorage.getItem(TOKEN_STORAGE_KEY) === "local" ? "local" : "session";
}

export function getStoredServeToken(): string {
  const mode = getTokenStorageMode();
  const preferred = tokenStorage(mode);
  const fallback = mode === "local" ? window.sessionStorage : window.localStorage;
  const raw = preferred.getItem(TOKEN_KEY) ?? fallback.getItem(TOKEN_KEY) ?? "";
  const normalized = extractServeToken(raw);
  if (normalized && normalized !== raw) {
    preferred.setItem(TOKEN_KEY, normalized);
    fallback.removeItem(TOKEN_KEY);
  }
  return normalized;
}

export function setStoredServeToken(token: string, options: { remember?: boolean } = {}): string {
  const normalized = extractServeToken(token);
  if (normalized) {
    const mode: TokenStorageMode = options.remember ? "local" : "session";
    tokenStorage(mode).setItem(TOKEN_KEY, normalized);
    tokenStorage(mode === "local" ? "session" : "local").removeItem(TOKEN_KEY);
    window.localStorage.setItem(TOKEN_STORAGE_KEY, mode);
  }
  return normalized;
}

export function clearStoredServeToken() {
  window.sessionStorage.removeItem(TOKEN_KEY);
  window.localStorage.removeItem(TOKEN_KEY);
  window.localStorage.removeItem(TOKEN_STORAGE_KEY);
}

export function isAuthError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401;
}

async function fetchWithAuth(input: RequestInfo | URL, init?: RequestInit) {
  const headers = new Headers(init?.headers ?? {});
  const token = getStoredServeToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const response = await fetch(input, { ...init, headers });
  return response;
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetchWithAuth(path, init);
  if (!response.ok) {
    const detail = await response.text();
    throw new ApiError(detail || `Request failed: ${response.status}`, response.status, detail);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  const body = await response.text();
  if (!body.trim()) {
    return undefined as T;
  }
  return JSON.parse(body) as T;
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  return apiFetch<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function apiDelete<T>(path: string, body: unknown): Promise<T> {
  return apiFetch<T>(path, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function streamJsonEvents<T extends { type: string; payload: Record<string, unknown> }>(
  path: string,
  body: unknown,
  onEvent: (event: T) => void,
  init?: RequestInit,
): Promise<void> {
  const response = await fetchWithAuth(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    ...init,
  });
  return consumeJsonEventStream(response, onEvent);
}

export async function streamJsonEventsGet<T extends { type: string; payload: Record<string, unknown> }>(
  path: string,
  onEvent: (event: T) => void,
  init?: RequestInit,
): Promise<void> {
  const response = await fetchWithAuth(path, {
    method: "GET",
    ...init,
  });
  return consumeJsonEventStream(response, onEvent);
}

async function consumeJsonEventStream<T extends { type: string; payload: Record<string, unknown> }>(
  response: Response,
  onEvent: (event: T) => void,
): Promise<void> {
  if (!response.ok || !response.body) {
    const detail = await response.text();
    throw new ApiError(detail || `Streaming request failed: ${response.status}`, response.status, detail);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const dispatchBlock = (block: string) => {
    const data = block
      .split(/\r?\n/)
      .filter(line => line.startsWith("data:"))
      .map(line => line.slice(5).replace(/^ /, ""))
      .join("\n")
      .trim();
    if (!data) return;
    onEvent(JSON.parse(data) as T);
  };
  const drain = (flush = false) => {
    let match = buffer.match(/\r?\n\r?\n/);
    while (match?.index !== undefined) {
      const block = buffer.slice(0, match.index);
      buffer = buffer.slice(match.index + match[0].length);
      dispatchBlock(block);
      match = buffer.match(/\r?\n\r?\n/);
    }
    if (flush && buffer.trim()) {
      dispatchBlock(buffer);
      buffer = "";
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    drain();
  }
  buffer += decoder.decode();
  drain(true);
}

export interface WikiPageSummary {
  slug: string;
  title: string;
  type: string;
  tags: string[];
  sources: string[];
  body: string;
  created_at: string;
  updated_at: string;
}

export interface PluginCapabilityStatus {
  capability_id: string;
  name: string;
  kind: string;
  safety_class: string;
  side_effect: string;
  tool_id: string;
  approval_required: boolean;
}

export interface PluginStatusItem {
  plugin_id: string;
  name: string;
  provider: string;
  categories: string[];
  enabled: boolean;
  capability_count: number;
  external_write_count: number;
  setup_hint?: string;
  capabilities: PluginCapabilityStatus[];
}

export interface PluginsStatusResponse {
  count: number;
  plugins: PluginStatusItem[];
  connectors: Record<string, Record<string, unknown>>;
}

export const api = {
  bootstrap: () => apiFetch<UiBootstrap>("/ui/bootstrap"),
  pluginsStatus: () => apiFetch<PluginsStatusResponse>("/plugins/status"),
  homeSummary: () => apiFetch<HomeSummary>("/home/summary"),
  cognitionSummary: () => apiFetch<CognitionSummary>("/cognition/summary"),
  qualitySummary: () => apiFetch<QualitySummaryResponse>("/quality/summary"),
  qualityRuns: () => apiFetch<{ runs: QualityRunSummary[] }>("/quality/runs?limit=50"),
  qualityRun: (qualityRunId: string) =>
    apiFetch<QualityRunDetail>(`/quality/runs/${encodeURIComponent(qualityRunId)}`),
  qualitySuites: () => apiFetch<{ suites: QualitySuiteSummary[] }>("/quality/suites"),
  qualityGate: (surface = "all") =>
    apiFetch<QualityGateDecision>(`/quality/gates/latest?surface=${encodeURIComponent(surface)}`),
  sessions: () => apiFetch<{ sessions: Array<Record<string, unknown>> }>("/chat/sessions?limit=80"),
  sessionDetail: (sessionId: string) =>
    apiFetch<ChatSessionDetail>(`/chat/sessions/${encodeURIComponent(sessionId)}`),
  sendChat: (
    payload: ChatSendRequest,
    onEvent: (event: ChatStreamEnvelope) => void,
    init?: RequestInit,
  ) =>
    streamJsonEvents<ChatStreamEnvelope>("/chat/send", payload, onEvent, init),
  resumeChat: (
    requestId: string,
    onEvent: (event: ChatStreamEnvelope) => void,
    init?: RequestInit,
  ) =>
    streamJsonEvents<ChatStreamEnvelope>(`/chat/approvals/${encodeURIComponent(requestId)}/resume`, { stream: true }, onEvent, init),
  cancelChatTurn: (sessionId: string) =>
    apiPost<{ cancelled: boolean; status: string; session_id: string; turn_id?: string; reason?: string }>(
      `/chat/sessions/${encodeURIComponent(sessionId)}/cancel`,
      {},
    ),
  runSessionImprovement: (
    payload: ImprovementSessionRunRequest,
    onEvent: (event: ImprovementStreamEnvelope) => void,
  ) => streamJsonEvents<ImprovementStreamEnvelope>("/improvement/conversations/session/run", payload, onEvent),
  improvementReport: (batchId: string) =>
    apiFetch<ImprovementRunReport>(`/improvement/conversations/reports/${encodeURIComponent(batchId)}`),
  approve: (
    requestId: string,
    options?: {
      persistRule?: boolean;
      scope?: "agent" | "person" | "global";
    },
  ) =>
    apiPost<{ ok: boolean }>(`/approvals/${encodeURIComponent(requestId)}/approve`, {
      scope: options?.scope ?? "person",
      persist_rule: options?.persistRule ?? false,
    }),
  approval: (requestId: string) =>
    apiFetch<{ approval: ApprovalRequest }>(`/approvals/${encodeURIComponent(requestId)}`),
  deny: (requestId: string, scope: "agent" | "person" | "global" = "person") =>
    apiPost<{ ok: boolean }>(`/approvals/${encodeURIComponent(requestId)}/deny`, {
      scope,
      persist_rule: false,
    }),
  approvals: (status = "pending") =>
    apiFetch<{ approvals: ApprovalRequest[] }>(`/approvals?status=${encodeURIComponent(status)}`),
  runs: () => apiFetch<{ runs: Array<Record<string, unknown>> }>("/runs?limit=50"),
  runDetail: (runId: string) => apiFetch<Record<string, unknown>>(`/runs/${encodeURIComponent(runId)}`),
  traceDetail: (traceId: string) =>
    apiFetch<{ trace: Record<string, unknown>; tool_calls: Array<Record<string, unknown>> }>(
      `/traces/${encodeURIComponent(traceId)}`,
    ),
  search: (query: string, sources: string[]) =>
    apiPost<{ results: SearchResultItem[] }>("/search", { query, top_k: 12, sources }),
  item: (itemId: string) => apiFetch<KnowledgeItemDetail>(`/items/${encodeURIComponent(itemId)}`),
  knowledgeConvert: (body: { item_id: string; target: KnowledgeConvertTarget; title?: string }) =>
    apiPost<KnowledgeConvertResponse>("/knowledge/convert", body),
  automations: () => apiFetch<{ automations: Array<Record<string, unknown>> }>("/automations?limit=50"),
  automation: (id: string) => apiFetch<Record<string, unknown>>(`/automations/${encodeURIComponent(id)}`),
  automationRun: (id: string) => apiPost(`/automations/${encodeURIComponent(id)}/run`, { dry_run: false }),
  automationPause: (id: string) => apiPost(`/automations/${encodeURIComponent(id)}/pause`, {}),
  automationResume: (id: string) => apiPost(`/automations/${encodeURIComponent(id)}/resume`, {}),
  automationDelete: (id: string) => apiDelete(`/automations/${encodeURIComponent(id)}`, { delete_runs: false }),
  workflowAutomations: () =>
    apiFetch<{ automations: Array<Record<string, unknown>> }>("/workflow-automations?limit=50"),
  workflowAutomation: (id: string) =>
    apiFetch<Record<string, unknown>>(`/workflow-automations/${encodeURIComponent(id)}`),
  workflowAutomationCreate: (body: {
    name: string;
    prompt: string;
    schedule: string;
    status?: "active" | "paused";
    task_priority?: "low" | "medium" | "high" | "critical";
    project_id?: string | null;
  }) => apiPost<Record<string, unknown>>("/workflow-automations", body),
  workflowAutomationRun: (id: string) =>
    apiPost(`/workflow-automations/${encodeURIComponent(id)}/run`, { dry_run: false, due_only: false }),
  workflowAutomationsRunDue: (body?: { dry_run?: boolean; as_of?: string; limit?: number }) =>
    apiPost<Record<string, unknown>>("/workflow-automations/run-due", {
      dry_run: false,
      due_only: true,
      limit: 20,
      ...(body ?? {}),
    }),
  workflowAutomationPause: (id: string) =>
    apiPost(`/workflow-automations/${encodeURIComponent(id)}/pause`, {}),
  workflowAutomationResume: (id: string) =>
    apiPost(`/workflow-automations/${encodeURIComponent(id)}/resume`, {}),
  workflowAutomationDelete: (id: string) =>
    apiDelete(`/workflow-automations/${encodeURIComponent(id)}`, {}),
  sessionAutomations: () =>
    apiFetch<{ automations: Array<Record<string, unknown>> }>("/session-automations?limit=50"),
  sessionAutomation: (id: string) =>
    apiFetch<Record<string, unknown>>(`/session-automations/${encodeURIComponent(id)}`),
  sessionAutomationCreate: (body: {
    name: string;
    prompt: string;
    schedule: string;
    status?: "active" | "paused";
    engine?: "native" | "claude" | "codex";
    runner_kind?: "chat" | "agentic" | "bridge";
    scout_kind?: string;
    cwd?: string | null;
    provider?: string | null;
    model?: string | null;
    web_mode?: "on" | "off" | "auto";
    top_k?: number;
    task_title?: string | null;
    task_description?: string | null;
    task_priority?: "low" | "medium" | "high" | "critical";
    project_id?: string | null;
    workflow_id?: string | null;
    workflow_inputs?: Record<string, unknown>;
  }) => apiPost<Record<string, unknown>>("/session-automations", body),
  sessionAutomationRun: (id: string) =>
    apiPost(`/session-automations/${encodeURIComponent(id)}/run`, {
      dry_run: false,
      due_only: false,
      detach: true,
    }),
  sessionAutomationsRunDue: (body?: { dry_run?: boolean; as_of?: string; limit?: number; detach?: boolean }) =>
    apiPost<Record<string, unknown>>("/session-automations/run-due", {
      dry_run: false,
      due_only: true,
      detach: true,
      limit: 20,
      ...(body ?? {}),
    }),
  sessionAutomationPause: (id: string) =>
    apiPost(`/session-automations/${encodeURIComponent(id)}/pause`, {}),
  sessionAutomationResume: (id: string) =>
    apiPost(`/session-automations/${encodeURIComponent(id)}/resume`, {}),
  sessionAutomationDelete: (id: string) =>
    apiDelete(`/session-automations/${encodeURIComponent(id)}`, {}),
  workforces: (params?: { include_disabled?: boolean }) => {
    const qs = new URLSearchParams();
    if (params?.include_disabled) qs.set("include_disabled", "true");
    const query = qs.toString();
    return apiFetch<{ count: number; errors: string[]; workforces: WorkforceSummary[] }>(`/workforces${query ? `?${query}` : ""}`);
  },
  workforce: (id: string) =>
    apiFetch<{ workforce: WorkforceDetail }>(`/workforces/${encodeURIComponent(id)}`),
  workforceCapabilities: () =>
    apiFetch<WorkforceCapabilities>("/workforces/capabilities"),
  workforceTemplates: () =>
    apiFetch<{ count: number; templates: WorkforceTemplate[] }>("/workforces/templates"),
  workforceValidate: (spec: WorkforceAuthoringPayload | Record<string, unknown>) =>
    apiPost<WorkforceValidationResult>("/workforces/validate", { spec }),
  workforceCreate: (spec: WorkforceAuthoringPayload | Record<string, unknown>) =>
    apiPost<WorkforceValidationResult>("/workforces", { spec }),
  workforceUpdate: (id: string, spec: WorkforceAuthoringPayload | Record<string, unknown>) =>
    apiFetch<WorkforceValidationResult>(`/workforces/${encodeURIComponent(id)}`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ spec }),
    }),
  workforceEnable: (id: string) =>
    apiPost<{ workforce_id: string; enabled: boolean }>(`/workforces/${encodeURIComponent(id)}/enable`, {}),
  workforceDisable: (id: string) =>
    apiPost<{ workforce_id: string; enabled: boolean }>(`/workforces/${encodeURIComponent(id)}/disable`, {}),
  workforceRun: (
    id: string,
    body?: { project_ids?: string[]; dry_run?: boolean; detach?: boolean },
  ) => apiPost<{ run: WorkforceRunRecord }>(`/workforces/${encodeURIComponent(id)}/run`, {
    project_ids: body?.project_ids ?? [],
    dry_run: body?.dry_run ?? true,
    detach: body?.detach ?? false,
  }),
  workforceContinue: (
    runId: string,
    body?: { detach?: boolean },
  ) => {
    const qs = new URLSearchParams();
    qs.set("detach", String(body?.detach ?? true));
    return apiPost<{ run: WorkforceRunRecord }>(
      `/workforces/runs/${encodeURIComponent(runId)}/continue?${qs.toString()}`,
      {},
    );
  },
  workforceDeploy: (id: string) =>
    apiPost<Record<string, unknown>>(`/workforces/${encodeURIComponent(id)}/deploy`, {}),
  workforceDashboard: (workforceId?: string | null) => {
    const qs = new URLSearchParams();
    if (workforceId) qs.set("workforce_id", workforceId);
    const query = qs.toString();
    return apiFetch<WorkforceDashboard>(`/workforces/dashboard${query ? `?${query}` : ""}`);
  },
  workforceLessons: (params?: { workforce_id?: string; status?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.workforce_id) qs.set("workforce_id", params.workforce_id);
    if (params?.status) qs.set("status", params.status);
    if (params?.limit) qs.set("limit", String(params.limit));
    const query = qs.toString();
    return apiFetch<{ count: number; lessons: WorkforceLesson[] }>(`/workforces/lessons${query ? `?${query}` : ""}`);
  },
  workforcePromoteLesson: (lessonId: string) =>
    apiPost<{ lesson: WorkforceLesson }>(`/workforces/lessons/${encodeURIComponent(lessonId)}/promote`, {}),
  workforceProposals: (params?: { workforce_id?: string; status?: string; kind?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.workforce_id) qs.set("workforce_id", params.workforce_id);
    if (params?.status) qs.set("status", params.status);
    if (params?.kind) qs.set("kind", params.kind);
    if (params?.limit) qs.set("limit", String(params.limit));
    const query = qs.toString();
    return apiFetch<{ count: number; proposals: WorkforceProposal[] }>(`/workforces/proposals${query ? `?${query}` : ""}`);
  },
  workforceReviewProposal: (proposalId: string) =>
    apiPost<{ proposal: WorkforceProposal }>(`/workforces/proposals/${encodeURIComponent(proposalId)}/review`, {}),
  workforceRejectProposal: (proposalId: string) =>
    apiPost<{ proposal: WorkforceProposal }>(`/workforces/proposals/${encodeURIComponent(proposalId)}/reject`, {}),
  integrations: () => apiFetch<{ integrations: Array<Record<string, unknown>> }>("/integrations?limit=50"),
  integration: (id: string) => apiFetch<Record<string, unknown>>(`/integrations/${encodeURIComponent(id)}`),
  integrationSync: (id: string) =>
    apiPost(`/integrations/${encodeURIComponent(id)}/sync`, { dry_run: false, force: false }),
  integrationTest: (id: string) =>
    apiPost(`/integrations/${encodeURIComponent(id)}/test`, { dry_run: true, force: false, skip_sync: false }),
  contextPacks: () => apiFetch<{ packs: ContextPackSummary[] }>("/context-packs?limit=80"),
  contextPack: (packId: string) =>
    apiFetch<{ pack: ContextPackDetail }>(`/context-packs/${encodeURIComponent(packId)}`),
  memory: () => apiFetch<Record<string, Array<Record<string, unknown>>>>("/memory/entries?include=all&limit=80"),
  memoryReview: (proposalId: string) =>
    apiFetch<{ proposal: Record<string, unknown> }>(`/memory/reviews/${encodeURIComponent(proposalId)}`),
  approveMemoryReview: (proposalId: string, body: { reviewer?: string; rationale?: string | null; apply?: boolean }) =>
    apiPost(`/memory/reviews/${encodeURIComponent(proposalId)}/approve`, body),
  rejectMemoryReview: (proposalId: string, body: { reviewer?: string; rationale?: string | null }) =>
    apiPost(`/memory/reviews/${encodeURIComponent(proposalId)}/reject`, body),
  applyMemoryReview: (proposalId: string) =>
    apiPost(`/memory/reviews/${encodeURIComponent(proposalId)}/apply`, {}),
  forgetMemory: (body: unknown) => apiPost("/memory/forget", body),
  redactMemory: (memoryId: string) => apiPost("/memory/redact", { memory_id: memoryId }),
  updateMemory: (body: unknown) => apiPost("/memory/update", body),
  deleteSession: (sessionId: string) =>
    apiFetch<{ ok: boolean; session_id: string }>(
      `/chat/sessions/${encodeURIComponent(sessionId)}`,
      { method: "DELETE" },
    ),
  backgroundSessions: () =>
    apiFetch<{ sessions: BackgroundSessionRecord[] }>("/sessions?limit=80"),
  superpowersStatus: () =>
    apiFetch<SuperpowersStatus>("/superpowers/status?extended=true"),
  trustAudit: () => apiFetch<PrivacyAudit>("/trust/audit"),
  trustPermissions: () => apiFetch<PermissionExplanation>("/trust/permissions"),
  backgroundSessionStart: (body: {
    goal: string;
    session_id?: string | null;
    engine?: "native" | "claude" | "codex";
    runner_kind?: "chat" | "agentic" | "bridge";
    title?: string;
    cwd?: string | null;
    provider?: string;
    model?: string | null;
    web_mode?: "on" | "off" | "auto";
    top_k?: number;
    agent_profile?: string | null;
    tool_sets?: string[] | null;
    permission_mode?: string | null;
    approval_mode?: string | null;
    think_level?: "off" | "low" | "medium" | "high" | null;
    context_topic?: string | null;
    no_context?: boolean;
    detach?: boolean;
    max_retries?: number;
    expires_at?: string | null;
    health_policy?: AgentHealthPolicy | null;
    metadata?: Record<string, unknown>;
  }) => apiPost<{ session: BackgroundSessionRecord; health?: AgentHealthSnapshot }>("/sessions/start", body),
  backgroundSession: (sessionId: string) =>
    apiFetch<BackgroundSessionDetail>(
      `/sessions/${encodeURIComponent(sessionId)}`,
    ),
  streamBackgroundSessionEvents: (
    sessionId: string,
    onEvent: (event: ChatStreamEnvelope) => void,
    init?: RequestInit,
  ) => streamJsonEventsGet<ChatStreamEnvelope>(
    `/sessions/${encodeURIComponent(sessionId)}/events/stream`,
    onEvent,
    init,
  ),
  streamBackgroundSessionHealth: (
    sessionId: string,
    onEvent: (event: AgentHealthStreamEnvelope) => void,
    init?: RequestInit,
  ) => streamJsonEventsGet<AgentHealthStreamEnvelope>(
    `/sessions/${encodeURIComponent(sessionId)}/health/stream`,
    onEvent,
    init,
  ),
  resumeBackgroundSession: (
    sessionId: string,
    options: boolean | {
      detach?: boolean;
      from_event_id?: number;
      resume_cursor?: string;
      target_session_id?: string | null;
    } = true,
  ) => {
    const payload = typeof options === "boolean" ? { detach: options } : { detach: true, ...options };
    return apiPost<{ session: BackgroundSessionRecord; health?: AgentHealthSnapshot; branched?: boolean; branch?: Record<string, unknown> }>(
      `/sessions/${encodeURIComponent(sessionId)}/resume`,
      payload,
    );
  },
  pauseBackgroundSession: (sessionId: string) =>
    apiPost<{ session: BackgroundSessionRecord; health?: AgentHealthSnapshot }>(`/sessions/${encodeURIComponent(sessionId)}/pause`, {}),
  cancelBackgroundSession: (sessionId: string) =>
    apiPost<{ session: BackgroundSessionRecord; health?: AgentHealthSnapshot }>(`/sessions/${encodeURIComponent(sessionId)}/cancel`, {}),
  wikiStats: () => apiFetch<{ total: number; by_type: Record<string, number> }>("/wiki/stats"),
  wikiPages: (params?: { type?: string; q?: string }) => {
    const qs = new URLSearchParams();
    if (params?.type) qs.set("type", params.type);
    if (params?.q) qs.set("q", params.q);
    const query = qs.toString();
    return apiFetch<{ pages: WikiPageSummary[]; total: number }>(`/wiki/pages${query ? `?${query}` : ""}`);
  },
  wikiPage: (slug: string) => apiFetch<WikiPageSummary>(`/wiki/pages/${encodeURIComponent(slug)}`),
  wikiCreate: (body: { title: string; page_type: string; body: string; tags: string[] }) =>
    apiPost<WikiPageSummary>("/wiki/pages", body),
  wikiUpdate: (slug: string, body: { body: string; tags?: string[] }) =>
    apiFetch<WikiPageSummary>(`/wiki/pages/${encodeURIComponent(slug)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  wikiDelete: (slug: string) =>
    apiFetch<{ ok: boolean; slug: string }>(`/wiki/pages/${encodeURIComponent(slug)}`, { method: "DELETE" }),
  wikiQuery: (question: string, fileAnswer = false) =>
    apiPost<{ question: string; answer: string; pages_consulted: string[]; filed_as: string | null }>(
      "/wiki/query", { question, file_answer: fileAnswer }),
  wikiIngest: (source: string, title?: string) =>
    apiPost<{ source_title: string; pages_created: string[]; pages_updated: string[]; duration_s: number }>(
      "/wiki/ingest", { source, title }),
  contentArtifacts: () =>
    apiFetch<{ artifacts: ContentArtifactSummary[]; total: number }>("/content/artifacts"),
  contentArtifact: (artifactId: string) =>
    apiFetch<ContentArtifactDetail>(`/content/artifacts/${encodeURIComponent(artifactId)}`),
  contentValidate: (artifactId: string, content: string) =>
    apiPost<ContentValidationResult>(`/content/artifacts/${encodeURIComponent(artifactId)}/validate`, {
      content,
    }),
  contentSave: (artifactId: string, body: { content: string; base_hash: string }) =>
    apiFetch<ContentArtifactDetail>(`/content/artifacts/${encodeURIComponent(artifactId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  contentHistory: (artifactId: string) =>
    apiFetch<{ artifact_id: string; history: ContentCommitSummary[] }>(
      `/content/artifacts/${encodeURIComponent(artifactId)}/history`,
    ),
  contentDiff: (artifactId: string) =>
    apiFetch<{ artifact_id: string; diff: string }>(
      `/content/artifacts/${encodeURIComponent(artifactId)}/diff`,
    ),
  contentVersion: (artifactId: string, message: string) =>
    apiPost<ContentVersionResponse>(
      `/content/artifacts/${encodeURIComponent(artifactId)}/version`,
      { message },
    ),
  streamEvents: () => apiFetch<{ event_types: string[] }>("/stream-events"),
  providerModels: (
    provider: string,
    options?: { includeNonChat?: boolean; currentModel?: string | null },
  ) => {
    const params = new URLSearchParams({ provider });
    if (options?.includeNonChat) params.set("include_non_chat", "true");
    if (options?.currentModel) params.set("current_model", options.currentModel);
    return apiFetch<ProviderModelCatalog>(`/providers/models?${params.toString()}`);
  },
  modelDeveloperDiagnostics: () =>
    apiFetch<ModelDeveloperDiagnostics>("/diagnostics/model-developer?limit=50&since_hours=24"),
  contextDoctor: () => apiFetch<ModelDeveloperDiagnostics["context_doctor"]>("/diagnostics/context/doctor"),
  writeContextRankHints: () =>
    apiPost<ContextBudgetActionResponse>("/diagnostics/context/rank-hints/write", {}),
  cleanupContextRankHints: (apply = false) =>
    apiPost<ContextBudgetActionResponse>("/diagnostics/context/rank-hints/cleanup", { apply }),
  policySimulate: (body: {
    command?: string;
    tool?: string;
    tool_args?: Record<string, unknown>;
    action_class?: string;
    approval_mode?: string;
    persist?: boolean;
  }) => apiPost<{ policy_simulation: PolicySimulation }>("/diagnostics/policy/simulate", body),
  qualityReplayCreate: (body: {
    quality_run_id?: string | null;
    trace_id?: string | null;
    session_id?: string | null;
    notes?: string;
  }) => apiPost<Record<string, unknown>>("/quality/replay-create", body),
  qualityReplayRun: (caseId: string) =>
    apiPost<Record<string, unknown>>(
      `/quality/replay-cases/${encodeURIComponent(caseId)}/run`,
      {},
    ),
  replayEvidenceLinks: () =>
    apiFetch<{ evidence_links: Array<Record<string, unknown>> }>("/quality/replay-evidence-links?limit=100"),
  workSummary: () => apiFetch<WorkSummary>("/work/summary"),
  workPlan: () => apiFetch<{ work_plan: WorkPlanSummary }>("/work/plan"),
  projects: () => apiFetch<{ projects: ProjectSummary[] }>("/projects?limit=200"),
  project: (projectId: string) =>
    apiFetch<ProjectDetail>(`/projects/${encodeURIComponent(projectId)}`),
  projectContext: (projectId: string) =>
    apiFetch<Record<string, unknown>>(`/projects/${encodeURIComponent(projectId)}/context`),
  updateProject: (projectId: string, body: Record<string, unknown>) =>
    apiFetch<{ project: ProjectDetail["project"] | null }>(`/projects/${encodeURIComponent(projectId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  addProjectKnowledge: (projectId: string, body: Record<string, unknown>) =>
    apiPost<Record<string, unknown>>(`/projects/${encodeURIComponent(projectId)}/knowledge`, body),
  addProjectMember: (projectId: string, body: Record<string, unknown>) =>
    apiPost<Record<string, unknown>>(`/projects/${encodeURIComponent(projectId)}/members`, body),
  linkProjectSession: (projectId: string, body: Record<string, unknown>) =>
    apiPost<Record<string, unknown>>(`/projects/${encodeURIComponent(projectId)}/sessions`, body),
  tasks: (params?: { status?: string; source?: string }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.source) qs.set("source", params.source);
    const query = qs.toString();
    return apiFetch<{ tasks: TaskSummary[] }>(`/tasks${query ? `?${query}` : ""}`);
  },
  task: (taskRef: string) => apiFetch<TaskDetail>(`/tasks/${encodeURIComponent(taskRef)}`),
  updateTask: (taskRef: string, body: Partial<Pick<TaskSummary, "title" | "description" | "status" | "priority">>) =>
    apiFetch<TaskDetail>(`/tasks/${encodeURIComponent(taskRef)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  decisions: (params?: { source?: string; project?: string }) => {
    const qs = new URLSearchParams();
    if (params?.source) qs.set("source", params.source);
    if (params?.project) qs.set("project", params.project);
    const query = qs.toString();
    return apiFetch<{ decisions: DecisionSummary[] }>(`/decisions${query ? `?${query}` : ""}`);
  },
  decision: (decisionRef: string) =>
    apiFetch<DecisionDetail>(`/decisions/${encodeURIComponent(decisionRef)}`),
  cliSchema: () => apiFetch<CliSchema>("/cli/schema"),
  cliRunStream: (body: unknown, onEvent: (event: ChatStreamEnvelope) => void) =>
    streamJsonEvents("/cli/run", body, onEvent),
};

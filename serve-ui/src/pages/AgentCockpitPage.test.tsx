import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import AgentCockpitPage from "./AgentCockpitPage";
import { api } from "../lib/api";
import { ToastProvider } from "../components/Toast";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";
import type { AgentHealthSnapshot, PermissionExplanation, PrivacyAudit, UiBootstrap } from "../types";

vi.mock("../lib/api", () => ({
  isAuthError: vi.fn((error: unknown) => Boolean(error && (error as { status?: number }).status === 401)),
  api: {
    bootstrap: vi.fn(),
    homeSummary: vi.fn(),
    workSummary: vi.fn(),
    backgroundSessions: vi.fn(),
    approvals: vi.fn(),
    trustAudit: vi.fn(),
    trustPermissions: vi.fn(),
    qualityGate: vi.fn(),
    qualityRuns: vi.fn(),
    backgroundSessionStart: vi.fn(),
    resumeBackgroundSession: vi.fn(),
    pauseBackgroundSession: vi.fn(),
    cancelBackgroundSession: vi.fn(),
  },
}));

function bootstrap(): UiBootstrap {
  return {
    service: {
      name: "sb-serve",
      schema_version: "v1",
      schema_hash: "hash",
      root_command: "sb",
      state_dir: "/tmp/state",
      auth_required: false,
      approvals_enforced: true,
    },
    schema: { command_count: 1, group_count: 1 },
    readiness: {
      config_present: true,
      vault_exists: true,
      vault_doc_count: 1,
      promoted_knowledge_ready: true,
      promoted_knowledge_count: 1,
      context_index_ready: true,
      context_item_count: 1,
      recent_session_count: 1,
      recent_session_ids: ["sess_1"],
      first_run: false,
    },
    runtime: {
      default_provider: "openai",
      default_profile: "default",
      providers: [{ name: "openai", configured: true, default_model: "gpt-5-mini" }],
      agent_profiles: [{
        name: "default",
        description: "Default",
        web_mode: "auto",
        think_level: "medium",
        top_k: 8,
        max_steps: 10,
        timeout_s: 60,
        tool_sets: ["default"],
        lane: "repl_prompt",
        is_default: true,
      }],
      permission_modes: ["ask", "plan", "auto_edit", "bypass"],
      approval_modes: ["safe", "read_only", "full"],
      web_modes: ["auto", "on", "off"],
      think_levels: ["medium", "low", "high", "off"],
    },
    counts: { pending_approvals: 1, workflow_automations: 0 },
    feature_flags: {},
  };
}

function privacyAudit(): PrivacyAudit {
  return {
    version: 1,
    generated_at: "2026-04-22T00:00:00Z",
    posture: "attention_required",
    summary: {
      permission_mode: "ask",
      approval_mode: "safe",
      network_enabled: true,
      external_connectors_enabled: 1,
      pending_approval_requests: 1,
      pending_governed_actions: 0,
      provider_keys_from_env: 1,
      provider_keys_in_keychain: 2,
      finding_counts: { risk: 1, warn: 1 },
    },
    paths: {
      repo_root: "/opt/SecondBrain",
      config_path: "/tmp/config.yaml",
      config_exists: true,
      state_dir: "/tmp/state",
      state_dir_exists: true,
      vault: "/tmp/vault",
      vault_exists: true,
      prompts_dir: "/tmp/prompts",
      wiki_dir: "/tmp/wiki",
      allowed_file_roots: ["/opt/SecondBrain"],
      plaintext_env_files: [{ name: ".env", path: "/opt/SecondBrain/.env", exists: true }],
      state_databases: [{ database: "runtime", path: "/tmp/state/runtime.db", exists: true }],
    },
    permissions: {
      permission_mode: "ask",
      approval_mode: "safe",
      mode_source: "default",
      bypass_enabled: false,
      redact_logs: true,
      read_only_default: true,
      allowed_capabilities: ["search", "read_file"],
      read_only_capabilities: ["read_file"],
      blocked_terms: ["rm -rf"],
      rules: [],
    },
    storage: {},
    secrets: {
      known_provider_keys: [
        { name: "OPENAI_API_KEY", source: "keychain", configured: true },
        { name: "ANTHROPIC_API_KEY", source: "env", configured: true },
      ],
      stored_key_names: ["OPENAI_API_KEY"],
      source_counts: { keychain: 1, env: 1 },
      plaintext_env_key_count: 1,
    },
    network: {
      network_enabled: true,
      web_fetch: {
        enabled: true,
        allow_domains: [],
        deny_domains: [],
        cache_enabled: true,
        timeout_s: 15,
      },
      shell_exec: {
        enabled: false,
        allowlist: [],
        denylist: [],
        cwd_root: "/opt/SecondBrain",
        timeout_s: 30,
      },
      connectors: [{ name: "github", enabled: true, side_effect: "remote_api" }],
      enabled_connector_count: 1,
      mcp_servers: [],
      enabled_mcp_server_count: 0,
      mcp_stdio_allowed_commands: [],
    },
    approvals: {
      available: true,
      error: "",
      request_counts: { pending: 1, pending_stale: 0 },
      recent_pending_requests: [],
      saved_rule_count: 0,
      saved_rules_by_scope: {},
      saved_rules_by_decision: {},
      global_allow_rule_count: 0,
    },
    governed_actions: {
      available: true,
      error: "",
      pending_approval_count: 0,
      recent_pending: [],
    },
    consent: { record_count: 0, granted_count: 0, denied_count: 0 },
    tool_surface: {
      default_profile: "default",
      profile_count: 1,
      profiles: {},
      available_tool_sets: ["default"],
      configured_tool_sets: ["default", "git"],
      configured_tool_set_usage: { default: 1, git: 1 },
      profile_web_modes: { auto: 1 },
      tool_set_risk: { git: { locality: "local_first", highest_action: "local_write" } },
    },
    findings: [
      {
        severity: "risk",
        code: "shell_exec_enabled",
        message: "Governed shell execution is enabled; command safety and approval rules are now part of the trust boundary.",
      },
      {
        severity: "warn",
        code: "provider_keys_from_env",
        message: "One or more provider keys are loaded from environment variables instead of the OS keychain.",
      },
    ],
    recommendations: ["Move provider keys into the OS keychain with `sb keys set KEY_NAME`."],
  };
}

function permissionExplanation(): PermissionExplanation {
  return {
    version: 1,
    generated_at: "2026-04-22T00:00:00Z",
    effective: {
      permission_mode: "ask",
      approval_mode: "safe",
      mode_source: "default",
      bypass_enabled: false,
      redact_logs: true,
      rules_count: 0,
    },
    mode_aliases: [
      { approval_mode: "safe", permission_mode: "ask", summary: "Default trust posture." },
    ],
    action_classes: [
      {
        class: "local_write",
        description: "Local file, database, memory, task, draft, or artifact mutation.",
        effective_default: "requires confirmation",
      },
      {
        class: "external_side_effect",
        description: "Network calls, remote connectors, MCP tools, provider-backed write paths.",
        effective_default: "requires connector/tool policy and confirmation or approval",
      },
    ],
    approval_flow: [],
    trust_boundaries: [],
    inspection_commands: { privacy_audit: "sb privacy audit" },
    rules: [],
  };
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <WsProvider client={noopWsClient()} invalidateAllOnResume={false}>
          <MemoryRouter initialEntries={["/agent"]}>
            <Routes>
              <Route path="/agent" element={<AgentCockpitPage />} />
              <Route path="/agents" element={<div>Agents destination</div>} />
            </Routes>
          </MemoryRouter>
        </WsProvider>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const runningHealth: AgentHealthSnapshot = {
  session_id: "bg_1",
  status: "running",
  tone: "warn",
  score: 65,
  label: "Needs review",
  summary: "Last heartbeat was 22 minutes ago.",
  risk_flags: [{
    code: "stale_heartbeat",
    label: "Stale heartbeat",
    severity: "warning",
    detail: "Last heartbeat was 22 minutes ago.",
  }],
  last_event: {
    event_id: 4,
    type: "tool_outcome",
    ts: "2026-04-22T00:01:00Z",
    summary: "read_file",
  },
  last_tool: {
    id: "read_file:1",
    name: "read_file",
    status: "completed",
    latency_ms: 45,
    created_at: "2026-04-22T00:01:00Z",
  },
  warnings: [{
    code: "stale_heartbeat",
    severity: "warning",
    summary: "Last heartbeat was 22 minutes ago.",
    source: "health",
  }],
  approvals: {
    waiting: false,
    pending_request_id: null,
    policy_decision_count: 0,
    last_policy_decision: null,
  },
  evidence: {
    latest_checkpoint: {
      kind: "state",
      summary: "Worker read the test log.",
      created_at: "2026-04-22T00:01:00Z",
      resume_cursor: null,
      source_event_id: 4,
    },
    latest_artifact: null,
    recent_tool_outcome: {
      event_id: 4,
      type: "tool_outcome",
      ts: "2026-04-22T00:01:00Z",
      summary: "read_file",
      subject: "read_file",
      outcome: "ok",
    },
    last_output: "",
  },
  memory: {
    scope: "session",
    proposals: 0,
    recent_events: [],
    provenance: {
      source_run_id: "bg_1",
      store: "memory_review_queue",
    },
  },
  budget: {
    events: 4,
    tool_calls: 1,
    failed_tool_calls: 0,
    max_tool_latency_ms: 45,
    loop_warnings: 0,
    context_warnings: 0,
    transport_diagnostics: 0,
  },
  audit: {
    events: 4,
    tool_calls: 1,
    policy_decisions: 0,
    checkpoints: 1,
    artifacts: 0,
    memory_proposals: 0,
    warning_events: 0,
  },
  recovery: {
    can_resume: false,
    can_branch: true,
    can_cancel: true,
    hint: "Session is progressing within current guardrails.",
    safe_point: {
      kind: "state",
      summary: "Worker read the test log.",
      created_at: "2026-04-22T00:01:00Z",
      resume_cursor: null,
      source_event_id: 4,
    },
    approval_request_id: null,
  },
};

const bootstrapMock = vi.mocked(api.bootstrap);
const homeSummaryMock = vi.mocked(api.homeSummary);
const workSummaryMock = vi.mocked(api.workSummary);
const backgroundSessionsMock = vi.mocked(api.backgroundSessions);
const approvalsMock = vi.mocked(api.approvals);
const trustAuditMock = vi.mocked(api.trustAudit);
const trustPermissionsMock = vi.mocked(api.trustPermissions);
const qualityGateMock = vi.mocked(api.qualityGate);
const qualityRunsMock = vi.mocked(api.qualityRuns);
const backgroundSessionStartMock = vi.mocked(api.backgroundSessionStart);
const pauseBackgroundSessionMock = vi.mocked(api.pauseBackgroundSession);

describe("AgentCockpitPage", () => {
  beforeEach(() => {
    bootstrapMock.mockResolvedValue(bootstrap());
    homeSummaryMock.mockResolvedValue({
      counts: { sessions: 1, runs: 1, pending_approvals: 1, automations: 0, workflow_automations: 0, memory: {} },
      recent: {
        sessions: [{ session_id: "sess_1", title: "Prior chat", provider: "openai", model: "gpt-5-mini", web_mode: "auto", updated_at: "2026-04-22T00:00:00Z", created_at: "2026-04-22T00:00:00Z", message_count: 2 }],
        runs: [],
        events: [],
        approvals: [],
      },
      today: {
        daily_brief: { headline: "", summary: "" },
        recommended_actions: [],
        active_goals: [],
        tensions: [],
        open_loops: [],
        fresh_captures: [],
        memory_updates: [],
        interventions: [],
        cognition: {},
      },
      readiness: bootstrap().readiness,
    });
    workSummaryMock.mockResolvedValue({
      operator_context: {},
      work_graph: {},
      recommended_actions: [{ why: "Run review", command: "sb dev review" }],
      top_items: [{ entity_id: "task_1", entity_type: "task", title: "Fix failing test", score: 91, why: "highest leverage" }],
      stale_commitments: [],
      dormant_projects: [],
      decision_watchlist: [],
      pending_governed_actions: [],
    });
    backgroundSessionsMock.mockResolvedValue({
      sessions: [{
        session_id: "bg_1",
        title: "Fix CI",
        goal: "Inspect failing tests",
        engine: "native",
        runner_kind: "chat",
        status: "running",
        provider: "openai",
        model: "gpt-5-mini",
        web_mode: "auto",
        top_k: 8,
        agent_profile: "default",
        permission_mode: "ask",
        approval_mode: "safe",
        think_level: "medium",
        last_error: "",
        last_output: "",
        metadata: {},
        created_at: "2026-04-22T00:00:00Z",
        updated_at: "2026-04-22T00:01:00Z",
        health: runningHealth,
      }],
    });
    approvalsMock.mockResolvedValue({
      approvals: [{
        request_id: "apr_1",
        session_id: "bg_1",
        agent_id: "agent",
        tool_name: "write_file",
        payload: {},
        status: "pending",
        reason: "Write-capable tool requested.",
        created_at: "2026-04-22T00:00:00Z",
      }],
    });
    trustAuditMock.mockResolvedValue(privacyAudit());
    trustPermissionsMock.mockResolvedValue(permissionExplanation());
    qualityGateMock.mockResolvedValue({
      gate_id: "gate",
      gate: "HITL",
      relevant_surface: "all",
      total_traces: 1,
      failure_rate: 0,
      blocked_rate: 0,
      recursive_budget_block_count: 0,
      recursive_budget_block_rate: 0,
      p95_latency_ms: 100,
      reasons: [],
      metrics: {},
      updated_at: "2026-04-22T00:00:00Z",
    });
    qualityRunsMock.mockResolvedValue({
      runs: [{
        quality_run_id: "qr_1",
        ref: { quality_run_id: "qr_1", source_kind: "session" },
        status: "completed",
        gate: "PASS",
        overall_score: 0.93,
        dimensions: {},
        source_kinds: ["session"],
        regression_flags: [],
        signal_count: 1,
        event_count: 1,
        tool_call_count: 0,
        approvals_count: 0,
        latest_update: "2026-04-22T00:00:00Z",
        title: "Session quality",
        subtitle: "",
        metadata: {},
      }],
    });
    backgroundSessionStartMock.mockResolvedValue({
      session: {
        session_id: "bg_2",
        title: "Fresh agent",
        goal: "Inspect work",
        engine: "native",
        runner_kind: "chat",
        status: "queued",
        provider: "openai",
        model: "gpt-5-mini",
        web_mode: "auto",
        top_k: 8,
        agent_profile: "default",
        permission_mode: "ask",
        approval_mode: "safe",
        think_level: "medium",
        last_error: "",
        last_output: "",
        metadata: {},
        created_at: "2026-04-22T00:00:00Z",
        updated_at: "2026-04-22T00:00:00Z",
      },
    });
    pauseBackgroundSessionMock.mockResolvedValue({
      session: {
        session_id: "bg_1",
        status: "paused",
      },
    });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders operator posture, needs-me queue, active sessions, and launcher", async () => {
    renderPage();

    expect(await screen.findByText("Agent Cockpit")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Needs Me" })).toBeTruthy();
    expect(await screen.findByText("Write-capable tool requested.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Active Sessions" })).toBeTruthy();
    expect((await screen.findAllByText("Fix CI")).length).toBeGreaterThan(0);
    expect(await screen.findByText("Needs review · 65/100")).toBeTruthy();
    expect((await screen.findAllByText("Last heartbeat was 22 minutes ago.")).length).toBeGreaterThan(0);
    expect(screen.getByRole("heading", { name: "Trust & Privacy" })).toBeTruthy();
    expect((await screen.findAllByText("attention required")).length).toBeGreaterThan(0);
    expect((await screen.findAllByText("provider keys from env")).length).toBeGreaterThan(0);
    expect(await screen.findByText("2 keychain · 1 env")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Launch Agent" })).toBeTruthy();
    expect(await screen.findByText("Session quality")).toBeTruthy();
  });

  it("launches a background agent with the expected payload and navigates to the session", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(await screen.findByPlaceholderText("Inspect the failing CI run and propose a fix"), "Inspect the incidents queue");
    await user.type(screen.getByPlaceholderText("Optional title"), "Fresh agent");
    await user.type(screen.getByPlaceholderText("Optional cwd"), "/opt/project");
    await user.click(screen.getByRole("button", { name: "Launch agent" }));

    await waitFor(() => expect(backgroundSessionStartMock).toHaveBeenCalledWith({
      goal: "Inspect the incidents queue",
      title: "Fresh agent",
      cwd: "/opt/project",
      engine: "native",
      runner_kind: "chat",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "auto",
      top_k: 8,
      agent_profile: "default",
      permission_mode: "ask",
      approval_mode: "safe",
      think_level: "medium",
      detach: true,
      max_retries: 0,
      expires_at: null,
      health_policy: expect.objectContaining({
        enabled: true,
        action: "approval",
        max_runtime_minutes: 120,
        max_total_tokens: 100000,
        max_cost_usd: 5,
        max_context_usage_pct: 95,
      }),
    }));
    expect(await screen.findByText("Agents destination")).toBeTruthy();
  });
});

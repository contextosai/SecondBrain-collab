import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import AgentsPage from "./AgentsPage";
import { api } from "../lib/api";
import { ToastProvider } from "../components/Toast";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";
import type { AgentHealthSnapshot, BackgroundSessionRecord, UiBootstrap } from "../types";

vi.mock("../lib/api", () => ({
  api: {
    bootstrap: vi.fn(),
    backgroundSessions: vi.fn(),
    backgroundSession: vi.fn(),
    backgroundSessionStart: vi.fn(),
    streamBackgroundSessionHealth: vi.fn(),
    resumeBackgroundSession: vi.fn(),
    pauseBackgroundSession: vi.fn(),
    cancelBackgroundSession: vi.fn(),
    qualityRuns: vi.fn(),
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
      recent_session_ids: ["bg_1"],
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
        think_level: "high",
        top_k: 12,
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
    counts: { pending_approvals: 0, workflow_automations: 0 },
    feature_flags: {},
  };
}

const health: AgentHealthSnapshot = {
  session_id: "bg_1",
  status: "awaiting_approval",
  tone: "warn",
  score: 70,
  label: "Waiting approval",
  summary: "Review the approval request to unblock the next action.",
  risk_flags: [{
    code: "awaiting_approval",
    label: "Waiting on approval",
    severity: "warning",
    detail: "apr_1",
  }],
  last_event: {
    event_id: 12,
    type: "approval_required",
    ts: "2026-04-22T00:05:00Z",
    summary: "Approval required to continue.",
  },
  last_tool: {
    id: 1,
    name: "read_file",
    status: "completed",
    latency_ms: 42,
    created_at: "2026-04-22T00:03:00Z",
  },
  warnings: [{
    code: "awaiting_approval",
    severity: "warning",
    summary: "apr_1",
    source: "health",
  }],
  approvals: {
    waiting: true,
    pending_request_id: "apr_1",
    policy_decision_count: 1,
    last_policy_decision: {
      event_id: 11,
      type: "policy_decision",
      ts: "2026-04-22T00:04:00Z",
      summary: "write_file",
      subject: "write_file",
      outcome: "approved",
      reason: "Operator approved this write.",
    },
  },
  evidence: {
    latest_checkpoint: {
      kind: "approval",
      summary: "Approval required to continue.",
      created_at: "2026-04-22T00:05:00Z",
      resume_cursor: "apr_1",
      source_event_id: 12,
    },
    latest_artifact: {
      artifact_id: "bga_1",
      artifact_type: "workspace",
      title: "Workspace",
      uri: "file:///tmp/workspace",
      role: "workspace",
      created_at: "2026-04-22T00:05:00Z",
    },
    recent_tool_outcome: {
      event_id: 10,
      type: "tool_outcome",
      ts: "2026-04-22T00:03:00Z",
      summary: "read_file",
      subject: "read_file",
      outcome: "ok",
    },
    last_output: "Waiting for approval",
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
    max_tool_latency_ms: 42,
    loop_warnings: 0,
    context_warnings: 0,
    transport_diagnostics: 0,
  },
  audit: {
    events: 4,
    tool_calls: 1,
    policy_decisions: 1,
    checkpoints: 1,
    artifacts: 1,
    memory_proposals: 0,
    warning_events: 0,
  },
  recovery: {
    can_resume: true,
    can_branch: true,
    can_cancel: true,
    hint: "Review the approval request to unblock the next action.",
    safe_point: {
      kind: "approval",
      summary: "Approval required to continue.",
      created_at: "2026-04-22T00:05:00Z",
      resume_cursor: "apr_1",
      source_event_id: 12,
    },
    approval_request_id: "apr_1",
  },
};

const session: BackgroundSessionRecord = {
  session_id: "bg_1",
  title: "Bridge scout",
  goal: "Inspect bridge fidelity",
  engine: "claude",
  runner_kind: "bridge",
  status: "awaiting_approval",
  provider: "openai",
  model: "gpt-5-mini",
  web_mode: "auto",
  top_k: 8,
  agent_profile: "default",
  permission_mode: "ask",
  approval_mode: "safe",
  think_level: "medium",
  workspace_id: "ws_1",
  task_graph_id: "tg_1",
  approval_request_id: "apr_1",
  process_id: 123,
  last_heartbeat_at: "2026-04-22T00:05:00Z",
  last_error: "",
  last_output: "Waiting for approval",
  metadata: {},
  created_at: "2026-04-22T00:00:00Z",
  updated_at: "2026-04-22T00:05:00Z",
  health,
};

function renderPage(initialEntry = "/agents?session=bg_1") {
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
          <MemoryRouter initialEntries={[initialEntry]}>
            <AgentsPage />
          </MemoryRouter>
        </WsProvider>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const bootstrapMock = vi.mocked(api.bootstrap);
const backgroundSessionsMock = vi.mocked(api.backgroundSessions);
const backgroundSessionMock = vi.mocked(api.backgroundSession);
const backgroundSessionStartMock = vi.mocked(api.backgroundSessionStart);
const streamBackgroundSessionHealthMock = vi.mocked(api.streamBackgroundSessionHealth);
const resumeBackgroundSessionMock = vi.mocked(api.resumeBackgroundSession);
const pauseBackgroundSessionMock = vi.mocked(api.pauseBackgroundSession);
const cancelBackgroundSessionMock = vi.mocked(api.cancelBackgroundSession);
const qualityRunsMock = vi.mocked(api.qualityRuns);

describe("AgentsPage", () => {
  beforeEach(() => {
    bootstrapMock.mockResolvedValue(bootstrap());
    backgroundSessionsMock.mockResolvedValue({ sessions: [session] });
    backgroundSessionMock.mockResolvedValue({
      session,
      health,
      checkpoints: [{
        checkpoint_id: 1,
        session_id: "bg_1",
        sequence: 1,
        checkpoint_type: "approval",
        status: "awaiting_approval",
        summary_text: "Approval required to continue.",
        resume_cursor: "apr_1",
        created_at: "2026-04-22T00:05:00Z",
      }],
      artifacts: [{
        artifact_id: "bga_1",
        session_id: "bg_1",
        artifact_type: "workspace",
        title: "Workspace",
        uri: "file:///tmp/workspace",
        media_type: "inode/directory",
        role: "workspace",
        metadata: {},
        created_at: "2026-04-22T00:05:00Z",
      }],
      chat: {
        session: {
          session_id: "bg_1",
          title: "Bridge scout",
          provider: "openai",
          model: "gpt-5-mini",
          web_mode: "auto",
          updated_at: "2026-04-22T00:05:00Z",
          created_at: "2026-04-22T00:00:00Z",
          message_count: 2,
        },
        messages: [],
        events: [],
        tool_calls: [{
          id: 1,
          session_id: "bg_1",
          tool_name: "read_file",
          tool_args_json: {},
          tool_result_json: {},
          status: "ok",
          latency_ms: 42,
          created_at: "2026-04-22T00:03:00Z",
        }],
        health,
        stats: { message_count: 2, event_count: 4, tool_call_count: 1 },
        resume_points: [{
          event_id: 12,
          checkpoint_type: "approval",
          status: "awaiting_approval",
          summary_text: "Approval required to continue.",
          resume_cursor: "apr_1",
        }],
        subagents: [{ agent_id: "subagent_1", status: "running" }],
      },
    });
    backgroundSessionStartMock.mockResolvedValue({ session: { ...session, session_id: "bg_2", title: "Fresh scout", engine: "native", runner_kind: "chat" } });
    streamBackgroundSessionHealthMock.mockResolvedValue(undefined);
    resumeBackgroundSessionMock.mockResolvedValue({ session: { ...session, session_id: "bg_2" }, branched: true });
    pauseBackgroundSessionMock.mockResolvedValue({ session: { ...session, status: "paused" } });
    cancelBackgroundSessionMock.mockResolvedValue({ session: { ...session, status: "cancelled" } });
    qualityRunsMock.mockResolvedValue({ runs: [] });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders launcher, contract/state sections, bridge notice, resume points, and controls", async () => {
    const user = userEvent.setup();
    renderPage();

    expect((await screen.findAllByText("Bridge scout")).length).toBeGreaterThan(0);
    expect(screen.getByRole("heading", { name: "Launch Agent" })).toBeTruthy();
    expect(screen.getByText(/Bridge session fidelity is limited for claude/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Contract" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "State" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Artifacts" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Resume Points" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Delegated Work" })).toBeTruthy();
    expect(screen.getByText("Agent Health")).toBeTruthy();
    expect(screen.getByText("Waiting approval")).toBeTruthy();
    expect(screen.getByText("Waiting on approval")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Resume" }));
    expect(resumeBackgroundSessionMock).toHaveBeenCalledWith("bg_1", { detach: true });

    await user.click(screen.getByRole("button", { name: "Pause" }));
    expect(pauseBackgroundSessionMock).toHaveBeenCalledWith("bg_1");

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(cancelBackgroundSessionMock).toHaveBeenCalledWith("bg_1");

    await user.click(screen.getByRole("button", { name: "Branch from this point" }));
    expect(resumeBackgroundSessionMock).toHaveBeenCalledWith("bg_1", {
      detach: true,
      from_event_id: 12,
      resume_cursor: "apr_1",
    });
  });

  it("launches a background session with default runtime controls", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(await screen.findByPlaceholderText("Inspect the failing CI run and propose a fix"), "Inspect the queue");
    await user.click(screen.getByRole("button", { name: "Launch agent" }));

    await waitFor(() => expect(backgroundSessionStartMock).toHaveBeenCalledWith({
      goal: "Inspect the queue",
      title: "",
      cwd: null,
      engine: "native",
      runner_kind: "chat",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "auto",
      top_k: 12,
      agent_profile: "default",
      permission_mode: "ask",
      approval_mode: "safe",
      think_level: "high",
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
  });

  it("maps Codex bridge launches to Codex approval modes", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(await screen.findByPlaceholderText("Inspect the failing CI run and propose a fix"), "Review bridge wiring");
    await user.selectOptions(screen.getByLabelText("Engine"), "codex");
    await user.click(screen.getByRole("button", { name: "Launch agent" }));

    await waitFor(() => expect(backgroundSessionStartMock).toHaveBeenCalledWith({
      goal: "Review bridge wiring",
      title: "",
      cwd: null,
      engine: "codex",
      runner_kind: "bridge",
      provider: "codex",
      model: null,
      web_mode: "auto",
      top_k: 12,
      agent_profile: "default",
      permission_mode: null,
      approval_mode: "suggest",
      think_level: "high",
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
  });
});

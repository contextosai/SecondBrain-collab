import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import ChatPage from "./ChatPage";
import type { ChatSessionDetail, ImprovementRunReport, SessionOverview, UiBootstrap } from "../types";
import { api } from "../lib/api";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";

vi.mock("../lib/api", () => ({
  api: {
    bootstrap: vi.fn(),
    projects: vi.fn(),
    sessions: vi.fn(),
    sessionDetail: vi.fn(),
    sendChat: vi.fn(),
    cancelChatTurn: vi.fn(),
    streamBackgroundSessionEvents: vi.fn(),
    runSessionImprovement: vi.fn(),
    resumeBackgroundSession: vi.fn(),
    cancelBackgroundSession: vi.fn(),
    approve: vi.fn(),
    deny: vi.fn(),
    deleteSession: vi.fn(),
  },
}));

vi.mock("../components/Toast", () => ({
  useToast: () => ({ addToast: vi.fn() }),
}));

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <WsProvider client={noopWsClient()} invalidateAllOnResume={false}>
        <MemoryRouter initialEntries={["/conversations/sess_1"]}>
          <Routes>
            <Route path="/conversations/:sessionId" element={<ChatPage />} />
          </Routes>
        </MemoryRouter>
      </WsProvider>
    </QueryClientProvider>,
  );
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function minimalBootstrap(): UiBootstrap {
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
      agent_profiles: [
        {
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
        },
      ],
      permission_modes: ["ask"],
      approval_modes: ["safe"],
      web_modes: ["auto"],
      think_levels: ["medium"],
    },
    counts: { pending_approvals: 0, workflow_automations: 0 },
    feature_flags: {},
  };
}

function minimalSession(overrides: Partial<SessionOverview> = {}): SessionOverview {
  return {
    session_id: "sess_1",
    title: "Quota view",
    provider: "openai",
    model: "gpt-5-mini",
    web_mode: "off",
    updated_at: "2026-04-07T10:00:00Z",
    created_at: "2026-04-07T09:00:00Z",
    message_count: 2,
    last_message_preview: "Quota status.",
    ...overrides,
  };
}

const bootstrapMock = vi.mocked(api.bootstrap);
const projectsMock = vi.mocked(api.projects);
const sessionsMock = vi.mocked(api.sessions);
const sessionDetailMock = vi.mocked(api.sessionDetail);
const sendChatMock = vi.mocked(api.sendChat);
const cancelChatTurnMock = vi.mocked(api.cancelChatTurn);
const streamBackgroundSessionEventsMock = vi.mocked(api.streamBackgroundSessionEvents);
const runSessionImprovementMock = vi.mocked(api.runSessionImprovement);

describe("ChatPage", () => {
  beforeEach(() => {
    projectsMock.mockResolvedValue({ projects: [] });
    cancelChatTurnMock.mockResolvedValue({
      cancelled: true,
      status: "cancel_requested",
      session_id: "sess_1",
    });
  });

  afterEach(() => {
    bootstrapMock.mockReset();
    projectsMock.mockReset();
    sessionsMock.mockReset();
    sessionDetailMock.mockReset();
    sendChatMock.mockReset();
    cancelChatTurnMock.mockReset();
    streamBackgroundSessionEventsMock.mockReset();
    runSessionImprovementMock.mockReset();
  });

  it("renders improve session action and streams the modal summary", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
          { name: "anthropic", configured: true, default_model: "claude-sonnet-4" },
        ],
        agent_profiles: [
          {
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
          },
          {
            name: "planner",
            description: "Planner",
            web_mode: "on",
            think_level: "high",
            top_k: 12,
            max_steps: 20,
            timeout_s: 120,
            tool_sets: ["code", "research"],
            lane: "planner",
            is_default: false,
          },
        ],
        permission_modes: ["ask"],
        approval_modes: ["safe", "full"],
        web_modes: ["auto"],
        think_levels: ["medium"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const sessions: SessionOverview[] = [
      {
        session_id: "sess_1",
        title: "Improve this session",
        provider: "openai",
        model: "gpt-5-mini",
        web_mode: "off",
        updated_at: "2026-04-07T10:00:00Z",
        created_at: "2026-04-07T09:00:00Z",
        message_count: 2,
        last_message_preview: "Make the answer sharper.",
      },
    ];
    const detail: ChatSessionDetail = {
      session: sessions[0],
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 2, event_count: 0, tool_call_count: 0 },
    };
    const report: ImprovementRunReport = {
      run_id: "impr-1",
      batch_id: "session-batch-1",
      created_at: "2026-04-07T10:01:00Z",
      finished_at: "2026-04-07T10:02:00Z",
      status: "completed",
      artifacts_dir: "/tmp/improvement",
      intake_path: "/tmp/improvement/intake.json",
      route_runs: [],
      case_results: [],
      session_summary: {
        session_id: "sess_1",
        route: "repl_prompt",
        lane: "repl_prompt",
        source_case_id: "case-1",
        metric_threshold: 90,
        judge_threshold: 90,
        baseline_deterministic_score: 44,
        baseline_judge: {
          helpfulness: 70,
          groundedness: 72,
          tool_restraint: 90,
          clarity: 71,
          overall_quality: 72,
          average: 75,
          bottleneck: "helpfulness",
          rationale: "Baseline answer is incomplete.",
        },
        thresholds_met: true,
        best_iteration: 1,
        iterations: [
          {
            iteration: 1,
            run_id: "run-1",
            status: "kept",
            deterministic_score: 93,
            llm_judge_average: 94,
            judge_scores: {
              helpfulness: 94,
              groundedness: 93,
              tool_restraint: 96,
              clarity: 93,
              overall_quality: 94,
              average: 94,
              bottleneck: "none",
              rationale: "The improved answer is direct and grounded.",
            },
            replay_passed: true,
            replay_score: 1,
            guard_regressed: false,
            thresholds_met: true,
            candidate_commit: "commit-1",
            notes: [],
            metadata: {},
          },
        ],
        remaining_risks: ["Monitor broader regressions."],
        synthetic_guard_summary: {},
        metadata: {},
      },
      metadata: { session_id: "sess_1" },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: sessions as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "improvement_started", payload: { batch_id: "session-batch-1", session_id: "sess_1", route: "repl_prompt" } });
      onEvent({
        type: "improvement_iteration",
        payload: {
          batch_id: "session-batch-1",
          session_id: "sess_1",
          iteration: 1,
          run_id: "run-1",
          status: "kept",
          deterministic_score: 93,
          llm_judge_average: 94,
          guard_regressed: false,
          thresholds_met: true,
          notes: [],
          metadata: {},
        },
      });
      onEvent({
        type: "improvement_completed",
        payload: {
          batch_id: "session-batch-1",
          session_id: "sess_1",
          thresholds_met: true,
          report,
        },
      });
    });

    renderPage();

    const button = await screen.findByRole("button", { name: "Improve session" });
    await userEvent.click(button);

    expect(await screen.findByText("Session Improvement")).toBeTruthy();
    expect(screen.getByText("Best Deterministic")).toBeTruthy();
    expect(screen.getByText("93.0")).toBeTruthy();
    expect(screen.getByText("Iteration 1")).toBeTruthy();
    expect(screen.getByText("Monitor broader regressions.")).toBeTruthy();
    await waitFor(() => {
      expect(runSessionImprovementMock).toHaveBeenCalled();
    });
  });

  it("renders decision record ids in the turn summary", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
          { name: "anthropic", configured: true, default_model: "claude-sonnet-4" },
        ],
        agent_profiles: [
          {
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
          },
          {
            name: "planner",
            description: "Planner",
            web_mode: "on",
            think_level: "high",
            top_k: 12,
            max_steps: 20,
            timeout_s: 120,
            tool_sets: ["code", "research"],
            lane: "planner",
            is_default: false,
          },
        ],
        permission_modes: ["ask"],
        approval_modes: ["safe"],
        web_modes: ["auto"],
        think_levels: ["medium"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Decision surfaced",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "off",
      updated_at: "2026-04-07T10:00:00Z",
      created_at: "2026-04-07T09:00:00Z",
      message_count: 2,
      last_message_preview: "Show the decision ids.",
    };
    const detail: ChatSessionDetail = {
      session,
      messages: [
        { role: "user", content: "Plan the roadmap." },
        {
          role: "assistant",
          content: "Here is the plan.",
          metadata: {
            turn_summary: {
              cognition_summary: { headline: "Advance the planning thread", confidence: 0.82 },
              decision_record_ids: ["dec_plan_1", "dec_plan_2"],
              next_actions: ["Draft the next three milestones"],
            },
          },
        },
      ],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 2, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    expect(await screen.findByText("Turn Summary")).toBeTruthy();
    expect(screen.getByText("decisions: dec_plan_1, dec_plan_2")).toBeTruthy();
  });

  it("subscribes to background session events and merges them into the timeline", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
        ],
        agent_profiles: [
          {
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
          },
        ],
        permission_modes: ["ask"],
        approval_modes: ["safe", "full"],
        web_modes: ["auto"],
        think_levels: ["medium"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Background run",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "auto",
      updated_at: "2026-04-21T10:00:00Z",
      created_at: "2026-04-21T09:00:00Z",
      message_count: 1,
      last_message_preview: "Run agentic task",
      background_session: {
        session_id: "sess_1",
        engine: "native",
        runner_kind: "agentic",
        status: "running",
        title: "Background run",
        goal: "Inspect the repo",
        cwd: "/opt/SecondBrain",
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
        created_at: "2026-04-21T09:00:00Z",
        updated_at: "2026-04-21T10:00:00Z",
      },
    };
    const detail: ChatSessionDetail = {
      session,
      background_session: session.background_session,
      checkpoints: [],
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session as unknown as Record<string, unknown>] });
    sessionDetailMock.mockResolvedValue(detail);
    streamBackgroundSessionEventsMock.mockImplementation(async (_sessionId, onEvent) => {
      onEvent({
        type: "step_progress",
        payload: {
          session_id: "sess_1",
          step_id: "step-1",
          description: "Inspect files",
          status: "running",
          wave: 0,
        },
      });
      onEvent({
        type: "session_checkpoint",
        payload: {
          session_id: "sess_1",
          sequence: 1,
          checkpoint_type: "step",
          status: "running",
          summary_text: "step-1 running: Inspect files",
        },
      });
    });

    renderPage();

    expect(await screen.findByText("Turn timeline")).toBeTruthy();
    expect(await screen.findByText("Step step-1 running")).toBeTruthy();
    expect(await screen.findByText("Checkpoint: step-1 running: Inspect files")).toBeTruthy();
    await waitFor(() => {
      expect(streamBackgroundSessionEventsMock).toHaveBeenCalled();
    });
  });

  it("applies streamed session-state patches from slash commands", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
          { name: "anthropic", configured: true, default_model: "claude-sonnet-4" },
        ],
        agent_profiles: [
          {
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
          },
          {
            name: "planner",
            description: "Planner",
            web_mode: "on",
            think_level: "high",
            top_k: 12,
            max_steps: 20,
            timeout_s: 120,
            tool_sets: ["code", "research"],
            lane: "planner",
            is_default: false,
          },
        ],
        permission_modes: ["ask", "plan"],
        approval_modes: ["safe"],
        web_modes: ["auto", "on", "off"],
        think_levels: ["medium", "high"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Slash command session",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "off",
      updated_at: "2026-04-07T10:00:00Z",
      created_at: "2026-04-07T09:00:00Z",
      message_count: 1,
      last_message_preview: "/status",
    };
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      onEvent({
        type: "session_state",
        payload: {
          session_id: "sess_1",
          provider: "openai",
          model: "gpt-5-mini",
          web_mode: "on",
          agent_profile: "default",
          permission_mode: "plan",
          approval_mode: "full",
          think_level: "high",
          top_k: 12,
          antahkarana_enabled: false,
          skills_enabled: false,
          skills_debug: true,
          tool_sets: ["code", "research"],
        },
      });
      onEvent({
        type: "completed",
        payload: {
          session_id: "sess_1",
          text: "Web mode set to on",
        },
      });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Advanced" }));
    expect((screen.getByTitle("Web mode") as HTMLSelectElement).value).toBe("off");

    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "/web on");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(sendChatMock).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect((screen.getByTitle("Web mode") as HTMLSelectElement).value).toBe("on");
    });
    expect((screen.getByTitle("Permission mode") as HTMLSelectElement).value).toBe("plan");
    expect((screen.getByTitle("Approval mode") as HTMLSelectElement).value).toBe("full");
    expect((screen.getByTitle("Top-k") as HTMLInputElement).value).toBe("12");
    expect((screen.getByTitle("Antahkarana runtime responsibilities") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByTitle("Skills routing") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByTitle("Skills debug") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByTitle("Tool set: code") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByTitle("Tool set: research") as HTMLInputElement).checked).toBe(true);
  });

  it("sends advanced runtime controls with chat turns", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
          { name: "anthropic", configured: true, default_model: "claude-sonnet-4" },
        ],
        agent_profiles: [
          {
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
          },
          {
            name: "planner",
            description: "Planner",
            web_mode: "on",
            think_level: "high",
            top_k: 12,
            max_steps: 20,
            timeout_s: 120,
            tool_sets: ["code", "research"],
            lane: "planner",
            is_default: false,
          },
        ],
        permission_modes: ["ask", "plan"],
        approval_modes: ["safe", "full"],
        web_modes: ["auto", "on", "off"],
        think_levels: ["medium", "high"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Advanced controls",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "off",
      updated_at: "2026-04-07T10:00:00Z",
      created_at: "2026-04-07T09:00:00Z",
      message_count: 1,
      last_message_preview: "Ready.",
    };
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    projectsMock.mockResolvedValue({
      projects: [{
        project_id: "proj_alpha",
        name: "Alpha",
        status: "active",
        priority: "high",
        created_at: "2026-04-07T09:00:00Z",
        task_count: 0,
        open_task_count: 0,
        commitment_count: 0,
        open_commitment_count: 0,
      }],
    });
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      onEvent({ type: "completed", payload: { session_id: "sess_1", text: "Done" } });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Advanced" }));
    await waitFor(() => {
      expect((screen.getByTitle("Project workspace") as HTMLSelectElement).options.length).toBe(2);
    });
    fireEvent.change(screen.getByTitle("Top-k"), { target: { value: "14" } });
    await userEvent.click(screen.getByTitle("Antahkarana runtime responsibilities"));
    await userEvent.click(screen.getByTitle("Skills routing"));
    await userEvent.click(screen.getByTitle("Skills debug"));
    fireEvent.change(screen.getByTitle("Project workspace"), { target: { value: "proj_alpha" } });

    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "Use the advanced controls.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(sendChatMock).toHaveBeenCalled();
    });
    expect(sendChatMock).toHaveBeenCalledWith(
      expect.objectContaining({
        top_k: 14,
        project_id: "proj_alpha",
        antahkarana_enabled: false,
        skills_enabled: false,
        skills_debug: true,
        tool_sets: ["default"],
      }),
      expect.any(Function),
      expect.objectContaining({ signal: expect.any(Object) }),
    );
  });

  it("sends backend conversation mode and applies streamed plan artifacts", async () => {
    const bootstrap = minimalBootstrap();
    bootstrap.runtime.permission_modes = ["ask", "plan"];
    bootstrap.runtime.approval_modes = ["read_only", "safe"];
    const session = minimalSession({
      title: "Plan apply",
      last_message_preview: "Ready.",
    });
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 0, tool_call_count: 0 },
    };
    const planPayload = {
      plan_id: "plan_123",
      goal: "Design rollout",
      summary: "Ship plan/apply parity",
      steps: ["Inspect chat runtime", "Wire UI apply"],
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      if (sendChatMock.mock.calls.length === 1) {
        onEvent({ type: "plan_artifact", payload: planPayload });
        onEvent({
          type: "completed",
          payload: {
            session_id: "sess_1",
            text: "Here is the plan.",
            plan_artifact: planPayload,
          },
        });
      } else {
        onEvent({
          type: "plan_applied",
          payload: { plan_id: "plan_123", session_id: "sess_1", source: "serve_chat" },
        });
        onEvent({ type: "completed", payload: { session_id: "sess_1", text: "Applied." } });
      }
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Plan" }));
    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "Design rollout");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(sendChatMock).toHaveBeenCalledTimes(1);
    });
    expect(sendChatMock.mock.calls[0][0]).toEqual(
      expect.objectContaining({
        conversation_mode: "plan",
        apply_plan_id: null,
      }),
    );
    expect(await screen.findByText("Plan ready")).toBeTruthy();
    expect(screen.getByText("Ship plan/apply parity")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(sendChatMock).toHaveBeenCalledTimes(2);
    });
    expect(sendChatMock.mock.calls[1][0]).toEqual(
      expect.objectContaining({
        message: "Apply plan plan_123",
        conversation_mode: "execute",
        apply_plan_id: "plan_123",
        permission_mode: "ask",
        approval_mode: "safe",
      }),
    );
  });

  it("renders persisted plan artifacts with an Apply action", async () => {
    const bootstrap = minimalBootstrap();
    const session = minimalSession({
      title: "Persisted plan",
      last_message_preview: "Plan saved.",
    });
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [
        {
          event_id: 7,
          session_id: "sess_1",
          ts: "2026-04-07T10:01:00Z",
          type: "plan_artifact",
          payload: {
            plan_id: "plan_persisted",
            goal: "Persist apply action",
            summary: "Persisted plan is ready",
          },
        },
      ],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 1, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      onEvent({ type: "completed", payload: { session_id: "sess_1", text: "Applied." } });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    expect(await screen.findByText("Plan ready")).toBeTruthy();
    expect(screen.getByText("Persisted plan is ready")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(sendChatMock).toHaveBeenCalled();
    });
    expect(sendChatMock.mock.calls[0][0]).toEqual(
      expect.objectContaining({
        message: "Apply plan plan_persisted",
        conversation_mode: "execute",
        apply_plan_id: "plan_persisted",
        permission_mode: "ask",
        approval_mode: "safe",
      }),
    );
  });

  it("rehydrates controls when a later persisted session_state arrives for the same session", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
          { name: "local", configured: true, default_model: "local-echo" },
        ],
        agent_profiles: [
          {
            name: "default",
            description: "Default",
            web_mode: "off",
            think_level: "off",
            top_k: 5,
            max_steps: 10,
            timeout_s: 60,
            tool_sets: ["code", "git"],
            lane: "repl_prompt",
            is_default: true,
          },
          {
            name: "planner",
            description: "Planner",
            web_mode: "auto",
            think_level: "high",
            top_k: 6,
            max_steps: 20,
            timeout_s: 120,
            tool_sets: ["code", "research"],
            lane: "planner",
            is_default: false,
          },
        ],
        permission_modes: ["ask"],
        approval_modes: ["safe"],
        web_modes: ["auto", "on", "off"],
        think_levels: ["off", "high"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Hydration parity",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "off",
      updated_at: "2026-04-07T10:00:00Z",
      created_at: "2026-04-07T09:00:00Z",
      message_count: 1,
      last_message_preview: "Ready.",
    };
    const initialDetail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 0, tool_call_count: 0 },
    };
    const updatedDetail: ChatSessionDetail = {
      ...initialDetail,
      events: [
        {
          event_id: 42,
          session_id: "sess_1",
          ts: "2026-04-07T10:01:00Z",
          type: "session_state",
          payload: {
            session_id: "sess_1",
            provider: "local",
            model: "local-echo",
            web_mode: "auto",
            agent_profile: "planner",
            permission_mode: "ask",
            approval_mode: "safe",
            think_level: "high",
            top_k: 6,
            antahkarana_enabled: false,
            skills_enabled: true,
            skills_debug: false,
            tool_sets: ["code", "research"],
          },
        },
      ],
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock
      .mockResolvedValueOnce(initialDetail)
      .mockResolvedValue(updatedDetail);
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      onEvent({ type: "completed", payload: { session_id: "sess_1", text: "Done" } });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Advanced" }));
    expect((screen.getByTitle("Think level") as HTMLSelectElement).value).toBe("off");
    expect((screen.getByTitle("Top-k") as HTMLInputElement).value).toBe("5");

    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "Rehydrate from persisted state.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(sessionDetailMock).toHaveBeenCalledTimes(2);
    });
    await waitFor(() => {
      expect((screen.getByTitle("Provider") as HTMLSelectElement).value).toBe("local");
    });
    expect((screen.getByTitle("Profile") as HTMLSelectElement).value).toBe("planner");
    expect((screen.getByTitle("Think level") as HTMLSelectElement).value).toBe("high");
    expect((screen.getByTitle("Top-k") as HTMLInputElement).value).toBe("6");
    expect((screen.getByTitle("Web mode") as HTMLSelectElement).value).toBe("auto");
    expect((screen.getByTitle("Tool set: code") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByTitle("Tool set: research") as HTMLInputElement).checked).toBe(true);
  });

  it("does not let bootstrap defaults clobber hydrated session state on reload", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
          { name: "local", configured: true, default_model: "local-echo" },
        ],
        agent_profiles: [
          {
            name: "default",
            description: "Default",
            web_mode: "off",
            think_level: "off",
            top_k: 5,
            max_steps: 10,
            timeout_s: 60,
            tool_sets: ["code", "git"],
            lane: "repl_prompt",
            is_default: true,
          },
          {
            name: "planner",
            description: "Planner",
            web_mode: "auto",
            think_level: "high",
            top_k: 6,
            max_steps: 20,
            timeout_s: 120,
            tool_sets: ["code", "research"],
            lane: "planner",
            is_default: false,
          },
        ],
        permission_modes: ["ask"],
        approval_modes: ["safe"],
        web_modes: ["auto", "on", "off"],
        think_levels: ["off", "high"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Reload parity",
      provider: "local",
      model: "local-echo",
      web_mode: "auto",
      updated_at: "2026-04-07T10:00:00Z",
      created_at: "2026-04-07T09:00:00Z",
      message_count: 1,
      last_message_preview: "Ready.",
    };
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [
        {
          event_id: 99,
          session_id: "sess_1",
          ts: "2026-04-07T10:01:00Z",
          type: "session_state",
          payload: {
            session_id: "sess_1",
            status: "turn_started",
            provider: "local",
            model: "local-echo",
            web_mode: "auto",
            agent_profile: "planner",
            permission_mode: "ask",
            approval_mode: "safe",
            think_level: "high",
            top_k: 6,
            antahkarana_enabled: false,
            skills_enabled: true,
            skills_debug: false,
            tool_sets: ["code", "research"],
          },
        },
      ],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 1, tool_call_count: 0 },
    };
    const bootstrapGate = deferred<UiBootstrap>();

    bootstrapMock.mockImplementation(() => bootstrapGate.promise);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Advanced" }));
    await waitFor(() => {
      expect(screen.getByText("local · local-echo · planner")).toBeTruthy();
    });
    expect((screen.getByTitle("Think level") as HTMLSelectElement).value).toBe("high");
    expect((screen.getByTitle("Top-k") as HTMLInputElement).value).toBe("6");

    bootstrapGate.resolve(bootstrap);

    await waitFor(() => {
      expect((screen.getByTitle("Provider") as HTMLSelectElement).value).toBe("local");
    });
    expect((screen.getByTitle("Profile") as HTMLSelectElement).value).toBe("planner");
    expect((screen.getByTitle("Think level") as HTMLSelectElement).value).toBe("high");
    expect((screen.getByTitle("Top-k") as HTMLInputElement).value).toBe("6");
    expect((screen.getByTitle("Web mode") as HTMLSelectElement).value).toBe("auto");
    expect((screen.getByTitle("Tool set: code") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByTitle("Tool set: research") as HTMLInputElement).checked).toBe(true);
  });

  it("applies profile defaults and provider defaults like the REPL runtime", async () => {
    const bootstrap: UiBootstrap = {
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
        providers: [
          { name: "openai", configured: true, default_model: "gpt-5-mini" },
          { name: "anthropic", configured: true, default_model: "claude-sonnet-4" },
        ],
        agent_profiles: [
          {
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
          },
          {
            name: "planner",
            description: "Planner",
            web_mode: "on",
            think_level: "high",
            top_k: 12,
            max_steps: 20,
            timeout_s: 120,
            tool_sets: ["code", "research"],
            lane: "planner",
            is_default: false,
          },
        ],
        permission_modes: ["ask", "plan"],
        approval_modes: ["safe", "full"],
        web_modes: ["auto", "on", "off"],
        think_levels: ["medium", "high"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Profile parity",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "off",
      updated_at: "2026-04-07T10:00:00Z",
      created_at: "2026-04-07T09:00:00Z",
      message_count: 1,
      last_message_preview: "Ready.",
    };
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      onEvent({ type: "completed", payload: { session_id: "sess_1", text: "Done" } });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Advanced" }));
    fireEvent.change(screen.getByTitle("Profile"), { target: { value: "planner" } });

    expect((screen.getByTitle("Web mode") as HTMLSelectElement).value).toBe("on");
    expect((screen.getByTitle("Think level") as HTMLSelectElement).value).toBe("high");
    expect((screen.getByTitle("Top-k") as HTMLInputElement).value).toBe("12");
    expect((screen.getByTitle("Tool set: code") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByTitle("Tool set: research") as HTMLInputElement).checked).toBe(true);

    fireEvent.change(screen.getByTitle("Provider"), { target: { value: "anthropic" } });
    expect((screen.getByTitle("Model override") as HTMLInputElement).value).toBe("claude-sonnet-4");

    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "Use the planner defaults.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(sendChatMock).toHaveBeenCalled();
    });
    expect(sendChatMock).toHaveBeenCalledWith(
      expect.objectContaining({
        provider: "anthropic",
        model: "claude-sonnet-4",
        agent_profile: "planner",
        web_mode: "on",
        think_level: "high",
        top_k: 12,
        tool_sets: ["code", "research"],
      }),
      expect.any(Function),
      expect.objectContaining({ signal: expect.any(Object) }),
    );
  });

  it("renders skill routing explain data in the inspector", async () => {
    const bootstrap: UiBootstrap = {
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
        agent_profiles: [
          {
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
          },
        ],
        permission_modes: ["ask"],
        approval_modes: ["safe"],
        web_modes: ["auto"],
        think_levels: ["medium"],
      },
      counts: { pending_approvals: 0, workflow_automations: 0 },
      feature_flags: {},
    };
    const session: SessionOverview = {
      session_id: "sess_1",
      title: "Skill explain",
      provider: "openai",
      model: "gpt-5-mini",
      web_mode: "off",
      updated_at: "2026-04-07T10:00:00Z",
      created_at: "2026-04-07T09:00:00Z",
      message_count: 2,
      last_message_preview: "Show selected skills.",
    };
    const detail: ChatSessionDetail = {
      session,
      messages: [
        { role: "user", content: "Review this code." },
        {
          role: "assistant",
          content: "Here is the review.",
          metadata: {
            turn_summary: {
              selected_skills: ["reviewer"],
              skill_explain: {
                selected: ["reviewer"],
                decisions: [
                  { skill_name: "reviewer", selected: true, score: 0.912, matched_keywords: ["review"] },
                  { skill_name: "planner", selected: false, score: 0.221, penalties: ["intent_mismatch"] },
                ],
              },
            },
          },
        },
      ],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 2, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(bootstrap);
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Context" }));
    expect(await screen.findByText("Skill routing")).toBeTruthy();
    expect(screen.getByText("selected: reviewer · score 0.912 · keywords review")).toBeTruthy();
    expect(screen.getByText("rejected: planner · score 0.221 · penalties intent_mismatch")).toBeTruthy();
  });

  it("renders persisted session quota meters and decision signals", async () => {
    const session = minimalSession();
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      quota: {
        budget: {
          input_tokens: 1000,
          output_tokens: 500,
          cache_read_tokens: 80,
          cache_creation_tokens: 20,
          total_tokens: 1500,
          max_session_tokens: 2000,
          remaining_session_tokens: 500,
          cost_usd: 0.75,
          max_cost_usd: 1,
          remaining_cost_usd: 0.25,
          context_usage_pct: 80,
          max_context_usage_pct: 95,
          usage_available: true,
        },
        decision: {
          status: "warned",
          reason: "Quota warning threshold crossed.",
          warnings: [
            {
              code: "token_budget_warning",
              label: "Token budget warning",
              severity: "warning",
              detail: "Session usage is near the token budget.",
              value: 1500,
              threshold: 1600,
            },
          ],
          breaches: [],
          mode: "approval",
          stage: "session_detail",
        },
      },
      stats: { message_count: 2, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(minimalBootstrap());
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Quota" }));
    expect(await screen.findByText("Session quota")).toBeTruthy();
    expect(screen.getByText("warned")).toBeTruthy();
    expect(screen.getByText("1,500 / 2,000")).toBeTruthy();
    expect(screen.getByText("$0.75 / $1.00")).toBeTruthy();
    expect(screen.getByText("80.0% / 95.0%")).toBeTruthy();
    expect(screen.getByText("Token budget warning")).toBeTruthy();
    expect(screen.getByText("Session usage is near the token budget.")).toBeTruthy();
  });

  it("renders per-turn quota badges and unavailable usage explicitly", async () => {
    const session = minimalSession({ title: "Turn usage" });
    const detail: ChatSessionDetail = {
      session,
      messages: [
        { role: "user", content: "Show usage." },
        {
          role: "assistant",
          content: "Usage included.",
          metadata: {
            turn_summary: {
              input_tokens: 120,
              output_tokens: 30,
              cache_read_tokens: 10,
              cost_usd: 0.0004,
              quota: {
                total_tokens: 150,
                max_session_tokens: 1000,
                remaining_session_tokens: 850,
                cost_usd: 0.0004,
              },
            },
          },
        },
        { role: "user", content: "Bridge result." },
        {
          role: "assistant",
          content: "Bridge usage is unknown.",
          metadata: {
            turn_summary: {
              usage_available: false,
            },
          },
        },
      ],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 4, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(minimalBootstrap());
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    expect(await screen.findByText("↑120 · ↓30 tok · cache read 10 · $0.0004")).toBeTruthy();
    expect(screen.getByText("quota: 150 tokens · 850 remaining · $0.0004")).toBeTruthy();
    expect(screen.getByText("usage unavailable")).toBeTruthy();
  });

  it("renders live stream quota before session detail refreshes", async () => {
    const session = minimalSession({ title: "Live quota", message_count: 0 });
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 0, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(minimalBootstrap());
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    const streamHold = deferred<void>();
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      onEvent({
        type: "usage",
        payload: {
          input_tokens: 40,
          output_tokens: 10,
          total_tokens: 50,
          usage_available: true,
          quota: {
            total_tokens: 50,
            max_session_tokens: 100,
            remaining_session_tokens: 50,
            cost_usd: 0.01,
            max_cost_usd: 1,
            context_usage_pct: 20,
            max_context_usage_pct: 95,
          },
        },
      });
      await streamHold.promise;
      onEvent({ type: "completed", payload: { session_id: "sess_1", text: "Done" } });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Quota" }));
    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "Show live quota.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText("50 / 100")).toBeTruthy();
    expect(screen.getByText("$0.01 / $1.00")).toBeTruthy();
    await act(async () => {
      streamHold.resolve();
      await streamHold.promise;
    });
  });

  it("renders persisted thinking and reflection traces collapsed in assistant turns", async () => {
    const thinkingText = "Compare constraints before answering.";
    const reflectionText = "The next answer should stay concrete.";
    const session = minimalSession({ title: "Trace view" });
    const detail: ChatSessionDetail = {
      session,
      messages: [
        { role: "user", content: "Show trace." },
        {
          role: "assistant",
          content: "Trace-backed answer.",
          metadata: {
            turn_summary: {
              thinking_text: thinkingText,
              reflection_text: reflectionText,
              thinking_char_count: thinkingText.length,
              reflection_char_count: reflectionText.length,
            },
          },
        },
      ],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 2, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(minimalBootstrap());
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    expect(await screen.findByText("Trace-backed answer.")).toBeTruthy();
    expect(screen.getByText(`trace: thinking ${thinkingText.length} chars · reflection ${reflectionText.length} chars`)).toBeTruthy();
    expect(screen.getByText("Thinking traces")).toBeTruthy();
    expect(screen.getByText(`thinking: ${thinkingText.length} chars`)).toBeTruthy();
    expect(screen.queryByText(thinkingText)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: /Thinking trace/ }));
    expect(screen.getByText(thinkingText)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: /Reflection/ }));
    expect(screen.getByText(reflectionText)).toBeTruthy();
  });

  it("renders live thinking traces before assistant text is available", async () => {
    const session = minimalSession({ title: "Live trace", message_count: 0 });
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 0, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(minimalBootstrap());
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    const streamHold = deferred<void>();
    sendChatMock.mockImplementation(async (_payload, onEvent) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      onEvent({
        type: "step_progress",
        payload: { step_id: "plan", status: "running", wave: 0, description: "Inspect runtime state" },
      });
      onEvent({ type: "thinking", payload: { text: "Live provider trace." } });
      await streamHold.promise;
      onEvent({
        type: "completed",
        payload: {
          session_id: "sess_1",
          text: "Done",
          thinking_text: "Live provider trace.",
        },
      });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "Show live trace.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText("step plan · running · Inspect runtime state")).toBeTruthy();
    const thinkingButton = await screen.findByRole("button", { name: /Thinking/ });
    expect(screen.queryByText("Live provider trace.")).toBeNull();
    await userEvent.click(thinkingButton);
    expect(screen.getByText("Live provider trace.")).toBeTruthy();

    await act(async () => {
      streamHold.resolve();
      await streamHold.promise;
    });
  });

  it("stops an active chat stream from the UI", async () => {
    const session = minimalSession({ title: "Stop stream", message_count: 0 });
    const detail: ChatSessionDetail = {
      session,
      messages: [],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 0, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(minimalBootstrap());
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    sendChatMock.mockImplementation(async (_payload, onEvent, init?: RequestInit) => {
      onEvent({ type: "session", payload: { session_id: "sess_1" } });
      await new Promise<void>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      });
    });
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    const composer = screen.getByPlaceholderText(
      "Continue the conversation… (Enter to send, Shift+Enter for newline)",
    );
    await userEvent.type(composer, "This turn should stop.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: "Stop" }).length).toBeGreaterThan(0);
    });
    await userEvent.click(screen.getAllByRole("button", { name: "Stop" })[0]);

    await waitFor(() => {
      expect(cancelChatTurnMock).toHaveBeenCalledWith("sess_1");
    });
    expect(await screen.findByText("Turn stopped by operator.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Send" })).toBeTruthy();
  });

  it("keeps sessions without quota payload renderable", async () => {
    const session = minimalSession({ title: "No quota" });
    const detail: ChatSessionDetail = {
      session,
      messages: [{ role: "assistant", content: "No quota metadata." }],
      events: [],
      tool_calls: [],
      cognition: null,
      stats: { message_count: 1, event_count: 0, tool_call_count: 0 },
    };

    bootstrapMock.mockResolvedValue(minimalBootstrap());
    sessionsMock.mockResolvedValue({ sessions: [session] as unknown as Array<Record<string, unknown>> });
    sessionDetailMock.mockResolvedValue(detail);
    runSessionImprovementMock.mockResolvedValue(undefined as never);

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Quota" }));
    expect(await screen.findByText("Session quota")).toBeTruthy();
    expect(screen.getByText("No quota usage has been recorded for this session yet.")).toBeTruthy();
    expect(screen.getByText("No quota metadata.")).toBeTruthy();
  });
});

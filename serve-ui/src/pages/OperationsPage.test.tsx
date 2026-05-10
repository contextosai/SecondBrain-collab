import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import OperationsPage from "./OperationsPage";
import { api } from "../lib/api";
import { ToastProvider } from "../components/Toast";
import { WsProvider } from "../lib/ws-provider";
import type { WsClient } from "../lib/ws-client";

function noopWsClient(): WsClient {
  return {
    status: () => "open",
    subscribe: () => () => {},
    onStatusChange: (cb) => {
      cb("open");
      return () => {};
    },
    onResume: () => () => {},
    onReconnect: () => () => {},
    start: () => {},
    stop: () => {},
  };
}

vi.mock("../lib/api", () => ({
  api: {
    backgroundSessions: vi.fn(),
    backgroundSession: vi.fn(),
    backgroundSessionStart: vi.fn(),
    resumeBackgroundSession: vi.fn(),
    pauseBackgroundSession: vi.fn(),
    cancelBackgroundSession: vi.fn(),
    sessionAutomations: vi.fn(),
    sessionAutomation: vi.fn(),
    sessionAutomationCreate: vi.fn(),
    sessionAutomationRun: vi.fn(),
    sessionAutomationsRunDue: vi.fn(),
    sessionAutomationPause: vi.fn(),
    sessionAutomationResume: vi.fn(),
    sessionAutomationDelete: vi.fn(),
    workflowAutomations: vi.fn(),
    workflowAutomation: vi.fn(),
    workflowAutomationCreate: vi.fn(),
    workflowAutomationRun: vi.fn(),
    workflowAutomationsRunDue: vi.fn(),
    workflowAutomationPause: vi.fn(),
    workflowAutomationResume: vi.fn(),
    workflowAutomationDelete: vi.fn(),
    workforces: vi.fn(),
    workforce: vi.fn(),
    workforceRun: vi.fn(),
    workforceContinue: vi.fn(),
    workforceDeploy: vi.fn(),
    workforceDashboard: vi.fn(),
    workforcePromoteLesson: vi.fn(),
    workforceReviewProposal: vi.fn(),
    workforceRejectProposal: vi.fn(),
    automations: vi.fn(),
    automation: vi.fn(),
    automationRun: vi.fn(),
    automationPause: vi.fn(),
    automationResume: vi.fn(),
    integrations: vi.fn(),
    integration: vi.fn(),
    integrationSync: vi.fn(),
    integrationTest: vi.fn(),
  },
}));

function renderPage(initialEntry = "/operations?mode=backgroundSessions") {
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
            <OperationsPage />
          </MemoryRouter>
        </WsProvider>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const sessionAutomationsMock = vi.mocked(api.sessionAutomations);
const sessionAutomationMock = vi.mocked(api.sessionAutomation);
const sessionAutomationCreateMock = vi.mocked(api.sessionAutomationCreate);
const sessionAutomationsRunDueMock = vi.mocked(api.sessionAutomationsRunDue);
const backgroundSessionsMock = vi.mocked(api.backgroundSessions);
const backgroundSessionMock = vi.mocked(api.backgroundSession);
const backgroundSessionStartMock = vi.mocked(api.backgroundSessionStart);
const resumeBackgroundSessionMock = vi.mocked(api.resumeBackgroundSession);
const pauseBackgroundSessionMock = vi.mocked(api.pauseBackgroundSession);
const cancelBackgroundSessionMock = vi.mocked(api.cancelBackgroundSession);
const workflowAutomationsMock = vi.mocked(api.workflowAutomations);
const workflowAutomationMock = vi.mocked(api.workflowAutomation);
const workflowAutomationCreateMock = vi.mocked(api.workflowAutomationCreate);
const workflowAutomationsRunDueMock = vi.mocked(api.workflowAutomationsRunDue);
const workforcesMock = vi.mocked(api.workforces);
const workforceMock = vi.mocked(api.workforce);
const workforceRunMock = vi.mocked(api.workforceRun);
const workforceContinueMock = vi.mocked(api.workforceContinue);
const workforceDeployMock = vi.mocked(api.workforceDeploy);
const workforceDashboardMock = vi.mocked(api.workforceDashboard);
const workforcePromoteLessonMock = vi.mocked(api.workforcePromoteLesson);
const workforceReviewProposalMock = vi.mocked(api.workforceReviewProposal);
const workforceRejectProposalMock = vi.mocked(api.workforceRejectProposal);
const automationsMock = vi.mocked(api.automations);
const integrationsMock = vi.mocked(api.integrations);

describe("OperationsPage", () => {
  beforeEach(() => {
    backgroundSessionsMock.mockResolvedValue({ sessions: [] });
    sessionAutomationsMock.mockResolvedValue({ automations: [] });
    workflowAutomationsMock.mockResolvedValue({ automations: [] });
    workforcesMock.mockResolvedValue({ count: 0, errors: [], workforces: [] });
    workforceDashboardMock.mockResolvedValue({
      generated_at: "2026-04-29T00:00:00Z",
      workforce_id: null,
      runs: [],
      lessons: [],
      proposals: [],
      artifacts: [],
      summary: { run_count: 0, lesson_count: 0, pending_lesson_count: 0, proposal_count: 0 },
    });
    automationsMock.mockResolvedValue({ automations: [] });
    integrationsMock.mockResolvedValue({ integrations: [] });
  });

  afterEach(() => {
    backgroundSessionsMock.mockReset();
    backgroundSessionMock.mockReset();
    backgroundSessionStartMock.mockReset();
    resumeBackgroundSessionMock.mockReset();
    pauseBackgroundSessionMock.mockReset();
    cancelBackgroundSessionMock.mockReset();
    sessionAutomationsMock.mockReset();
    sessionAutomationMock.mockReset();
    sessionAutomationCreateMock.mockReset();
    sessionAutomationsRunDueMock.mockReset();
    workflowAutomationsMock.mockReset();
    workflowAutomationMock.mockReset();
    workflowAutomationCreateMock.mockReset();
    workflowAutomationsRunDueMock.mockReset();
    workforcesMock.mockReset();
    workforceMock.mockReset();
    workforceRunMock.mockReset();
    workforceContinueMock.mockReset();
    workforceDeployMock.mockReset();
    workforceDashboardMock.mockReset();
    workforcePromoteLessonMock.mockReset();
    workforceReviewProposalMock.mockReset();
    workforceRejectProposalMock.mockReset();
    automationsMock.mockReset();
    integrationsMock.mockReset();
  });

  it("renders background sessions and lets the operator launch and branch a session", async () => {
    backgroundSessionsMock.mockResolvedValue({
      sessions: [
        {
          session_id: "bg_1",
          title: "Scout backlog",
          goal: "Inspect the backlog and summarize blockers",
          engine: "native",
          runner_kind: "chat",
          status: "awaiting_approval",
          provider: "openai",
          model: "gpt-4.1-mini",
          web_mode: "auto",
          top_k: 8,
          agent_profile: "default",
          permission_mode: "ask",
          approval_mode: "safe",
          think_level: "medium",
          last_error: "",
          last_output: "Waiting on approval",
          metadata: {},
          created_at: "2026-04-22T00:00:00Z",
          updated_at: "2026-04-22T00:05:00Z",
        },
      ],
    });
    backgroundSessionMock.mockResolvedValue({
      session: {
        session_id: "bg_1",
        title: "Scout backlog",
        goal: "Inspect the backlog and summarize blockers",
        engine: "native",
        runner_kind: "chat",
        status: "awaiting_approval",
        provider: "openai",
        model: "gpt-4.1-mini",
        web_mode: "auto",
        top_k: 8,
        agent_profile: "default",
        permission_mode: "ask",
        approval_mode: "safe",
        think_level: "medium",
        last_error: "",
        last_output: "Waiting on approval",
        metadata: {},
        created_at: "2026-04-22T00:00:00Z",
        updated_at: "2026-04-22T00:05:00Z",
      },
      checkpoints: [
        {
          checkpoint_id: 1,
          session_id: "bg_1",
          sequence: 1,
          checkpoint_type: "approval",
          status: "awaiting_approval",
          summary_text: "Session is waiting for approval.",
          resume_cursor: "apr_123",
          created_at: "2026-04-22T00:05:00Z",
        },
      ],
      artifacts: [
        {
          artifact_id: "bga_1",
          session_id: "bg_1",
          artifact_type: "final_output",
          title: "Final output",
          uri: "session:bg_1:final",
          media_type: "text/plain",
          role: "final",
          metadata: {},
          created_at: "2026-04-22T00:05:00Z",
        },
      ],
      chat: {
        session: {
          session_id: "bg_1",
          title: "Scout backlog",
          provider: "openai",
          model: "gpt-4.1-mini",
          web_mode: "auto",
          updated_at: "2026-04-22T00:05:00Z",
          created_at: "2026-04-22T00:00:00Z",
          message_count: 2,
        },
        messages: [],
        events: [],
        tool_calls: [],
        stats: { message_count: 2, event_count: 3, tool_call_count: 0 },
        resume_points: [
          {
            event_id: 12,
            checkpoint_type: "approval",
            status: "awaiting_approval",
            summary_text: "Approval required to continue.",
            resume_cursor: "apr_123",
          },
        ],
        subagents: [
          {
            agent_id: "subagent_1",
            status: "running",
            agent_type: "research",
            summary: "Inspecting task graph state",
          },
        ],
      },
    });
    backgroundSessionStartMock.mockResolvedValue({
      session: {
        session_id: "bg_2",
        title: "Fresh scout",
      },
    });
    resumeBackgroundSessionMock.mockResolvedValue({
      session: {
        session_id: "bg_2",
      },
      branched: true,
    });
    pauseBackgroundSessionMock.mockResolvedValue({
      session: {
        session_id: "bg_1",
        status: "paused",
      },
    });
    cancelBackgroundSessionMock.mockResolvedValue({
      session: {
        session_id: "bg_1",
        status: "cancelled",
      },
    });
    sessionAutomationsMock.mockResolvedValue({ automations: [] });
    workflowAutomationsMock.mockResolvedValue({ automations: [] });
    automationsMock.mockResolvedValue({ automations: [] });
    integrationsMock.mockResolvedValue({ integrations: [] });

    renderPage();

    expect(await screen.findByText("Scout backlog")).toBeTruthy();

    await userEvent.type(screen.getByPlaceholderText("Optional title"), "Fresh scout");
    await userEvent.type(screen.getByPlaceholderText("Goal"), "Inspect the new incidents queue");
    await userEvent.type(screen.getByPlaceholderText("Optional working directory"), "/tmp/project");
    await userEvent.click(screen.getByRole("button", { name: "Launch session" }));

    expect(backgroundSessionStartMock).toHaveBeenCalledWith({
      goal: "Inspect the new incidents queue",
      title: "Fresh scout",
      cwd: "/tmp/project",
      engine: "native",
      runner_kind: "chat",
      detach: true,
      max_retries: 0,
      expires_at: null,
    });

    await userEvent.click((await screen.findAllByText("Scout backlog"))[0]);
    expect(await screen.findByText("Resume Points")).toBeTruthy();
    expect(screen.getByText("Delegated Work")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Pause session" }));
    expect(pauseBackgroundSessionMock).toHaveBeenCalledWith("bg_1");

    await userEvent.click(screen.getByRole("button", { name: "Cancel session" }));
    expect(cancelBackgroundSessionMock).toHaveBeenCalledWith("bg_1");

    await userEvent.click(screen.getByRole("button", { name: "Branch from this point" }));
    expect(resumeBackgroundSessionMock).toHaveBeenCalledWith("bg_1", {
      detach: true,
      from_event_id: 12,
      resume_cursor: "apr_123",
    });
  });

  it("renders session automations and creates a scout automation from the UI", async () => {
    backgroundSessionsMock.mockResolvedValue({ sessions: [] });
    sessionAutomationsMock.mockResolvedValue({
      automations: [
        {
          automation_id: "bga_1",
          name: "Scout Inbox",
          status: "active",
          schedule: "interval:900",
        },
      ],
    });
    sessionAutomationMock.mockResolvedValue({
      automation_id: "bga_1",
      name: "Scout Inbox",
      status: "active",
      schedule: "interval:900",
      prompt: "Scout the inbox for stale issues",
      engine: "native",
      runner_kind: "chat",
    });
    sessionAutomationCreateMock.mockResolvedValue({
      automation_id: "bga_2",
      name: "Scout Planner",
      status: "active",
      schedule: "interval:1200",
    });
    sessionAutomationsRunDueMock.mockResolvedValue({ count: 1, due_only: true, runs: [] });
    workflowAutomationsMock.mockResolvedValue({ automations: [] });
    automationsMock.mockResolvedValue({ automations: [] });
    integrationsMock.mockResolvedValue({ integrations: [] });

    renderPage();

    await userEvent.click(screen.getByRole("button", { name: "Session Automations" }));
    expect(await screen.findByText("Scout Inbox")).toBeTruthy();
    expect(screen.getByText("Session Automations")).toBeTruthy();

    await userEvent.type(screen.getByPlaceholderText("Name"), "Scout Planner");
    await userEvent.type(screen.getByPlaceholderText("Prompt"), "Inspect the planner backlog");
    await userEvent.clear(screen.getByPlaceholderText("interval:3600 or cron:0 9 * * 1-5"));
    await userEvent.type(
      screen.getByPlaceholderText("interval:3600 or cron:0 9 * * 1-5"),
      "interval:1200",
    );
    await userEvent.type(screen.getByPlaceholderText("Optional task title"), "Planner follow-up");
    await userEvent.type(screen.getByPlaceholderText("Optional workflow id"), "context_qa");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));

    expect(sessionAutomationCreateMock).toHaveBeenCalledWith({
      name: "Scout Planner",
      prompt: "Inspect the planner backlog",
      schedule: "interval:1200",
      status: "active",
      engine: "native",
      runner_kind: "chat",
      task_title: "Planner follow-up",
      task_priority: "medium",
      workflow_id: "context_qa",
      workflow_inputs: {},
    });

    await userEvent.click(screen.getByRole("button", { name: "Run due now" }));
    expect(sessionAutomationsRunDueMock).toHaveBeenCalledWith();
  });

  it("renders workflow automations and creates a new automation from the UI", async () => {
    backgroundSessionsMock.mockResolvedValue({ sessions: [] });
    sessionAutomationsMock.mockResolvedValue({ automations: [] });
    workflowAutomationsMock.mockResolvedValue({
      automations: [
        {
          automation_id: "wfa_1",
          name: "Morning Review",
          status: "active",
          schedule: "interval:3600",
        },
      ],
    });
    workflowAutomationMock.mockResolvedValue({
      automation_id: "wfa_1",
      name: "Morning Review",
      status: "active",
      schedule: "interval:3600",
      prompt: "Review open loops",
    });
    workflowAutomationCreateMock.mockResolvedValue({
      automation_id: "wfa_2",
      name: "Inbox Triage",
      status: "active",
      schedule: "interval:1800",
    });
    workflowAutomationsRunDueMock.mockResolvedValue({ count: 1, due_only: true, runs: [] });
    automationsMock.mockResolvedValue({ automations: [] });
    integrationsMock.mockResolvedValue({ integrations: [] });

    renderPage();

    await userEvent.click(screen.getByRole("button", { name: "Workflow Automations" }));
    expect(await screen.findByText("Morning Review")).toBeTruthy();
    expect(screen.getByText("Workflow Automations")).toBeTruthy();

    await userEvent.type(screen.getByPlaceholderText("Name"), "Inbox Triage");
    await userEvent.type(screen.getByPlaceholderText("Prompt"), "Summarize the inbox and create a task");
    await userEvent.clear(screen.getByPlaceholderText("interval:3600 or cron:0 9 * * 1-5"));
    await userEvent.type(
      screen.getByPlaceholderText("interval:3600 or cron:0 9 * * 1-5"),
      "interval:1800",
    );
    await userEvent.click(screen.getByRole("button", { name: "Create" }));

    expect(workflowAutomationCreateMock).toHaveBeenCalledWith({
      name: "Inbox Triage",
      prompt: "Summarize the inbox and create a task",
      schedule: "interval:1800",
      status: "active",
      task_priority: "medium",
    });

    await userEvent.click(screen.getByRole("button", { name: "Run due now" }));
    expect(workflowAutomationsRunDueMock).toHaveBeenCalledWith();
  });

  it("renders workforces, runs the selected workforce, deploys it, and promotes lessons", async () => {
    workforcesMock.mockResolvedValue({
      count: 1,
      errors: [],
      workforces: [
        {
          id: "portfolio_scouts",
          version: "1.0.0",
          title: "Portfolio Scouts",
          description: "Review active projects",
          tags: ["portfolio"],
          schedule: "cron:0 9 * * 1-5",
          roles: ["portfolio_director", "risk_reviewer"],
          source_path: "ops/workforces/portfolio_scouts.yaml",
        },
      ],
    });
    workforceMock.mockResolvedValue({
      workforce: {
        id: "portfolio_scouts",
        version: "1.0.0",
        title: "Portfolio Scouts",
        description: "Review active projects",
        tags: ["portfolio"],
        project_selector: { active: true, limit: 20 },
        roles: [
          {
            id: "portfolio_director",
            goal: "Summarize active projects and top next actions.",
            engine: "native",
            runner_kind: "chat",
            provider: "local",
            write_capable: false,
          },
          {
            id: "risk_reviewer",
            goal: "Flag stale commitments and approval waits.",
            engine: "native",
            runner_kind: "chat",
            provider: "local",
            write_capable: false,
          },
        ],
        schedule: "cron:0 9 * * 1-5",
        memory: { evergreen: true, task_registry: true, flow: true, lessons: true },
        provider_policy: { primary: "local", fallbacks: [] },
        source_path: "ops/workforces/portfolio_scouts.yaml",
      },
    });
    workforceDashboardMock.mockResolvedValue({
      generated_at: "2026-04-29T00:00:00Z",
      workforce_id: "portfolio_scouts",
      runs: [
        {
          run_id: "wfrc_1",
          workforce_id: "portfolio_scouts",
          workforce_version: "1.0.0",
          status: "running",
          title: "Portfolio Scouts",
          dashboard_uri: "/tmp/portfolio-dashboard.md",
          selected_project_ids: ["proj_1"],
          role_runs: [{ role_id: "portfolio_director", session_id: "bg_1", status: "completed" }],
          metadata: { pending_role_ids: ["risk_reviewer"], dependency_mode: "detached_wave_launched" },
          created_at: "2026-04-29T00:00:00Z",
          updated_at: "2026-04-29T00:01:00Z",
        },
      ],
      lessons: [
        {
          lesson_id: "wfl_1",
          workforce_id: "portfolio_scouts",
          run_id: "wfrc_1",
          project_id: null,
          title: "Keep review gates explicit",
          body: "External side effects should stay behind approvals.",
          status: "proposed",
          evidence_refs: ["/tmp/portfolio-dashboard.md"],
          metadata: {},
          created_at: "2026-04-29T00:00:00Z",
          updated_at: "2026-04-29T00:01:00Z",
        },
      ],
      proposals: [
        {
          proposal_id: "wfp_1",
          workforce_id: "portfolio_scouts",
          run_id: "wfrc_1",
          role_id: "portfolio_director",
          project_id: null,
          kind: "task",
          title: "Portfolio Scouts: review portfolio_director",
          body: "Review the role output.",
          status: "proposed",
          target_type: "background_session",
          target_ref: "bg_1",
          evidence_refs: ["/tmp/portfolio-dashboard.md", "bg_1"],
          metadata: {},
          created_at: "2026-04-29T00:00:00Z",
          updated_at: "2026-04-29T00:01:00Z",
        },
      ],
      artifacts: [],
      summary: { run_count: 1, lesson_count: 1, pending_lesson_count: 1, proposal_count: 1, pending_proposal_count: 1 },
    });
    workforceRunMock.mockResolvedValue({
      run: {
        run_id: "wfrc_2",
        workforce_id: "portfolio_scouts",
        workforce_version: "1.0.0",
        status: "dry_run",
        title: "Portfolio Scouts",
        dashboard_uri: "/tmp/portfolio-dashboard.md",
        selected_project_ids: ["proj_1", "proj_2"],
        role_runs: [],
        metadata: {},
        created_at: "2026-04-29T00:00:00Z",
        updated_at: "2026-04-29T00:01:00Z",
      },
    });
    workforceContinueMock.mockResolvedValue({
      run: {
        run_id: "wfrc_1",
        workforce_id: "portfolio_scouts",
        workforce_version: "1.0.0",
        status: "running",
        title: "Portfolio Scouts",
        dashboard_uri: "/tmp/portfolio-dashboard.md",
        selected_project_ids: [],
        role_runs: [],
        metadata: { pending_role_ids: ["risk_reviewer"] },
        created_at: "2026-04-29T00:00:00Z",
        updated_at: "2026-04-29T00:01:00Z",
      },
    });
    workforceDeployMock.mockResolvedValue({
      automation: { automation_id: "bga_workforce", metadata: { workforce_id: "portfolio_scouts" } },
      created: true,
      updated: false,
    });
    workforcePromoteLessonMock.mockResolvedValue({
      lesson: {
        lesson_id: "wfl_1",
        workforce_id: "portfolio_scouts",
        title: "Keep review gates explicit",
        body: "External side effects should stay behind approvals.",
        status: "promoted",
        evidence_refs: [],
        metadata: {},
        created_at: "2026-04-29T00:00:00Z",
        updated_at: "2026-04-29T00:01:00Z",
      },
    });
    workforceReviewProposalMock.mockResolvedValue({
      proposal: {
        proposal_id: "wfp_1",
        workforce_id: "portfolio_scouts",
        kind: "task",
        title: "Portfolio Scouts: review portfolio_director",
        body: "Review the role output.",
        status: "reviewed",
        target_type: "background_session",
        target_ref: "bg_1",
        evidence_refs: [],
        metadata: {},
        created_at: "2026-04-29T00:00:00Z",
        updated_at: "2026-04-29T00:01:00Z",
      },
    });
    workforceRejectProposalMock.mockResolvedValue({
      proposal: {
        proposal_id: "wfp_1",
        workforce_id: "portfolio_scouts",
        kind: "task",
        title: "Portfolio Scouts: review portfolio_director",
        body: "Review the role output.",
        status: "rejected",
        target_type: "background_session",
        target_ref: "bg_1",
        evidence_refs: [],
        metadata: {},
        created_at: "2026-04-29T00:00:00Z",
        updated_at: "2026-04-29T00:01:00Z",
      },
    });

    renderPage("/operations?mode=workforces&id=portfolio_scouts");

    expect((await screen.findAllByText("Portfolio Scouts")).length).toBeGreaterThan(0);
    expect(screen.getByText("Workforce control")).toBeTruthy();
    expect(screen.getByText("Keep review gates explicit")).toBeTruthy();
    expect(screen.getByText("Portfolio Scouts: review portfolio_director")).toBeTruthy();

    await userEvent.type(screen.getByPlaceholderText("Optional project id, or comma-separated ids"), "proj_1, proj_2");
    await userEvent.click(screen.getByRole("button", { name: "Run selected" }));
    expect(workforceRunMock).toHaveBeenCalledWith("portfolio_scouts", {
      project_ids: ["proj_1", "proj_2"],
      dry_run: true,
      detach: false,
    });

    await userEvent.click(screen.getByRole("button", { name: "Deploy schedule" }));
    expect(workforceDeployMock).toHaveBeenCalledWith("portfolio_scouts");

    await userEvent.click(screen.getByRole("button", { name: "Continue run" }));
    expect(workforceContinueMock).toHaveBeenCalledWith("wfrc_1", { detach: false });

    await userEvent.click(screen.getByRole("button", { name: "Promote" }));
    expect(workforcePromoteLessonMock).toHaveBeenCalledWith("wfl_1");

    await userEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(workforceReviewProposalMock).toHaveBeenCalledWith("wfp_1");

    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(workforceRejectProposalMock).toHaveBeenCalledWith("wfp_1");
  });

  it("hydrates workflow automation detail from route params", async () => {
    backgroundSessionsMock.mockResolvedValue({ sessions: [] });
    sessionAutomationsMock.mockResolvedValue({ automations: [] });
    workflowAutomationsMock.mockResolvedValue({
      automations: [
        {
          automation_id: "wfa_9",
          name: "Daily digest",
          status: "active",
          schedule: "interval:3600",
        },
      ],
    });
    workflowAutomationMock.mockResolvedValue({
      automation_id: "wfa_9",
      name: "Daily digest",
      status: "active",
      schedule: "interval:3600",
      prompt: "Summarize the latest activity",
    });
    automationsMock.mockResolvedValue({ automations: [] });
    integrationsMock.mockResolvedValue({ integrations: [] });

    renderPage("/operations?mode=workflowAutomations&id=wfa_9");

    expect(await screen.findByText("Daily digest")).toBeTruthy();
    expect(await screen.findByText(/"automation_id": "wfa_9"/)).toBeTruthy();
  });
});

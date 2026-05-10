import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import WorkforcesPage from "./WorkforcesPage";
import { ToastProvider } from "../components/Toast";
import { api } from "../lib/api";
import type {
  WorkforceCapabilities,
  WorkforceDashboard,
  WorkforceDetail,
  WorkforceTemplate,
} from "../types";

vi.mock("../lib/api", () => ({
  ApiError: class ApiError extends Error {
    status: number;
    body: string;

    constructor(message: string, status = 400, body = "") {
      super(message);
      this.status = status;
      this.body = body;
    }
  },
  api: {
    workforces: vi.fn(),
    workforce: vi.fn(),
    workforceCapabilities: vi.fn(),
    workforceTemplates: vi.fn(),
    workforceValidate: vi.fn(),
    workforceCreate: vi.fn(),
    workforceUpdate: vi.fn(),
    workforceEnable: vi.fn(),
    workforceDisable: vi.fn(),
    workforceRun: vi.fn(),
    workforceContinue: vi.fn(),
    workforceDeploy: vi.fn(),
    workforceDashboard: vi.fn(),
    workforceProposals: vi.fn(),
    workforcePromoteLesson: vi.fn(),
    workforceReviewProposal: vi.fn(),
    workforceRejectProposal: vi.fn(),
  },
}));

function renderPage(initialEntry = "/workforces?id=portfolio_scouts&tab=overview") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <MemoryRouter initialEntries={[initialEntry]}>
          <WorkforcesPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

async function goToBuilderReview(user: ReturnType<typeof userEvent.setup>) {
  for (let i = 0; i < 8; i += 1) {
    if (screen.queryByRole("button", { name: /Save workforce|Update workforce/ })) return;
    await user.click(screen.getByRole("button", { name: "Next" }));
  }
}

const workforceDetail: WorkforceDetail = {
  id: "portfolio_scouts",
  version: "1.0.0",
  title: "Portfolio Scouts",
  description: "Review active projects and risks.",
  tags: ["portfolio", "review"],
  project_selector: { active: true, limit: 20 },
  schedule: "cron:0 9 * * 1-5",
  source_path: "ops/workforces/portfolio_scouts.yaml",
  source_type: "built_in",
  enabled: true,
  memory: { evergreen: true, task_registry: true, flow: true, lessons: true },
  provider_policy: { primary: "local", fallbacks: [] },
  roles: [
    {
      id: "portfolio_director",
      goal: "Summarize active projects and top next actions.",
      skills: ["workflow/open-loops"],
      toolsets: ["projects", "workflow"],
      engine: "native",
      runner_kind: "chat",
      provider: "local",
      permission_mode: "ask",
      approval_mode: "ask",
      write_capable: false,
      runtime_budget_minutes: 20,
    },
    {
      id: "risk_reviewer",
      goal: "Flag stale commitments and approval waits.",
      skills: ["workflow/open-loops"],
      toolsets: ["projects"],
      engine: "native",
      runner_kind: "chat",
      provider: "local",
      permission_mode: "ask",
      approval_mode: "ask",
      write_capable: false,
      runtime_budget_minutes: 20,
    },
  ],
};

const localWorkforceDetail: WorkforceDetail = {
  ...workforceDetail,
  id: "my_customer_scouts",
  title: "My Customer Scouts",
  description: "Local customer review overlay.",
  tags: ["customers", "review", "local"],
  schedule: null,
  source_path: "/tmp/home/.secondbrain/workforces/my_customer_scouts.yaml",
  source_type: "local_overlay",
  roles: [
    {
      id: "account_director",
      goal: "Review customer-facing projects and propose safe follow-up.",
      skills: ["workflow/open-loops"],
      toolsets: ["projects", "workflow"],
      engine: "native",
      runner_kind: "chat",
      provider: "local",
      permission_mode: "ask",
      approval_mode: "ask",
      write_capable: false,
      runtime_budget_minutes: 20,
    },
  ],
};

const dashboard: WorkforceDashboard = {
  generated_at: "2026-04-29T00:00:00Z",
  workforce_id: "portfolio_scouts",
  runs: [
    {
      run_id: "wfr_1",
      workforce_id: "portfolio_scouts",
      workforce_version: "1.0.0",
      status: "completed",
      title: "Portfolio Scouts",
      dashboard_uri: "/tmp/portfolio-dashboard.md",
      selected_project_ids: ["proj_1"],
      role_runs: [{ role_id: "portfolio_director", session_id: "bg_1", status: "completed" }],
      metadata: {},
      created_at: "2026-04-29T00:00:00Z",
      updated_at: "2026-04-29T00:01:00Z",
    },
    {
      run_id: "wfr_2",
      workforce_id: "portfolio_scouts",
      workforce_version: "1.0.0",
      status: "running",
      title: "Portfolio Scouts",
      dashboard_uri: "/tmp/portfolio-dashboard.md",
      selected_project_ids: [],
      role_runs: [{ role_id: "portfolio_director", session_id: "bg_2", status: "completed" }],
      metadata: { pending_role_ids: ["risk_reviewer"], dependency_mode: "detached_wave_launched" },
      created_at: "2026-04-29T00:02:00Z",
      updated_at: "2026-04-29T00:03:00Z",
    },
  ],
  lessons: [
    {
      lesson_id: "wfl_1",
      workforce_id: "portfolio_scouts",
      run_id: "wfr_1",
      project_id: null,
      title: "Keep review gates explicit",
      body: "External side effects should stay behind review.",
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
      run_id: "wfr_1",
      role_id: "portfolio_director",
      project_id: null,
      kind: "task",
      title: "Review project priority",
      body: "Confirm the top project before changing task state.",
      status: "proposed",
      target_type: "background_session",
      target_ref: "bg_1",
      evidence_refs: ["/tmp/portfolio-dashboard.md"],
      metadata: {},
      created_at: "2026-04-29T00:00:00Z",
      updated_at: "2026-04-29T00:01:00Z",
    },
  ],
  artifacts: [{ uri: "/tmp/portfolio-dashboard.md", title: "Portfolio dashboard" }],
  summary: {
    run_count: 1,
    role_run_count: 1,
    artifact_count: 1,
    lesson_count: 1,
    pending_lesson_count: 1,
    proposal_count: 1,
    pending_proposal_count: 1,
  },
};

const capabilities: WorkforceCapabilities = {
  toolsets: ["projects", "workflow"],
  providers: ["local"],
  overlay_dir: "/tmp/home/.secondbrain/workforces",
  review_first_defaults: {
    provider: "local",
    permission_mode: "ask",
    approval_mode: "ask",
    write_capable: false,
  },
  workflow_skills: [
    {
      ref: "workflow/open-loops",
      name: "Open Loops",
      description: "Find pending work.",
      source_dir: "brain/workflows/skills/open-loops",
    },
  ],
};

const templates: WorkforceTemplate[] = [
  {
    template_id: "blank_review_team",
    title: "Blank review team",
    description: "Start with one safe reviewer role.",
    source_workforce_id: null,
    spec: {
      id: "my_review_workforce",
      version: "1.0.0",
      title: "My Review Workforce",
      tags: ["local", "review"],
      project_selector: { active: true, limit: 10 },
      schedule: null,
      memory: { evergreen: true, task_registry: true, flow: true, lessons: true },
      provider_policy: { primary: "local", fallbacks: [] },
      roles: [{
        id: "reviewer",
        goal: "Review selected projects and propose safe next actions.",
        skills: ["workflow/open-loops"],
        toolsets: ["projects", "workflow"],
      }],
    },
  },
  {
    template_id: "portfolio",
    title: "Portfolio template",
    description: "Adapt the built-in Portfolio Scouts pattern.",
    source_workforce_id: "portfolio_scouts",
    spec: {
      id: "my_portfolio_scouts",
      version: "1.0.0",
      title: "My Portfolio Scouts",
      tags: ["portfolio", "review"],
      project_selector: { active: true, limit: 20 },
      schedule: null,
      memory: { evergreen: true, task_registry: true, flow: true, lessons: true },
      provider_policy: { primary: "local", fallbacks: [] },
      roles: workforceDetail.roles,
    },
  },
];

describe("WorkforcesPage", () => {
  beforeEach(() => {
    vi.mocked(api.workforces).mockResolvedValue({
      count: 2,
      errors: [],
      workforces: [
        {
          id: "portfolio_scouts",
          version: "1.0.0",
          title: "Portfolio Scouts",
          description: "Review active projects and risks.",
          tags: ["portfolio", "review"],
          schedule: "cron:0 9 * * 1-5",
          roles: ["portfolio_director", "risk_reviewer"],
          role_count: 2,
          source_path: "ops/workforces/portfolio_scouts.yaml",
          source_type: "built_in",
          enabled: true,
          dashboard_summary: dashboard.summary,
        },
        {
          id: "my_customer_scouts",
          version: "1.0.0",
          title: "My Customer Scouts",
          description: "Local customer review overlay.",
          tags: ["customers", "review"],
          schedule: null,
          roles: ["account_director"],
          role_count: 1,
          source_path: "/tmp/home/.secondbrain/workforces/my_customer_scouts.yaml",
          source_type: "local_overlay",
          enabled: true,
        },
      ],
    });
    vi.mocked(api.workforce).mockImplementation((id: string) =>
      Promise.resolve({ workforce: id === "my_customer_scouts" ? localWorkforceDetail : workforceDetail }),
    );
    vi.mocked(api.workforceDashboard).mockResolvedValue(dashboard);
    vi.mocked(api.workforceProposals).mockResolvedValue({ count: dashboard.proposals.length, proposals: dashboard.proposals });
    vi.mocked(api.workforceCapabilities).mockResolvedValue(capabilities);
    vi.mocked(api.workforceTemplates).mockResolvedValue({ count: templates.length, templates });
    vi.mocked(api.workforceRun).mockResolvedValue({ run: dashboard.runs[0] });
    vi.mocked(api.workforceContinue).mockResolvedValue({ run: dashboard.runs[1] });
    vi.mocked(api.workforceDeploy).mockResolvedValue({ automation: { automation_id: "bga_1" } });
    vi.mocked(api.workforceReviewProposal).mockResolvedValue({
      proposal: { ...dashboard.proposals[0], status: "reviewed" },
    });
    vi.mocked(api.workforceRejectProposal).mockResolvedValue({
      proposal: { ...dashboard.proposals[0], status: "rejected" },
    });
    vi.mocked(api.workforcePromoteLesson).mockResolvedValue({
      lesson: { ...dashboard.lessons[0], status: "promoted" },
    });
    vi.mocked(api.workforceValidate).mockResolvedValue({
      valid: true,
      errors: [],
      yaml: "id: my_portfolio_scouts\n",
      spec: templates[1].spec,
    });
    vi.mocked(api.workforceCreate).mockResolvedValue({
      valid: true,
      errors: [],
      yaml: "id: my_portfolio_scouts\n",
      spec: templates[1].spec,
      created: true,
      path: "/tmp/home/.secondbrain/workforces/my_portfolio_scouts.yaml",
      workforce: { ...workforceDetail, id: "my_portfolio_scouts", title: "My Portfolio Scouts", source_type: "local_overlay" },
    });
    vi.mocked(api.workforceUpdate).mockResolvedValue({
      valid: true,
      errors: [],
      yaml: "id: my_customer_scouts\n",
      spec: {
        id: "my_customer_scouts",
        version: "1.0.0",
        title: "My Customer Scouts",
        tags: ["customers", "review", "local"],
        project_selector: { active: true, limit: 20 },
        schedule: null,
        memory: { evergreen: true, task_registry: true, flow: true, lessons: true },
        provider_policy: { primary: "local", fallbacks: [] },
        roles: localWorkforceDetail.roles,
      },
      updated: true,
      path: "/tmp/home/.secondbrain/workforces/my_customer_scouts.yaml",
      workforce: localWorkforceDetail,
    });
    vi.mocked(api.workforceEnable).mockResolvedValue({ workforce_id: "portfolio_scouts", enabled: true });
    vi.mocked(api.workforceDisable).mockResolvedValue({ workforce_id: "portfolio_scouts", enabled: false });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders catalog groups, detail, proposals, and run controls", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByRole("heading", { name: "Catalog" })).toBeTruthy();
    expect(await screen.findByText("Local overlays")).toBeTruthy();
    expect(screen.getAllByText("Portfolio Scouts").length).toBeGreaterThan(0);
    expect(screen.getByText("Role Flow")).toBeTruthy();
    expect(screen.getByText("Review project priority")).toBeTruthy();

    await user.type(screen.getByPlaceholderText("Project ids, comma-separated"), "proj_1, proj_2");
    expect((screen.getByRole("button", { name: "Run selected" }) as HTMLButtonElement).disabled).toBe(false);
    await user.click(screen.getByRole("button", { name: "Continue pending run" }));
    expect(vi.mocked(api.workforceContinue)).toHaveBeenCalledWith("wfr_2", { detach: false });
    expect((screen.getByRole("button", { name: "Deploy schedule" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("reviews and rejects workforce proposals", async () => {
    const user = userEvent.setup();
    renderPage("/workforces?id=portfolio_scouts&tab=proposals");

    expect((await screen.findAllByText("Review project priority")).length).toBeGreaterThan(0);
    expect(api.workforceProposals).toHaveBeenCalledWith({
      workforce_id: "portfolio_scouts",
      status: "proposed",
      kind: undefined,
      limit: 100,
    });
    await user.click(screen.getAllByRole("button", { name: "Review" })[0]);
    expect(api.workforceReviewProposal).toHaveBeenCalledWith("wfp_1");

    await user.click(screen.getAllByRole("button", { name: "Reject" })[0]);
    expect(api.workforceRejectProposal).toHaveBeenCalledWith("wfp_1");
  });

  it("creates a local overlay workforce from a template", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "New workforce" }));
    await user.click(await screen.findByRole("button", { name: /Portfolio template/ }));
    await goToBuilderReview(user);
    expect(await screen.findByText(/my_portfolio_scouts/)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Save workforce" }));

    await waitFor(() => expect(api.workforceCreate).toHaveBeenCalled());
    expect(vi.mocked(api.workforceCreate).mock.calls[0][0]).toMatchObject({
      id: "my_portfolio_scouts",
      provider_policy: { primary: "local", fallbacks: [] },
    });
  });

  it("clones the selected built-in workforce into a local overlay draft", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Clone selected" }));
    expect(await screen.findByDisplayValue("my_portfolio_scouts")).toBeTruthy();
    await goToBuilderReview(user);
    await user.click(screen.getByRole("button", { name: "Save workforce" }));

    await waitFor(() => expect(api.workforceCreate).toHaveBeenCalled());
    expect(vi.mocked(api.workforceCreate).mock.calls[0][0]).toMatchObject({
      id: "my_portfolio_scouts",
      schedule: null,
    });
  });

  it("updates an existing local overlay from the wizard", async () => {
    const user = userEvent.setup();
    renderPage("/workforces?id=my_customer_scouts&tab=overview");

    await user.click(await screen.findByRole("button", { name: "Edit overlay" }));
    expect(await screen.findByDisplayValue("my_customer_scouts")).toBeTruthy();
    await goToBuilderReview(user);
    await user.click(screen.getByRole("button", { name: "Update workforce" }));

    await waitFor(() => expect(api.workforceUpdate).toHaveBeenCalled());
    expect(vi.mocked(api.workforceUpdate).mock.calls[0]).toEqual([
      "my_customer_scouts",
      expect.objectContaining({ id: "my_customer_scouts", title: "My Customer Scouts" }),
    ]);
  });

  it("blocks save when validation returns actionable errors", async () => {
    const user = userEvent.setup();
    vi.mocked(api.workforceValidate).mockResolvedValueOnce({
      valid: false,
      errors: ["role reviewer references missing skill workflow/missing"],
      yaml: "id: my_review_workforce\n",
    });
    renderPage();

    await user.click(await screen.findByRole("button", { name: "New workforce" }));
    await goToBuilderReview(user);
    await user.click(screen.getByRole("button", { name: "Validate spec" }));

    expect(await screen.findByText("role reviewer references missing skill workflow/missing")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Save workforce" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("supports role duplication, memory toggles, and schedule presets", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "New workforce" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Next" }));

    await user.click(screen.getByRole("button", { name: "Duplicate role" }));
    expect(await screen.findByDisplayValue("reviewer_copy")).toBeTruthy();
    await user.click(screen.getAllByRole("button", { name: "Remove role" })[1]);
    expect(screen.queryByDisplayValue("reviewer_copy")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByLabelText("Flow docs"));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.selectOptions(screen.getByLabelText("Schedule preset"), "cron:30 8 * * 1-5");
    await goToBuilderReview(user);
    await user.click(screen.getByRole("button", { name: "Save workforce" }));

    await waitFor(() => expect(api.workforceCreate).toHaveBeenCalled());
    expect(vi.mocked(api.workforceCreate).mock.calls[0][0]).toMatchObject({
      memory: { flow: false },
      schedule: "cron:30 8 * * 1-5",
    });
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import App from "./App";
import type { UiBootstrap } from "./types";

const apiMock = vi.hoisted(() => ({
  bootstrap: vi.fn(),
  streamEvents: vi.fn(),
  cliSchema: vi.fn(),
  projects: vi.fn(),
  tasks: vi.fn(),
  decisions: vi.fn(),
  sessions: vi.fn(),
  contextPacks: vi.fn(),
  qualityRuns: vi.fn(),
  runs: vi.fn(),
}));
const apiHelpers = vi.hoisted(() => ({
  getStoredServeToken: vi.fn(() => ""),
  setStoredServeToken: vi.fn((token: string) => token.trim()),
  clearStoredServeToken: vi.fn(),
  isAuthError: vi.fn((error: unknown) => Boolean(error && (error as { status?: number }).status === 401)),
}));
const pageFlags = vi.hoisted(() => ({
  settingsThrows: false,
}));

vi.mock("./lib/api", () => ({
  api: apiMock,
  ...apiHelpers,
}));

vi.mock("./lib/ws-provider", () => ({
  WsProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
  useWsEvents: vi.fn(),
  useWsStatus: () => "open",
}));

vi.mock("./components/OperatorPulse", () => ({
  OperatorPulse: () => <div>operator pulse</div>,
}));

vi.mock("./components/NotificationsBell", () => ({
  NotificationsBell: () => <button>Notifications</button>,
}));

vi.mock("./components/NotificationsDrawer", () => ({
  NotificationsDrawer: () => null,
}));

vi.mock("./pages/HomePage", () => ({ default: () => <div>Home page</div> }));
vi.mock("./pages/AgentCockpitPage", () => ({ default: () => <div>Agent page</div> }));
vi.mock("./pages/ChatPage", () => ({ default: () => <div>Chat page</div> }));
vi.mock("./pages/AutopilotPage", () => ({ default: () => <div>Autopilot page</div> }));
vi.mock("./pages/WorkPage", () => ({ default: () => <div>Work page</div> }));
vi.mock("./pages/AgentsPage", () => ({ default: () => <div>Agents page</div> }));
vi.mock("./pages/SuperpowersPage", () => ({ default: () => <div>Superpowers page</div> }));
vi.mock("./pages/ApprovalsPage", () => ({ default: () => <div>Approvals page</div> }));
vi.mock("./pages/KnowledgePage", () => ({ default: () => <div>Knowledge page</div> }));
vi.mock("./pages/ContentPage", () => ({ default: () => <div>Content page</div> }));
vi.mock("./pages/WorkforcesPage", () => ({ default: () => <div>Workforces page</div> }));
vi.mock("./pages/CognitionPage", () => ({ default: () => <div>Cognition page</div> }));
vi.mock("./pages/MemoryPage", () => ({ default: () => <div>Memory page</div> }));
vi.mock("./pages/ContextPacksPage", () => ({ default: () => <div>Context packs page</div> }));
vi.mock("./pages/CommandRunnerPage", () => ({ default: () => <div>Runner page</div> }));
vi.mock("./pages/DiagnosticsPage", () => ({ default: () => <div>Diagnostics page</div> }));
vi.mock("./pages/SettingsPage", () => ({
  default: () => {
    if (pageFlags.settingsThrows) throw new Error("settings crash");
    return <div>Settings page</div>;
  },
}));
vi.mock("./pages/QualityPage", () => ({ default: () => <div>Quality page</div> }));

function bootstrap(): UiBootstrap {
  return {
    service: {
      name: "SecondBrain",
      schema_version: "0.1",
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
      providers: [],
      agent_profiles: [],
      permission_modes: [],
      approval_modes: [],
      web_modes: [],
      think_levels: [],
    },
    counts: { pending_approvals: 2, workflow_automations: 1 },
    feature_flags: {},
  };
}

function renderApp(initialEntry = "/today") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("App shell", () => {
  beforeEach(() => {
    vi.spyOn(console, "info").mockImplementation(() => undefined);
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    pageFlags.settingsThrows = false;
    apiMock.bootstrap.mockResolvedValue(bootstrap());
    apiMock.streamEvents.mockResolvedValue({ event_types: [] });
    apiMock.cliSchema.mockResolvedValue({
      schema_version: "v1",
      root_command: "sb",
      stats: { total: 1, groups: 1 },
      commands: [
        {
          path_str: "sb status",
          description: "Show daemon status",
          effect: "read",
          help: "",
          examples: [],
          arguments: [],
          flags: [],
        },
      ],
    });
    apiMock.projects.mockResolvedValue({
      projects: [
        {
          project_id: "proj_1",
          name: "Alpha Project",
          status: "active",
          priority: "high",
          created_at: "2026-04-22T00:00:00Z",
          task_count: 1,
          open_task_count: 1,
          commitment_count: 0,
          open_commitment_count: 0,
        },
      ],
    });
    apiMock.tasks.mockResolvedValue({
      tasks: [
        {
          task_ref: "scheduled:task_1",
          source: "scheduled",
          task_id: "task_1",
          title: "Prepare task",
          description: "Do the work",
          status: "pending",
          priority: "high",
          owner: "",
          labels: [],
          blockers: [],
          created_at: "2026-04-22T00:00:00Z",
          updated_at: "2026-04-22T00:00:00Z",
          metadata: {},
        },
      ],
    });
    apiMock.decisions.mockResolvedValue({
      decisions: [
        {
          decision_ref: "runtime:dec_1",
          source: "runtime",
          decision_id: "dec_1",
          title: "Scope decision",
          status: "decided",
          rationale: "Keep the pilot focused",
          evidence_refs: [],
          subject_ids: [],
          tags: [],
        },
      ],
    });
    apiMock.sessions.mockResolvedValue({
      sessions: [{ session_id: "sess_1", title: "Background run", provider: "openai" }],
    });
    apiMock.contextPacks.mockResolvedValue({
      packs: [{ pack_id: "pack_1", intent: "Launch pack", pack_strategy: "balanced" }],
    });
    apiMock.qualityRuns.mockResolvedValue({
      runs: [{ quality_run_id: "qr_1", title: "Quality run", status: "PASS" }],
    });
    apiMock.runs.mockResolvedValue({ runs: [] });
    apiHelpers.getStoredServeToken.mockReturnValue("");
    apiHelpers.setStoredServeToken.mockImplementation((token: string) => token.trim());
    apiHelpers.isAuthError.mockImplementation((error: unknown) => Boolean(error && (error as { status?: number }).status === 401));
  });

  afterEach(() => {
    vi.clearAllMocks();
    vi.restoreAllMocks();
  });

  it("redirects legacy operations and actions routes to the cockpit routes", async () => {
    const first = renderApp("/operations");
    expect(await screen.findByText("Autopilot page")).toBeTruthy();
    first.unmount();

    const second = renderApp("/actions");
    expect(await screen.findByText("Approvals page")).toBeTruthy();
    second.unmount();

    const third = renderApp("/operations?mode=workforces&id=portfolio_scouts&tab=proposals");
    expect(await screen.findByText("Workforces page")).toBeTruthy();
    third.unmount();

    renderApp("/automations?mode=workforces&id=portfolio_scouts");
    expect(await screen.findByText("Workforces page")).toBeTruthy();
  });

  it("uses root as the home page and redirects home aliases there", async () => {
    const root = renderApp("/");
    expect(await screen.findByText("Home page")).toBeTruthy();
    root.unmount();

    renderApp("/today");
    expect(await screen.findByText("Home page")).toBeTruthy();
    const navHrefs = screen.getAllByRole("link").map(link => link.getAttribute("href"));
    expect(navHrefs).toContain("/");
    expect(navHrefs).toContain("/agent");
    expect(navHrefs).toContain("/entities");
    expect(navHrefs).toContain("/approvals");
    expect(navHrefs).toContain("/content");
    expect(navHrefs).toContain("/workforces");
    expect(screen.getAllByRole("link", { name: /Cockpit/ }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: /Agent Runs/ }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: /Entities/ }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: /Content/ }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: /Workforces/ }).length).toBeGreaterThan(0);
  });

  it("opens home when the brand logo is clicked", async () => {
    const user = userEvent.setup();
    renderApp("/agent");
    expect(await screen.findByText("Agent page")).toBeTruthy();

    await user.click(screen.getByRole("link", { name: "Open SecondBrain home" }));

    expect(await screen.findByText("Home page")).toBeTruthy();
  });

  it("marks utility and mobile navigation links active", async () => {
    const diagnostics = renderApp("/diagnostics");
    expect(await screen.findByText("Diagnostics page")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Diagnostics/ }).classList.contains("active")).toBe(true);
    diagnostics.unmount();

    renderApp("/approvals");
    expect(await screen.findByText("Approvals page")).toBeTruthy();
    expect(
      screen
        .getAllByRole("link", { name: /Approvals/ })
        .some(link => link.classList.contains("mobile-nav-link") && link.classList.contains("active")),
    ).toBe(true);
  });

  it("indexes navigation targets, commands, and work entities in the command palette", async () => {
    const user = userEvent.setup();
    renderApp("/today");

    await user.click(await screen.findByRole("button", { name: "Open command palette" }));

    expect(await screen.findByText("Alpha Project")).toBeTruthy();
    expect(await screen.findByText("Prepare task")).toBeTruthy();
    expect(await screen.findByText("Scope decision")).toBeTruthy();
    expect(await screen.findByText("Background run")).toBeTruthy();
    expect(await screen.findByText("Launch pack")).toBeTruthy();
    expect(await screen.findByText("Quality run")).toBeTruthy();
    expect(await screen.findByText("sb status")).toBeTruthy();

    await user.click(screen.getByText("Alpha Project"));
    expect(await screen.findByText("Work page")).toBeTruthy();
  });

  it("opens the Docs utility from the command palette in a new tab", async () => {
    const user = userEvent.setup();
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    renderApp("/today");

    await user.click(await screen.findByRole("button", { name: "Open command palette" }));
    await user.click(await screen.findByRole("button", { name: /Docs/ }));

    expect(openSpy).toHaveBeenCalledWith(
      `${window.location.origin}/docs-site/`,
      "_blank",
      "noopener,noreferrer",
    );
  });

  it("blocks the shell behind an auth gate until the serve token is accepted", async () => {
    const user = userEvent.setup();
    const authError = Object.assign(new Error("Unauthorized."), { status: 401 });
    apiMock.bootstrap.mockRejectedValueOnce(authError).mockResolvedValueOnce(bootstrap());
    renderApp("/today");

    expect(await screen.findByRole("heading", { name: "Sign in to your SecondBrain" })).toBeTruthy();
    expect(screen.queryByText("Agent page")).toBeNull();

    fireEvent.change(screen.getByLabelText("Serve token"), {
      target: { value: '{"token": "test-token"}' },
    });
    await user.click(screen.getByRole("checkbox", { name: "Remember this browser" }));
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(apiHelpers.setStoredServeToken).toHaveBeenCalledWith('{"token": "test-token"}', { remember: true });
    await waitFor(() => expect(screen.getByText("Home page")).toBeTruthy());
  });

  it("logs out by clearing the serve token and returning to the auth gate", async () => {
    const user = userEvent.setup();
    renderApp("/today");
    expect(await screen.findByText("Home page")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Log out" }));

    expect(apiHelpers.clearStoredServeToken).toHaveBeenCalled();
    expect(await screen.findByRole("heading", { name: "Sign in to your SecondBrain" })).toBeTruthy();
    expect(screen.getByText("Signed out. Enter your token to continue.")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Serve token"), {
      target: { value: "new-token" },
    });
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(apiHelpers.setStoredServeToken).toHaveBeenCalledWith("new-token", { remember: false });
    await waitFor(() => expect(screen.getByText("Home page")).toBeTruthy());
  });

  it("keeps the shell usable when a cockpit route crashes", async () => {
    pageFlags.settingsThrows = true;
    renderApp("/settings");

    expect(await screen.findByText("This cockpit view could not render.")).toBeTruthy();
    expect(screen.getByText("settings crash")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Back to Home" }).getAttribute("href")).toBe("/");
  });
});

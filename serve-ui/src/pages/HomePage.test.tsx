import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import HomePage from "./HomePage";
import type { HomeSummary } from "../types";
import { api } from "../lib/api";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";

vi.mock("../lib/api", () => ({
  api: {
    homeSummary: vi.fn(),
    workSummary: vi.fn(),
    backgroundSessions: vi.fn(),
    qualityGate: vi.fn(),
  },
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
        <MemoryRouter>
          <HomePage />
        </MemoryRouter>
      </WsProvider>
    </QueryClientProvider>,
  );
}

const homeSummaryMock = vi.mocked(api.homeSummary);
const workSummaryMock = vi.mocked(api.workSummary);
const backgroundSessionsMock = vi.mocked(api.backgroundSessions);
const qualityGateMock = vi.mocked(api.qualityGate);

describe("HomePage", () => {
  beforeEach(() => {
    workSummaryMock.mockResolvedValue({
      operator_context: {},
      work_graph: { summary: {}, top_items: [] },
      recommended_actions: [],
      top_items: [],
      stale_commitments: [],
      dormant_projects: [],
      decision_watchlist: [],
      pending_governed_actions: [],
    });
    backgroundSessionsMock.mockResolvedValue({ sessions: [] });
    qualityGateMock.mockResolvedValue({
      gate_id: "gate",
      gate: "PASS",
      relevant_surface: "all",
      total_traces: 0,
      failure_rate: 0,
      blocked_rate: 0,
      recursive_budget_block_count: 0,
      recursive_budget_block_rate: 0,
      p95_latency_ms: 0,
      reasons: [],
      metrics: {},
      updated_at: "2026-04-22T00:00:00Z",
    });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders the redesigned dashboard with prioritized sections", async () => {
    const payload: HomeSummary = {
      counts: {
        sessions: 7,
        runs: 3,
        pending_approvals: 1,
        automations: 4,
        workflow_automations: 2,
        memory: { short_term: 2, long_term: 9 },
      },
      recent: {
        sessions: [],
        runs: [],
        events: [],
        approvals: [
          {
            request_id: "req_1",
            session_id: "sess_1",
            agent_id: "agent_1",
            tool_name: "write_file",
            payload: { display: "Update journal summary" },
            status: "pending",
            created_at: "2026-04-06T10:00:00Z",
          },
        ],
      },
      readiness: {
        config_present: true,
        vault_exists: true,
        vault_doc_count: 42,
        promoted_knowledge_ready: true,
        promoted_knowledge_count: 12,
        context_index_ready: true,
        context_item_count: 187,
        recent_session_count: 4,
        recent_session_ids: ["sess_1"],
        first_run: false,
      },
      today: {
        daily_brief: {
          headline: "Ship the most leverage-heavy work first.",
          summary: "Clear the review queue, unblock the migration, and tighten memory capture before starting new threads.",
        },
        recommended_actions: [
          "Approve the migration command",
          "Resolve the release checklist TODO",
        ],
        active_goals: [
          { id: "goal_1", title: "Ship migration", priority: "P1", progress: "70%", status: "active" },
        ],
        tensions: [
          { lesson: "Timeline pressure", description: "Migration deadline is crowding out cleanup work." },
        ],
        open_loops: [
          { text: "Close rollout checklist", path: "vault/tasks.md", line: 12, kind: "TODO" },
        ],
        fresh_captures: [
          { event_type: "meeting_note", summary: "Roadmap decisions need filing." },
        ],
        memory_updates: [
          { memory_id: "mem_1", title: "Migration plan", summary: "Updated with rollback criteria.", status: "active" },
        ],
        interventions: [
          { automation_id: "wfa_1", name: "Daily sync", summary: "Due now and ready to materialize into a task.", status: "attention" },
        ],
        cognition: {},
      },
    };

    homeSummaryMock.mockResolvedValue(payload);
    workSummaryMock.mockResolvedValue({
      operator_context: {},
      work_graph: { summary: { active_project_count: 1 }, top_items: [] },
      recommended_actions: [
        { why: "Brief the Alpha launch", command: "sb projects brief alpha" },
      ],
      top_items: [
        { entity_id: "proj_alpha", entity_type: "project", title: "Alpha launch", score: 91, why: "highest leverage" },
      ],
      stale_commitments: [],
      dormant_projects: [{ project_id: "proj_old", name: "Dormant beta", open_commitment_count: 2 }],
      decision_watchlist: [],
      pending_governed_actions: [],
    });
    backgroundSessionsMock.mockResolvedValue({
      sessions: [
        {
          session_id: "bg_1",
          title: "Scout launch",
          goal: "Inspect launch blockers",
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
          updated_at: "2026-04-22T00:00:00Z",
        },
      ],
    });
    qualityGateMock.mockResolvedValue({
      gate_id: "gate",
      gate: "HITL",
      relevant_surface: "all",
      total_traces: 4,
      failure_rate: 0,
      blocked_rate: 0.1,
      recursive_budget_block_count: 0,
      recursive_budget_block_rate: 0,
      p95_latency_ms: 1200,
      reasons: ["approval coverage"],
      metrics: {},
      updated_at: "2026-04-22T00:00:00Z",
    });
    renderPage();

    expect(await screen.findByText("Ship the most leverage-heavy work first.")).toBeTruthy();
    expect(screen.getByText("Daily cockpit")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Active Operator Board" })).toBeTruthy();
    expect(screen.getByText("Brief the Alpha launch")).toBeTruthy();
    expect(screen.getByText("Alpha launch")).toBeTruthy();
    expect(screen.getByText("HITL")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Priority Actions" })).toBeTruthy();
    expect(screen.getByText("Approve the migration command")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Goals and Tensions" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Review and Approvals" })).toBeTruthy();
    expect(screen.getByText("Workflow autos")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open focus chat" }).getAttribute("href")).toBe("/conversations");
    expect(screen.getByRole("link", { name: "Open autopilot" }).getAttribute("href")).toBe("/autopilot");
  });

  it("renders resilient empty states when the summary is sparse", async () => {
    const payload: HomeSummary = {
      counts: {
        sessions: 0,
        runs: 0,
        pending_approvals: 0,
        automations: 0,
        workflow_automations: 0,
        memory: {},
      },
      recent: {
        sessions: [],
        runs: [],
        events: [],
        approvals: [],
      },
      readiness: {
        config_present: false,
        vault_exists: false,
        vault_doc_count: 0,
        promoted_knowledge_ready: false,
        promoted_knowledge_count: 0,
        context_index_ready: false,
        context_item_count: 0,
        recent_session_count: 0,
        recent_session_ids: [],
        first_run: true,
      },
      today: {
        daily_brief: {
          headline: "",
          summary: "",
        },
        recommended_actions: [],
        active_goals: [],
        tensions: [],
        open_loops: [],
        fresh_captures: [],
        memory_updates: [],
        interventions: [],
        cognition: {},
      },
    };

    homeSummaryMock.mockResolvedValue(payload);
    renderPage();

    expect(await screen.findByText("Your cognitive operating system for today.")).toBeTruthy();
    expect(screen.getByText("No suggested actions yet.")).toBeTruthy();
    expect(screen.getByText("No open loops detected.")).toBeTruthy();
    expect(screen.getByText("Nothing waiting for review.")).toBeTruthy();
  });
});

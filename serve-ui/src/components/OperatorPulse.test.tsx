import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { OperatorPulse } from "./OperatorPulse";
import { api, apiFetch } from "../lib/api";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";

vi.mock("../lib/api", () => ({
  api: {
    bootstrap: vi.fn(),
    qualityGate: vi.fn(),
  },
  apiFetch: vi.fn(),
}));

function renderPulse() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <WsProvider client={noopWsClient()} invalidateAllOnResume={false}>
        <MemoryRouter>
          <OperatorPulse />
        </MemoryRouter>
      </WsProvider>
    </QueryClientProvider>,
  );
}

describe("OperatorPulse", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("summarizes approvals, notifications, agents, daemon state, and quality gate", async () => {
    vi.mocked(api.bootstrap).mockResolvedValue({
      service: {
        name: "SecondBrain",
        schema_version: "0.1",
        schema_hash: "hash",
        root_command: "sb",
        state_dir: "/tmp/state",
        auth_required: true,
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
        recent_session_ids: [],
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
      counts: { pending_approvals: 2, workflow_automations: 0 },
      feature_flags: {},
    });
    vi.mocked(api.qualityGate).mockResolvedValue({
      gate_id: "gate",
      gate: "DEGRADE",
      relevant_surface: "all",
      total_traces: 2,
      failure_rate: 0.1,
      blocked_rate: 0,
      recursive_budget_block_count: 0,
      recursive_budget_block_rate: 0,
      p95_latency_ms: 100,
      reasons: ["latency"],
      metrics: {},
      updated_at: "2026-04-22T00:00:00Z",
    });
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path.startsWith("/api/ops/snapshot")) {
        return {
          daemon: { runtime_status: "running" },
          background_sessions: { items: [{ status: "running" }, { status: "failed" }] },
        } as never;
      }
      if (path.startsWith("/api/notifications")) {
        return { counts: { unread: 3, action_required: 1 } } as never;
      }
      throw new Error(path);
    });

    renderPulse();

    expect(await screen.findByText("approvals 2")).toBeTruthy();
    expect(await screen.findByText("notices 3")).toBeTruthy();
    expect(await screen.findByText("agents 1")).toBeTruthy();
    expect(await screen.findByText("daemon running")).toBeTruthy();
    expect(await screen.findByText("gate DEGRADE")).toBeTruthy();
  });
});

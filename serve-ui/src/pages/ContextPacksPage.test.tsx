import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ContextPacksPage from "./ContextPacksPage";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    contextPacks: vi.fn(),
    contextPack: vi.fn(),
  },
}));

const contextPacksMock = vi.mocked(api.contextPacks);
const contextPackMock = vi.mocked(api.contextPack);

function renderPage(initialEntry = "/context-packs") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <ContextPacksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("ContextPacksPage", () => {
  afterEach(() => {
    contextPacksMock.mockReset();
    contextPackMock.mockReset();
  });

  it("hydrates the selected pack from route params", async () => {
    contextPacksMock.mockResolvedValue({
      packs: [
        {
          pack_id: "pack-1",
          created_at: "2026-04-22T10:00:00Z",
          intent: "Roadmap recap",
          pack_strategy: "memory_first",
          web_mode: "off",
          durable_fact_count: 1,
          relevant_fact_count: 2,
          decision_count: 1,
          open_loop_count: 1,
          evidence_count: 1,
          conflict_count: 0,
          suggested_step_count: 1,
        },
        {
          pack_id: "pack-2",
          created_at: "2026-04-22T11:00:00Z",
          intent: "Mac parity rollout",
          pack_strategy: "refined_context_compiler:ops",
          web_mode: "auto",
          durable_fact_count: 2,
          relevant_fact_count: 3,
          decision_count: 2,
          open_loop_count: 2,
          evidence_count: 2,
          conflict_count: 1,
          suggested_step_count: 2,
        },
      ],
    });
    contextPackMock.mockResolvedValue({
      pack: {
        schema_version: "context_pack.v2",
        pack_id: "pack-2",
        created_at: "2026-04-22T11:00:00Z",
        intent: "Mac parity rollout",
        constraints: ["memory_first_context_compilation"],
        preferences: ["prefer_recent_runs"],
        durable_facts: [
          { memory_id: "mem-1", category: "decision", text: "Settings already embedded.", score: 0.9, evidence_refs: [] },
        ],
        relevant_facts: [],
        prior_decisions: [
          { decision_id: "dec-1", title: "Use serve-ui as source of truth", rationale: "Reduces drift.", source_path: "docs/ui/00-SecondBrainMac-PRD.md" },
        ],
        open_loops: ["Add a shared context pack read surface."],
        episode_state: [],
        evidence: [
          { path: "docs/ui/10-Dev-Setup.md", anchor: "Build and Run", text: "LIVE mode embeds the shared workspace.", score: 0.8 },
        ],
        conflicts: [],
        pack_strategy: "refined_context_compiler:ops",
        suggested_plan: [
          { step_id: "step-1", title: "Expose context packs through daemon", dependencies: [], tool_requirements: ["serve"], risk_level: "low" },
        ],
        allowed_actions: ["read", "summarize"],
        success_criteria: ["grounded_in_compiled_memory"],
        policy_controls: { default_mode: "read_only" },
        routing_hints: {
          subsystems: ["serve-ui", "mac-shell"],
          suggested_agent: "ops",
          confidence: 0.7,
          reason: "Cross-surface parity work",
        },
        web_mode: "auto",
        functional_state: null,
      },
    });

    renderPage("/context-packs?pack=pack-2");

    await waitFor(() => expect(contextPacksMock).toHaveBeenCalled());
    await waitFor(() => expect(contextPackMock).toHaveBeenCalledWith("pack-2"));
    expect(await screen.findAllByText("Mac parity rollout")).toHaveLength(2);
    expect((await screen.findAllByText(/use serve-ui as source of truth/i)).length).toBeGreaterThan(0);
    expect((await screen.findAllByText(/add a shared context pack read surface/i)).length).toBeGreaterThan(0);
  });
});

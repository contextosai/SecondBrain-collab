import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import DiagnosticsPage from "./DiagnosticsPage";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    modelDeveloperDiagnostics: vi.fn(),
    replayEvidenceLinks: vi.fn(),
    policySimulate: vi.fn(),
    writeContextRankHints: vi.fn(),
    cleanupContextRankHints: vi.fn(),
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
      <DiagnosticsPage />
    </QueryClientProvider>,
  );
}

const diagnosticsMock = vi.mocked(api.modelDeveloperDiagnostics);
const replayEvidenceMock = vi.mocked(api.replayEvidenceLinks);
const policySimulateMock = vi.mocked(api.policySimulate);
const writeContextRankHintsMock = vi.mocked(api.writeContextRankHints);
const cleanupContextRankHintsMock = vi.mocked(api.cleanupContextRankHints);

describe("DiagnosticsPage", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders diagnostics contracts and runs policy simulation", async () => {
    const user = userEvent.setup();
    diagnosticsMock.mockResolvedValue({
      context_doctor: {
        status: "warning",
        warnings: ["stale_file_hashes"],
        file_hashes: { tracked: 2, stale: [{ path: "/tmp/a.md" }], missing: [] },
        vector_index: { count: 4, stale_paths: [], error: null },
        promoted_artifacts: { checked: 1, missing: [] },
        memory_index: { long_term_memories: 3 },
        context_budget: {
          max_tokens: 8192,
          used_tokens_estimate: 2048,
          reserved_for_reasoning_estimate: 1600,
          top_token_consuming_sources: [
            {
              id: "ctx_1",
              title: "High-token source",
              source: "/tmp/high.md",
              token_cost: 900,
              why_included: "promoted context item",
            },
          ],
          low_value_retrieved_chunks: [],
          duplicate_context: [],
          stale_memories: [],
          recommended_pruning: ["Lower retrieval rank for low_value_retrieved_chunks"],
        },
        rank_hints: { schema_version: "1.0", hint_count: 1, hints: [] },
        rank_hints_written: false,
      },
      providers: {
        matrix: [
          {
            provider: "openai",
            family: "openai",
            default_model: "gpt-5-mini",
            streaming: true,
            tool_calls: true,
            structured_output: true,
            model_discovery: true,
            embeddings: true,
            local_offline: false,
            api_key_required: true,
            setup_requirements: { ready: true },
          },
        ],
        routes: [
          {
            event_type: "turn.fallback",
            session_id: "sess_1",
            turn_id: "turn_1",
            trace_id: "trace_1",
            requested_provider: "openai",
            requested_model: "gpt-5-mini",
            actual_provider: "local",
            actual_model: "local-echo",
            fallback_count: 1,
            failures: [{ provider: "openai" }],
            cost_usd: 0,
            created_at: "2026-04-28T00:00:00Z",
          },
        ],
        since_hours: 24,
      },
      approvals_ledger: {
        count: 1,
        approvals: [
          {
            request_id: "apr_1",
            source_surface: "run_command",
            action_pattern: "cmdsha:test",
            action_class: "local_write",
            actor: "operator",
            decision: "pending",
            rationale: "write requires approval",
            session_id: "sess_1",
            run_id: null,
            trace_id: null,
            created_at: "2026-04-28T00:00:00Z",
            resolved_at: null,
            metadata: {},
          },
        ],
      },
      memory_review_summary: {
        count: 1,
        status: null,
        proposals: [
          {
            proposal_id: "mwr_1",
            task_id: "capture-preference",
            status: "pending_review",
            confidence: { avg: 0.86 },
          },
        ],
        promotion_evidence: { facts: 2, evidence_links: 3 },
        applied_memory_ids: ["mem_1"],
        pending_count: 1,
      },
    });
    replayEvidenceMock.mockResolvedValue({
      evidence_links: [
        {
          link_id: 1,
          replay_case_id: "replay_1",
          source_quality_run_id: "trace:trace_1",
          trace_id: "trace_1",
          session_id: "sess_1",
          failure_signatures: ["failed"],
          eval_run_id: null,
          promotion_state: "proposed",
          metadata: {},
          created_at: "2026-04-28T00:00:00Z",
        },
      ],
    });
    policySimulateMock.mockResolvedValue({
      policy_simulation: {
        simulation_id: "polsim_1",
        input_kind: "command",
        action_class: "destructive",
        approval_mode: "safe",
        decision: "denied",
        approval_required: false,
        reasons: ["matched destructive command"],
        matched_patterns: ["rm -rf"],
        input: { command: "rm -rf out" },
        created_at: "2026-04-28T00:00:00Z",
      },
    });
    writeContextRankHintsMock.mockResolvedValue({
      context_doctor: {
        status: "warning",
        warnings: ["stale_file_hashes"],
        file_hashes: { tracked: 2, stale: [{ path: "/tmp/a.md" }], missing: [] },
        vector_index: { count: 4, stale_paths: [], error: null },
        promoted_artifacts: { checked: 1, missing: [] },
        memory_index: { long_term_memories: 3 },
        context_budget: {
          max_tokens: 8192,
          used_tokens_estimate: 2048,
          reserved_for_reasoning_estimate: 1600,
          top_token_consuming_sources: [],
        },
        rank_hints: { schema_version: "1.0", hint_count: 1, hints: [] },
        rank_hints_written: true,
        rank_hints_path: "/tmp/state/context_budget/rank_hints.json",
      },
      rank_hints: { schema_version: "1.0", hint_count: 1, hints: [] },
      rank_hints_written: true,
      rank_hints_path: "/tmp/state/context_budget/rank_hints.json",
    });
    cleanupContextRankHintsMock.mockResolvedValue({
      context_doctor: {
        status: "warning",
        warnings: ["stale_file_hashes"],
        file_hashes: { tracked: 2, stale: [{ path: "/tmp/a.md" }], missing: [] },
        vector_index: { count: 4, stale_paths: [], error: null },
        promoted_artifacts: { checked: 1, missing: [] },
        memory_index: { long_term_memories: 3 },
        context_budget: {
          max_tokens: 8192,
          used_tokens_estimate: 2048,
          reserved_for_reasoning_estimate: 1600,
          top_token_consuming_sources: [],
        },
        rank_hints: { schema_version: "1.0", hint_count: 1, hints: [] },
        rank_hints_cleanup: {
          mode: "dry_run",
          resolved_count: 1,
          preserved_unmanaged_count: 0,
          resulting_count: 1,
          writes: [],
        },
      },
      rank_hints: { schema_version: "1.0", hint_count: 1, hints: [] },
      rank_hints_cleanup: {
        mode: "dry_run",
        resolved_count: 1,
        preserved_unmanaged_count: 0,
        resulting_count: 1,
        writes: [],
      },
    });

    renderPage();

    expect(await screen.findByRole("heading", { name: "Context Budget Manager" })).toBeTruthy();
    expect(await screen.findByText("High-token source")).toBeTruthy();
    expect(await screen.findByText("openai")).toBeTruthy();
    expect(await screen.findByText(/openai\/gpt-5-mini -> local\/local-echo/i)).toBeTruthy();
    expect(await screen.findByText("capture-preference")).toBeTruthy();
    expect(await screen.findByText("replay_1")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Simulate" }));

    await waitFor(() =>
      expect(policySimulateMock).toHaveBeenCalledWith({
        command: "rm -rf out",
        approval_mode: "safe",
        persist: true,
      }),
    );
    expect(await screen.findByText("destructive")).toBeTruthy();
    expect(await screen.findByText(/matched destructive command/i)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Write rank hints" }));
    await waitFor(() => expect(writeContextRankHintsMock).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/Rank hints path:/i)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Preview cleanup" }));
    await waitFor(() => expect(cleanupContextRankHintsMock).toHaveBeenCalledWith(false));
  });
});

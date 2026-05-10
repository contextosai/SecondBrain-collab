import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import QualityPage from "./QualityPage";
import type { QualityRunDetail, QualityRunSummary, QualitySuiteSummary, QualitySummaryResponse } from "../types";
import { api } from "../lib/api";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";

vi.mock("../lib/api", () => ({
  api: {
    qualitySummary: vi.fn(),
    qualityRuns: vi.fn(),
    qualityRun: vi.fn(),
    qualitySuites: vi.fn(),
  },
}));

function renderPage(initialEntry = "/quality") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <WsProvider client={noopWsClient()} invalidateAllOnResume={false}>
        <MemoryRouter initialEntries={[initialEntry]}>
          <QualityPage />
        </MemoryRouter>
      </WsProvider>
    </QueryClientProvider>,
  );
}

const qualitySummaryMock = vi.mocked(api.qualitySummary);
const qualityRunsMock = vi.mocked(api.qualityRuns);
const qualityRunMock = vi.mocked(api.qualityRun);
const qualitySuitesMock = vi.mocked(api.qualitySuites);

describe("QualityPage", () => {
  afterEach(() => {
    qualitySummaryMock.mockReset();
    qualityRunsMock.mockReset();
    qualityRunMock.mockReset();
    qualitySuitesMock.mockReset();
  });

  it("renders the control plane overview and run detail", async () => {
    const run: QualityRunSummary = {
      quality_run_id: "trace:run_1",
      ref: {
        quality_run_id: "trace:run_1",
        trace_id: "run_1",
        session_id: "sess_1",
        run_id: "run_1",
        route: "repl_prompt",
        lane: "repl_prompt",
        source_kind: "trace",
      },
      status: "completed",
      gate: "ALLOW",
      overall_score: 0.91,
      dimensions: {
        faithfulness: 0.92,
        retrieval_quality: 0.81,
        latency_p95_ms: 118,
      },
      source_kinds: ["trace", "judge", "improvement"],
      regression_flags: [],
      signal_count: 3,
      event_count: 4,
      tool_call_count: 2,
      approvals_count: 0,
      latest_update: "2026-04-09T00:00:00Z",
      title: "Answer with grounded evidence",
      subtitle: "Responded with evidence",
      metadata: {},
    };
    const suite: QualitySuiteSummary = {
      suite_id: "eval:goldens",
      family: "deterministic",
      suite_name: "goldens",
      status: "passed",
      total: 7,
      passed: 7,
      failed: 0,
      avg_score: 1,
      coverage_targets: ["data"],
      updated_at: "2026-04-09T00:00:00Z",
      metadata: {},
    };
    const summary: QualitySummaryResponse = {
      counts: { runs: 1, suites: 1, regressions: 1, coverage_gaps: 0 },
      cards: {
        overall_score: 0.91,
        gate: "ALLOW",
        failure_rate: 0,
        blocked_rate: 0,
        p95_latency_ms: 118,
      },
      latest_gate: {
        gate_id: "gate:all:latest",
        gate: "ALLOW",
        relevant_surface: "all",
        total_traces: 1,
        failure_rate: 0,
        blocked_rate: 0,
        recursive_budget_block_count: 0,
        recursive_budget_block_rate: 0,
        p95_latency_ms: 118,
        reasons: ["All thresholds satisfied"],
        metrics: {},
        updated_at: "2026-04-09T00:00:00Z",
      },
      recent_runs: [run],
      top_regressions: [{ id: "suite:1", title: "goldens drift", kind: "suite", status: "failed" }],
      suite_health: [suite],
      coverage: [
        {
          surface: "chat",
          route_or_lane: "repl_prompt",
          source_of_truth: "runtime decision traces + prompt judge events + improvement runs",
          deterministic_checks: ["improvement synthetic guards"],
          judge_checks: ["response_faithfulness"],
          scenario_checks: ["conversation session improvement replay"],
          release_gate_inputs: ["trace health"],
          coverage_gap: false,
        },
      ],
    };
    const detail: QualityRunDetail = {
      summary: run,
      trace: null,
      events: [],
      tool_calls: [],
      eval_outcomes: [{ signal_id: "s1", name: "response_faithfulness", status: "completed", score: 0.92, metadata: { label: "faithful" } }],
      approvals: [],
      improvement: { session_summary: { thresholds_met: true } },
      autotune: null,
      suite: null,
    };

    qualitySummaryMock.mockResolvedValue(summary);
    qualityRunsMock.mockResolvedValue({ runs: [run] });
    qualityRunMock.mockResolvedValue(detail);
    qualitySuitesMock.mockResolvedValue({ suites: [suite] });

    renderPage();

    expect(await screen.findByText("Eval Cockpit")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Gate Reasons/i })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Top Regressions/i })).toBeTruthy();
    expect(await screen.findByText("Answer with grounded evidence")).toBeTruthy();
    expect(await screen.findByText("Source kinds")).toBeTruthy();
    expect(await screen.findByText("goldens")).toBeTruthy();
  });

  it("hydrates the selected run from route params", async () => {
    const runA: QualityRunSummary = {
      quality_run_id: "trace:run_A",
      ref: {
        quality_run_id: "trace:run_A",
        trace_id: "run_A",
        session_id: "sess_A",
        run_id: "run_A",
        route: "lane_a",
        lane: "lane_a",
        source_kind: "trace",
      },
      status: "completed",
      gate: "ALLOW",
      overall_score: 0.7,
      dimensions: { faithfulness: 0.7, retrieval_quality: 0.7, latency_p95_ms: 50 },
      source_kinds: ["trace"],
      regression_flags: [],
      signal_count: 1,
      event_count: 1,
      tool_call_count: 0,
      approvals_count: 0,
      latest_update: "2026-04-09T00:00:00Z",
      title: "First run",
      subtitle: "A",
      metadata: {},
    };
    const runB: QualityRunSummary = {
      ...runA,
      quality_run_id: "trace:run_B",
      ref: { ...runA.ref, quality_run_id: "trace:run_B", trace_id: "run_B", run_id: "run_B", session_id: "sess_B", route: "lane_b", lane: "lane_b" },
      title: "Selected run",
      subtitle: "B",
    };
    const detail: QualityRunDetail = {
      summary: runB,
      trace: null,
      events: [],
      tool_calls: [],
      eval_outcomes: [],
      approvals: [],
      improvement: null,
      autotune: null,
      suite: null,
    };

    qualitySummaryMock.mockResolvedValue({
      counts: { runs: 2, suites: 0, regressions: 0, coverage_gaps: 0 },
      cards: { overall_score: 0.8, gate: "ALLOW", failure_rate: 0, blocked_rate: 0, p95_latency_ms: 50 },
      latest_gate: {
        gate_id: "gate:all:latest",
        gate: "ALLOW",
        relevant_surface: "all",
        total_traces: 2,
        failure_rate: 0,
        blocked_rate: 0,
        recursive_budget_block_count: 0,
        recursive_budget_block_rate: 0,
        p95_latency_ms: 50,
        reasons: [],
        metrics: {},
        updated_at: "2026-04-09T00:00:00Z",
      },
      recent_runs: [runA, runB],
      top_regressions: [],
      suite_health: [],
      coverage: [],
    });
    qualityRunsMock.mockResolvedValue({ runs: [runA, runB] });
    qualityRunMock.mockResolvedValue(detail);
    qualitySuitesMock.mockResolvedValue({ suites: [] });

    renderPage("/quality?run=trace%3Arun_B");

    await waitFor(() => expect(qualityRunMock).toHaveBeenCalledWith("trace:run_B"));
    expect(await screen.findByText("Source kinds")).toBeTruthy();
  });
});

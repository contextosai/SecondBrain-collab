import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import CognitionPage from "./CognitionPage";
import { api } from "../lib/api";
import type { CognitionSummary } from "../types";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";

vi.mock("../lib/api", () => ({
  api: {
    cognitionSummary: vi.fn(),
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
          <CognitionPage />
        </MemoryRouter>
      </WsProvider>
    </QueryClientProvider>,
  );
}

const cognitionSummaryMock = vi.mocked(api.cognitionSummary);

describe("CognitionPage", () => {
  afterEach(() => {
    cognitionSummaryMock.mockReset();
  });

  it("renders blog-aligned runtime responsibility labels", async () => {
    const payload: CognitionSummary = {
      enabled: true,
      registered_layers: ["dhyana", "atman", "bhava_monitor"],
      current: {
        cognition_summary: {
          headline: "Antahkarana runtime responsibility map.",
        },
        focus_state: {
          attention_state: "open",
          focus_content: "refund policy exception",
        },
        guardrail_status: {
          state: "clear",
          reason: "",
        },
        uncertainty: 0.2,
      },
      identity: {
        name: "support operator",
        roles: ["assistant"],
        themes: ["policy"],
      },
      active_goals: [],
      pending_actions: [],
      regrets: [],
      focus_mode: {},
      reflection: {
        quality: 0.82,
        coherence: 0.91,
        uncertainty: 0.2,
      },
      layers: [
        {
          id: "dhyana",
          display_name: "Dharana/Dhyana",
          label: "Focus + interrupt buffering",
          source_status: "focus_discipline",
          runtime_responsibility: "Control focus, buffer interrupts, and maintain attention lock.",
          health: {},
          recent_events: [],
        },
        {
          id: "atman",
          display_name: "Witness/Sakshi",
          label: "Witness/Sakshi audit",
          source_status: "witness_style_audit_surface",
          runtime_responsibility:
            "Emit witness-style audit reflection, uncertainty, coherence, and quality reports.",
          health: {},
          recent_events: [],
        },
        {
          id: "bhava_monitor",
          display_name: "Bhava Monitor",
          label: "Pressure + recovery signals",
          source_status: "operational_sidecar",
          runtime_responsibility: "Detect pressure, degraded reasoning conditions, and recovery needs.",
          health: {},
          recent_events: [],
        },
      ],
      trace: [],
    };
    cognitionSummaryMock.mockResolvedValue(payload);

    renderPage();

    expect((await screen.findAllByText("Dharana/Dhyana")).length).toBeGreaterThan(0);
    expect(screen.getByText("Antahkarana runtime responsibility map.")).toBeTruthy();
    expect(screen.getByText("Runtime Responsibilities")).toBeTruthy();
    expect(screen.getByText("Witness/Sakshi")).toBeTruthy();
    expect(screen.getByText("Bhava Monitor")).toBeTruthy();
    expect(screen.getByText("Focus / Dharana-Dhyana")).toBeTruthy();
    expect(screen.getByText("Witness/Sakshi Audit")).toBeTruthy();
    expect(screen.getByText(/witness style audit surface/)).toBeTruthy();
  });
});

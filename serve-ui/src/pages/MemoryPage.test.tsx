import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import MemoryPage from "./MemoryPage";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    memory: vi.fn(),
    memoryReview: vi.fn(),
    approveMemoryReview: vi.fn(),
    rejectMemoryReview: vi.fn(),
    applyMemoryReview: vi.fn(),
    redactMemory: vi.fn(),
    updateMemory: vi.fn(),
  },
}));

vi.mock("../components/Toast", () => ({
  useToast: () => ({ addToast: vi.fn() }),
}));

const memoryMock = vi.mocked(api.memory);
const approveMemoryReviewMock = vi.mocked(api.approveMemoryReview);

function renderPage(initialEntry = "/memory") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <MemoryPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("MemoryPage", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("hydrates the selected memory card from route params", async () => {
    memoryMock.mockResolvedValue({
      long_term: [
        {
          memory_id: "mem-1",
          title: "Durable fact",
          content: "Long-term memory detail",
          summary: "Durable summary",
          status: "active",
          memory_kind: "fact",
          confidence: 0.9,
        },
      ],
      working_memory: [
        {
          key: "session-note",
          title: "Working note",
          content: "Working memory detail",
          summary: "Working summary",
          status: "active",
          memory_kind: "working",
          confidence: 0.8,
        },
      ],
      episodes: [],
      episodic_events: [],
      review_queue: [],
      stats: {},
    });

    renderPage("/memory?item=session-note");

    await waitFor(() => expect(memoryMock).toHaveBeenCalled());
    await waitFor(() => expect(screen.getAllByText("Working note")).toHaveLength(2));
    expect(await screen.findByText(/confidence 0.8/i)).toBeTruthy();
  });

  it("shows pending memory reviews as a decision workflow", async () => {
    const user = userEvent.setup();
    memoryMock.mockResolvedValue({
      long_term: [],
      working_memory: [],
      episodes: [],
      episodic_events: [],
      review_queue: [
        {
          proposal_id: "mwr_1",
          task_id: "capture-preference",
          status: "pending_review",
          surface: "chat",
          decision_right: "operator",
          items: [
            {
              statement: "User prefers review-backed memory writes.",
              memory_type: "preference",
              confidence: 0.86,
              provenance: ["trace_1"],
              requires_user_approval: true,
            },
          ],
          metadata: {},
        },
      ],
      stats: {},
    });
    approveMemoryReviewMock.mockResolvedValue({ ok: true });

    renderPage("/memory?review=mwr_1");

    expect(await screen.findByText("User prefers review-backed memory writes.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Approve and apply" }));

    await waitFor(() => expect(approveMemoryReviewMock).toHaveBeenCalledWith("mwr_1", {
      reviewer: "operator",
      rationale: null,
      apply: true,
    }));
  });
});

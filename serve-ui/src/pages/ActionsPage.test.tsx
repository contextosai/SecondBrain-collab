import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import ActionsPage from "./ActionsPage";
import { api } from "../lib/api";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";

vi.mock("../lib/api", () => ({
  api: {
    approvals: vi.fn(),
    approval: vi.fn(),
    runs: vi.fn(),
    workflowAutomations: vi.fn(),
    automations: vi.fn(),
    integrations: vi.fn(),
    runDetail: vi.fn(),
    workflowAutomation: vi.fn(),
    automation: vi.fn(),
    integration: vi.fn(),
    approve: vi.fn(),
    deny: vi.fn(),
    workflowAutomationRun: vi.fn(),
    automationRun: vi.fn(),
    integrationSync: vi.fn(),
  },
}));

vi.mock("../components/Toast", () => ({
  useToast: () => ({ addToast: vi.fn() }),
}));

const approvalsMock = vi.mocked(api.approvals);
const approvalMock = vi.mocked(api.approval);
const runsMock = vi.mocked(api.runs);
const workflowAutomationsMock = vi.mocked(api.workflowAutomations);
const automationsMock = vi.mocked(api.automations);
const integrationsMock = vi.mocked(api.integrations);
const runDetailMock = vi.mocked(api.runDetail);

function renderPage(initialEntry = "/actions") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <WsProvider client={noopWsClient()} invalidateAllOnResume={false}>
        <MemoryRouter initialEntries={[initialEntry]}>
          <ActionsPage />
        </MemoryRouter>
      </WsProvider>
    </QueryClientProvider>,
  );
}

describe("ActionsPage", () => {
  afterEach(() => {
    approvalsMock.mockReset();
    approvalMock.mockReset();
    runsMock.mockReset();
    workflowAutomationsMock.mockReset();
    automationsMock.mockReset();
    integrationsMock.mockReset();
    runDetailMock.mockReset();
  });

  it("uses trace ids for run detail lookups", async () => {
    approvalsMock.mockResolvedValue({ approvals: [] });
    runsMock.mockResolvedValue({
      runs: [
        {
          trace_id: "trace_123",
          run_id: "run_legacy",
          goal: "Inspect institutional surfaces",
          status: "completed",
        },
      ],
    });
    workflowAutomationsMock.mockResolvedValue({ automations: [] });
    automationsMock.mockResolvedValue({ automations: [] });
    integrationsMock.mockResolvedValue({ integrations: [] });
    runDetailMock.mockResolvedValue({
      trace_id: "trace_123",
      status: "completed",
      goal: "Inspect institutional surfaces",
    });

    renderPage();
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "runs" }));
    await user.click(await screen.findByRole("button", { name: /Inspect institutional surfaces/i }));

    await waitFor(() => expect(runDetailMock).toHaveBeenCalledWith("trace_123"));
    expect(await screen.findByText(/"trace_id": "trace_123"/)).toBeTruthy();
  });

  it("hydrates approval selection from route params", async () => {
    approvalsMock.mockResolvedValue({
      approvals: [
        {
          request_id: "apr_9",
          tool_name: "write_file",
          status: "pending",
          reason: "Update journal summary",
          payload: { reason: "Update journal summary" },
        },
      ],
    });
    approvalMock.mockResolvedValue({
      approval: {
        request_id: "apr_9",
        session_id: "sess_1",
        agent_id: "agent_1",
        tool_name: "write_file",
        status: "pending",
        created_at: "2026-04-22T00:00:00Z",
        payload: { reason: "Update journal summary" },
      },
    });
    runsMock.mockResolvedValue({ runs: [] });
    workflowAutomationsMock.mockResolvedValue({ automations: [] });
    automationsMock.mockResolvedValue({ automations: [] });
    integrationsMock.mockResolvedValue({ integrations: [] });

    renderPage("/actions?tab=approvals&id=apr_9");

    await waitFor(() => expect(approvalMock).toHaveBeenCalledWith("apr_9"));
    expect(await screen.findByText("Why it is needed")).toBeTruthy();
    expect(await screen.findByRole("button", { name: /Approve once/i })).toBeTruthy();
  });
});

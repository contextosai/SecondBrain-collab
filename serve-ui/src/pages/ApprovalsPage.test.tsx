import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import ApprovalsPage from "./ApprovalsPage";
import { api } from "../lib/api";
import { ToastProvider } from "../components/Toast";
import { WsProvider } from "../lib/ws-provider";
import { noopWsClient } from "../test-utils/noop-ws-client";
import type { ApprovalRequest } from "../types";

vi.mock("../lib/api", () => ({
  api: {
    approvals: vi.fn(),
    approval: vi.fn(),
    approve: vi.fn(),
    deny: vi.fn(),
  },
}));

const approval: ApprovalRequest = {
  request_id: "apr_1",
  session_id: "sess_1",
  background_session_id: "bg_1",
  agent_id: "agent_1",
  tool_name: "write_file",
  payload: { path: "/tmp/file.md", content: "updated" },
  status: "pending",
  reason: "The agent requested a write-capable tool.",
  subject: "write file",
  display: "Update file",
  command_display: "sb code write /tmp/file.md",
  cwd: "/opt/project",
  preview_kind: "diff",
  preview_title: "File update",
  preview_text: "Modify /tmp/file.md with the proposed content.",
  persist_rule_supported: true,
  created_at: "2026-04-22T00:00:00Z",
  default_rule_scope: "person",
};

function renderPage(initialEntry = "/approvals?id=apr_1") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <WsProvider client={noopWsClient()} invalidateAllOnResume={false}>
          <MemoryRouter initialEntries={[initialEntry]}>
            <ApprovalsPage />
          </MemoryRouter>
        </WsProvider>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const approvalsMock = vi.mocked(api.approvals);
const approvalMock = vi.mocked(api.approval);
const approveMock = vi.mocked(api.approve);
const denyMock = vi.mocked(api.deny);

describe("ApprovalsPage", () => {
  beforeEach(() => {
    approvalsMock.mockResolvedValue({ approvals: [approval] });
    approvalMock.mockResolvedValue({ approval });
    approveMock.mockResolvedValue({ ok: true });
    denyMock.mockResolvedValue({ ok: true });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders approval impact, preview, command context, and related surfaces", async () => {
    renderPage();

    expect((await screen.findAllByText("Update file")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("The agent requested a write-capable tool.").length).toBeGreaterThan(0);
    expect(screen.getByText("Modify /tmp/file.md with the proposed content.")).toBeTruthy();
    expect(screen.getByText("sb code write /tmp/file.md")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open chat" }).getAttribute("href")).toBe("/conversations/sess_1");
    expect(screen.getByRole("link", { name: "Open agent" }).getAttribute("href")).toBe("/agents?session=bg_1");
  });

  it("approves once without persisting a rule", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Approve once" }));

    await waitFor(() => expect(approveMock).toHaveBeenCalledWith("apr_1", {
      persistRule: false,
      scope: "person",
    }));
  });

  it("always allows with the selected policy scope", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByText("Global"));
    await user.click(screen.getByRole("button", { name: "Always allow" }));

    await waitFor(() => expect(approveMock).toHaveBeenCalledWith("apr_1", {
      persistRule: true,
      scope: "global",
    }));
  });

  it("denies with the selected policy scope", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Deny" }));

    await waitFor(() => expect(denyMock).toHaveBeenCalledWith("apr_1", "person"));
  });
});

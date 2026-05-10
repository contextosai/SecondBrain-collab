import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SettingsPage from "./SettingsPage";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    bootstrap: vi.fn(),
    pluginsStatus: vi.fn(),
    providerModels: vi.fn(),
  },
}));

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <SettingsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const bootstrapMock = vi.mocked(api.bootstrap);
const pluginsStatusMock = vi.mocked(api.pluginsStatus);

describe("SettingsPage", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders plugin status and Teams connector health", async () => {
    bootstrapMock.mockResolvedValue({
      service: {},
      runtime: { providers: [] },
      readiness: {},
      feature_flags: {},
    } as never);
    pluginsStatusMock.mockResolvedValue({
      count: 1,
      plugins: [
        {
          plugin_id: "teams",
          name: "Microsoft Teams",
          provider: "microsoft",
          categories: ["connector", "chat"],
          enabled: true,
          capability_count: 24,
          external_write_count: 7,
          setup_hint: "Run sb teams login.",
          capabilities: [
            {
              capability_id: "teams.profile.read",
              name: "Read profile",
              kind: "kernel_tool",
              safety_class: "network",
              side_effect: "network_read",
              tool_id: "teams.profile.get",
              approval_required: false,
            },
          ],
        },
      ],
      connectors: {
        teams: { ok: true, token_source: "device_code", auth_provider: "auto" },
      },
    });

    renderPage();

    expect(await screen.findByRole("heading", { name: "Plugins" })).toBeTruthy();
    expect(await screen.findByText("Microsoft Teams")).toBeTruthy();
    expect(await screen.findByText("7 external writes")).toBeTruthy();
    expect(await screen.findByRole("heading", { name: "Teams Graph" })).toBeTruthy();
    expect(await screen.findByText(/device_code/)).toBeTruthy();
  });
});

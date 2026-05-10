import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import KnowledgePage from "./KnowledgePage";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    wikiStats: vi.fn(),
    wikiPages: vi.fn(),
    search: vi.fn(),
    item: vi.fn(),
    wikiPage: vi.fn(),
    wikiIngest: vi.fn(),
    knowledgeConvert: vi.fn(),
  },
}));

vi.mock("../components/Toast", () => ({
  useToast: () => ({ addToast: vi.fn() }),
}));

const wikiStatsMock = vi.mocked(api.wikiStats);
const wikiPagesMock = vi.mocked(api.wikiPages);
const searchMock = vi.mocked(api.search);
const itemMock = vi.mocked(api.item);
const wikiPageMock = vi.mocked(api.wikiPage);

function renderPage(initialEntry = "/knowledge") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <KnowledgePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("KnowledgePage", () => {
  afterEach(() => {
    wikiStatsMock.mockReset();
    wikiPagesMock.mockReset();
    searchMock.mockReset();
    itemMock.mockReset();
    wikiPageMock.mockReset();
  });

  it("hydrates query and selected item from route params", async () => {
    wikiStatsMock.mockResolvedValue({ total: 1, by_type: { source: 1, decision: 0 } });
    wikiPagesMock.mockResolvedValue({ pages: [], total: 0 });
    searchMock.mockResolvedValue({
      results: [
        {
          item_id: "item-1",
          source_type: "docs",
          title: "Roadmap note",
          snippet: "Leverage-heavy migration plan",
          score: 0.9,
          metadata: {},
        },
      ],
    });
    itemMock.mockResolvedValue({
      item_id: "item-1",
      source_type: "docs",
      title: "Roadmap note",
      payload: {
        content: "Leverage-heavy migration plan",
        source_path: "docs/roadmap.md",
      },
    });
    wikiPageMock.mockResolvedValue({
      slug: "roadmap-note",
      title: "Roadmap note",
      type: "note",
      tags: [],
      sources: [],
      body: "Roadmap page body",
      created_at: "2026-04-22T00:00:00Z",
      updated_at: "2026-04-22T00:00:00Z",
    });

    renderPage("/knowledge?q=roadmap&item=item-1");

    await waitFor(() => expect(searchMock).toHaveBeenCalledWith("roadmap", ["docs", "chats", "decisions", "events"]));
    expect(await screen.findByDisplayValue("roadmap")).toBeTruthy();
    expect(await screen.findByText("Leverage-heavy migration plan")).toBeTruthy();
  });
});

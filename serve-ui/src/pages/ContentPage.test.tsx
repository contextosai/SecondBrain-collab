import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { ToastProvider } from "../components/Toast";
import ContentPage from "./ContentPage";
import type { ContentArtifactDetail, ContentArtifactSummary, ContentValidationResult } from "../types";

const apiMock = vi.hoisted(() => ({
  contentArtifacts: vi.fn(),
  contentArtifact: vi.fn(),
  contentValidate: vi.fn(),
  contentSave: vi.fn(),
  contentDiff: vi.fn(),
  contentHistory: vi.fn(),
  contentVersion: vi.fn(),
}));
const apiTest = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    body: string;

    constructor(message: string, status: number, body: string) {
      super(message);
      this.status = status;
      this.body = body;
    }
  }

  return { ApiError };
});

vi.mock("../lib/api", () => ({
  api: apiMock,
  ApiError: apiTest.ApiError,
}));

vi.mock("../components/MarkdownEditor", () => ({
  MarkdownEditor: ({
    value,
    onChange,
  }: {
    value: string;
    onChange: (value: string) => void;
  }) => (
    <textarea
      aria-label="Source editor"
      value={value}
      onChange={event => onChange(event.currentTarget.value)}
    />
  ),
}));

function renderPage(initialEntry = "/content") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <ToastProvider>
          <ContentPage />
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const validValidation: ContentValidationResult = {
  artifact_id: "skill-1",
  status: "valid",
  diagnostics: [],
  preview: "# Demo Skill",
};

const skillSummary: ContentArtifactSummary = {
  artifact_id: "skill-1",
  kind: "skill",
  title: "demo-skill",
  path: "skills/demo-skill/SKILL.md",
  language: "markdown",
  base_hash: "a".repeat(64),
  git_status: "",
  validation: validValidation,
  last_commit: {
    hash: "abc",
    short_hash: "abc",
    author: "Test",
    authored_at: "2026-04-30T00:00:00+00:00",
    subject: "Initial content",
  },
  metadata: {},
};

const promptSummary: ContentArtifactSummary = {
  ...skillSummary,
  artifact_id: "prompt-1",
  kind: "prompt_spec",
  title: "demo.prompt",
  path: "brain/prompts/specs/demo.prompt.v1.yaml",
  language: "yaml",
};

const skillDetail: ContentArtifactDetail = {
  ...skillSummary,
  content: "---\nname: demo-skill\n---\n# Demo Skill\n",
  preview: "# Demo Skill",
};

function arrangeDefaults() {
  apiMock.contentArtifacts.mockResolvedValue({
    artifacts: [skillSummary, promptSummary],
    total: 2,
  });
  apiMock.contentArtifact.mockResolvedValue(skillDetail);
  apiMock.contentValidate.mockResolvedValue(validValidation);
  apiMock.contentSave.mockResolvedValue({
    ...skillDetail,
    content: "---\nname: demo-skill\n---\n# Demo Skill\n\nUpdated.\n",
    base_hash: "b".repeat(64),
  });
  apiMock.contentDiff.mockResolvedValue({ artifact_id: "skill-1", diff: "+Updated." });
  apiMock.contentHistory.mockResolvedValue({
    artifact_id: "skill-1",
    history: [skillSummary.last_commit],
  });
  apiMock.contentVersion.mockResolvedValue({
    artifact_id: "skill-1",
    committed: true,
    commit: skillSummary.last_commit,
    message: "Version created",
    history: [skillSummary.last_commit],
  });
}

describe("ContentPage", () => {
  beforeEach(() => {
    let toastId = 0;
    vi.stubGlobal("crypto", { randomUUID: () => `toast-${toastId += 1}` });
    arrangeDefaults();
  });

  afterEach(() => {
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  it("lists editable artifacts and loads the selected source", async () => {
    renderPage();

    expect(await screen.findByText("demo-skill")).toBeTruthy();
    expect(screen.getByText("demo.prompt")).toBeTruthy();
    expect((await screen.findByLabelText("Source editor") as HTMLTextAreaElement).value).toBe(skillDetail.content);

    await userEvent.selectOptions(screen.getByDisplayValue("All"), "prompt_spec");

    expect(screen.getByText("demo.prompt")).toBeTruthy();
  });

  it("renders validation diagnostics and keeps save blocked for invalid content", async () => {
    const invalidValidation: ContentValidationResult = {
      artifact_id: "skill-1",
      status: "error",
      diagnostics: [
        {
          severity: "error",
          rule: "name-matches-folder",
          message: "Frontmatter name must match folder.",
          path: "skills/demo-skill/SKILL.md",
        },
      ],
      preview: "",
    };
    apiMock.contentValidate.mockResolvedValue(invalidValidation);
    const user = userEvent.setup();
    renderPage();

    await user.clear(await screen.findByLabelText("Source editor"));
    await user.type(screen.getByLabelText("Source editor"), "---\nname: other\n---\n# Broken\n");
    await user.click(screen.getByRole("button", { name: "Validate" }));

    expect(await screen.findByText("name-matches-folder")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("validates, saves, shows diff/history, and creates an explicit version", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(await screen.findByLabelText("Source editor"), "\nUpdated.");
    await user.click(screen.getByRole("button", { name: "Validate" }));
    await waitFor(() => expect(apiMock.contentValidate).toHaveBeenCalledWith("skill-1", expect.stringContaining("Updated.")));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(apiMock.contentSave).toHaveBeenCalledWith("skill-1", expect.objectContaining({
      content: expect.stringContaining("Updated."),
      base_hash: "a".repeat(64),
    })));

    await user.click(screen.getByRole("button", { name: "diff" }));
    expect(await screen.findByText("+Updated.")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "history" }));
    expect(await screen.findByText("Initial content")).toBeTruthy();
    await user.clear(screen.getByPlaceholderText("Commit message"));
    await user.type(screen.getByPlaceholderText("Commit message"), "Version demo skill");
    await user.click(screen.getByRole("button", { name: "Create version" }));

    await waitFor(() => expect(apiMock.contentVersion).toHaveBeenCalledWith("skill-1", "Version demo skill"));
  });

  it("guards dirty editor state and can discard local edits", async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderPage();

    const editor = await screen.findByLabelText("Source editor") as HTMLTextAreaElement;
    await user.type(editor, "\nLocal draft.");
    expect(screen.getAllByText("unvalidated").length).toBeGreaterThan(0);

    await user.click(screen.getByText("demo.prompt"));
    expect(confirmSpy).toHaveBeenCalledWith("Discard unsaved content changes?");
    expect((screen.getByLabelText("Source editor") as HTMLTextAreaElement).value).toContain("Local draft.");

    await user.click(screen.getByRole("button", { name: "history" }));
    expect((screen.getByRole("button", { name: "Create version" }) as HTMLButtonElement).disabled).toBe(true);

    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect((screen.getByLabelText("Source editor") as HTMLTextAreaElement).value).toBe(skillDetail.content);
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("reloads a changed artifact when the base hash changes", async () => {
    const updatedDetail: ContentArtifactDetail = {
      ...skillDetail,
      content: `${skillDetail.content}\nReloaded from disk.\n`,
      base_hash: "c".repeat(64),
    };
    apiMock.contentArtifact
      .mockResolvedValueOnce(skillDetail)
      .mockResolvedValueOnce(updatedDetail);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    renderPage();

    await user.type(await screen.findByLabelText("Source editor"), "\nLocal draft.");
    await user.click(screen.getByRole("button", { name: "Reload" }));

    await waitFor(() => expect(apiMock.contentArtifact).toHaveBeenCalledTimes(2));
    await waitFor(() => expect((screen.getByLabelText("Source editor") as HTMLTextAreaElement).value).toContain("Reloaded from disk."));
  });

  it("shows a conflict when the backend rejects a stale save", async () => {
    const conflict = new apiTest.ApiError(
      "Conflict",
      409,
      JSON.stringify({
        detail: {
          status: "conflict",
          message: "Artifact changed on disk. Reload before saving.",
          current_hash: "c".repeat(64),
          current_content: `${skillDetail.content}\nExternal change.\n`,
        },
      }),
    );
    apiMock.contentSave.mockRejectedValue(conflict);
    const user = userEvent.setup();
    renderPage();

    await user.type(await screen.findByLabelText("Source editor"), "\nUpdated.");
    await user.click(screen.getByRole("button", { name: "Validate" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect((await screen.findByRole("alert")).textContent).toContain("changed on disk");
    expect(screen.getByRole("button", { name: "Compare draft" })).toBeTruthy();
    expect(await screen.findByText("- External change.", { exact: false })).toBeTruthy();
    expect(screen.getByText("+ Updated.", { exact: false })).toBeTruthy();
  });
});

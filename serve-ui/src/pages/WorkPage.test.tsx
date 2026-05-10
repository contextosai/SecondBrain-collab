import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import WorkPage from "./WorkPage";
import { api } from "../lib/api";
import { ToastProvider } from "../components/Toast";

vi.mock("../lib/api", () => ({
  api: {
    workSummary: vi.fn(),
    projects: vi.fn(),
    project: vi.fn(),
    tasks: vi.fn(),
    task: vi.fn(),
    updateTask: vi.fn(),
    decisions: vi.fn(),
    decision: vi.fn(),
    approvals: vi.fn(),
    approval: vi.fn(),
    approve: vi.fn(),
    deny: vi.fn(),
  },
}));

function renderPage(initialEntry = "/work?tab=projects&id=proj_1") {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <MemoryRouter initialEntries={[initialEntry]}>
          <WorkPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const workSummaryMock = vi.mocked(api.workSummary);
const projectsMock = vi.mocked(api.projects);
const projectMock = vi.mocked(api.project);
const tasksMock = vi.mocked(api.tasks);
const taskMock = vi.mocked(api.task);
const updateTaskMock = vi.mocked(api.updateTask);
const decisionsMock = vi.mocked(api.decisions);
const decisionMock = vi.mocked(api.decision);
const approvalsMock = vi.mocked(api.approvals);
const approvalMock = vi.mocked(api.approval);

describe("WorkPage", () => {
  beforeEach(() => {
    workSummaryMock.mockResolvedValue({
      operator_context: {
        commitments: [
          {
            commitment_id: "com_1",
            title: "Send launch reminder",
            status: "open",
            priority: "medium",
            due_date: "2026-04-26",
            project_id: "proj_1",
            owner: "Alice",
            owner_person_id: "person_alice",
            origin_type: "meeting",
            notes: "Follow up before pilot.",
          },
        ],
        recent_meetings: [
          {
            record_id: "meet_1",
            meeting_title: "Launch sync",
            meeting_date: "2026-04-22",
            project: "Alpha",
            decision_count: 1,
            action_count: 2,
            question_count: 1,
          },
        ],
      },
      work_graph: {
        summary: {
          active_project_count: 1,
          open_task_count: 1,
          open_commitment_count: 1,
          waiting_on_count: 1,
          conversation_count: 1,
          open_loop_count: 1,
        },
        top_items: [],
        people_focus: [
          {
            person_id: "person_alice",
            display_name: "Alice",
            score: 42,
            open_commitment_count: 1,
            pending_action_count: 0,
            project_ids: ["proj_1"],
            linked_commitment_ids: ["com_1"],
            reasons: ["owns launch reminder"],
            reason_summary: "owns launch reminder",
          },
        ],
        active_conversations: [
          {
            conversation_id: "email_thread_1",
            title: "Re: Launch",
            participant_display_name: "Alice",
            waiting_state: "drafted_reply",
            thread_message_count: 3,
            draft_ids: ["draft_1"],
            derived_commitments: [{ title: "Send launch reminder", due_hint: "tomorrow" }],
          },
        ],
        open_loops: [
          { path: "vault/notes.md", line: 12, kind: "TODO", text: "Confirm launch owner" },
        ],
        upcoming_events: [
          { id: "evt_1", summary: "Launch review", start: "2026-04-25T12:00:00Z", attendee_count: 4 },
        ],
      },
      work_plan: {
        generated_at: "2026-04-25T00:00:00Z",
        counts: { backlog: 1, todo: 1, doing: 1, blocked: 1, done: 1, open: 4, total: 5 },
        lanes: [
          {
            id: "backlog",
            label: "Backlog",
            count: 1,
            tasks: [{
              task_ref: "scheduled:task_backlog",
              source: "scheduled",
              task_id: "task_backlog",
              title: "Capture parking lot",
              description: "",
              status: "pending",
              priority: "low",
              due_at: null,
              recurrence: null,
              project_id: "proj_1",
              project_name: "Alpha",
              owner: "",
              owner_person_id: null,
              labels: [],
              blockers: [],
              created_at: "2026-04-22T00:00:00Z",
              updated_at: "2026-04-22T00:00:00Z",
              metadata: {},
              lane: "backlog",
              lane_label: "Backlog",
              lane_reason: "ready but not yet scheduled",
            }],
          },
          {
            id: "todo",
            label: "Todo",
            count: 1,
            tasks: [{
              task_ref: "scheduled:task_1",
              source: "scheduled",
              task_id: "task_1",
              title: "Prepare checklist",
              description: "Before launch",
              status: "pending",
              priority: "high",
              due_at: null,
              recurrence: null,
              project_id: "proj_1",
              project_name: "Alpha",
              owner: "",
              owner_person_id: null,
              labels: [],
              blockers: [],
              created_at: "2026-04-22T00:00:00Z",
              updated_at: "2026-04-22T00:00:00Z",
              metadata: {},
              lane: "todo",
              lane_label: "Todo",
              lane_reason: "high priority",
            }],
          },
          { id: "doing", label: "Doing", count: 1, tasks: [] },
          { id: "blocked", label: "Blocked", count: 1, tasks: [] },
          { id: "done", label: "Done", count: 1, tasks: [] },
        ],
        projects: [{
          project_id: "proj_1",
          name: "Alpha",
          status: "active",
          priority: "high",
          visibility: "private",
          knowledge_mode: "curated",
          deadline: "2026-05-01",
          created_at: "2026-04-22T00:00:00Z",
          task_count: 1,
          open_task_count: 1,
          commitment_count: 1,
          open_commitment_count: 1,
          knowledge_source_count: 1,
          member_count: 1,
          health: "ready",
          risk_reasons: [],
          lane_counts: { backlog: 1, todo: 1, doing: 1, blocked: 1, done: 1 },
          blocked_task_count: 1,
          open_work_count: 4,
          next_action: null,
        }],
      },
      recommended_actions: [{ why: "Project needs review", command: "sb projects brief proj_1" }],
      top_items: [{ entity_id: "proj_1", entity_type: "project", title: "Alpha", score: 91, why: "active" }],
      stale_commitments: [{ commitment_id: "com_stale", title: "Close beta loop", owner: "Bob", days_overdue: 3 }],
      dormant_projects: [],
      decision_watchlist: [{ decision_id: "dec_watch", title: "Delay launch", assessment: "watch", stale_commitment_count: 1, pending_action_count: 0 }],
      pending_governed_actions: [],
    });
    projectsMock.mockResolvedValue({
      projects: [
        {
          project_id: "proj_1",
          name: "Alpha",
          status: "active",
          priority: "high",
          visibility: "private",
          knowledge_mode: "curated",
          deadline: "2026-05-01",
          created_at: "2026-04-22T00:00:00Z",
          task_count: 1,
          open_task_count: 1,
          commitment_count: 1,
          open_commitment_count: 1,
          knowledge_source_count: 1,
          member_count: 1,
        },
      ],
    });
    projectMock.mockResolvedValue({
      project: {
        project_id: "proj_1",
        name: "Alpha",
        description: "Launch readiness",
        status: "active",
        priority: "high",
        instructions: "Use launch terminology consistently.",
        visibility: "private",
        knowledge_mode: "curated",
        deadline: "2026-05-01",
        goals: [],
        milestones: [{ milestone_id: "ms_1", title: "Pilot", status: "pending" }],
        created_at: "2026-04-22T00:00:00Z",
        updated_at: "2026-04-22T00:00:00Z",
      },
      tasks: [],
      commitments: [{ commitment_id: "com_1", title: "Send reminder", status: "open", priority: "medium" }],
      decisions: [{ decision_ref: "catalog:dec_1", source: "catalog", decision_id: "dec_1", title: "Read only first", status: "cataloged", rationale: "Lower risk", project: "Alpha", evidence_refs: [], subject_ids: [], tags: [] }],
      knowledge_sources: [{ source_id: "pks_1", source_type: "file", source_ref: "vault/launch.md", title: "Launch brief", summary: "Launch scope" }],
      members: [{ member_id: "alice@example.com", display_name: "Alice", role: "can_edit", status: "active" }],
      workspace: { visibility: "private", knowledge_mode: "curated", knowledge_source_count: 1, member_count: 1, linked_session_count: 1, has_instructions: true },
      recent_sessions: [{ session_id: "chat_1", title: "Launch chat", role: "chat" }],
    });
    tasksMock.mockResolvedValue({
      tasks: [
        {
          task_ref: "scheduled:task_1",
          source: "scheduled",
          task_id: "task_1",
          title: "Prepare checklist",
          description: "Before launch",
          status: "pending",
          priority: "high",
          due_at: null,
          recurrence: null,
          project_id: "proj_1",
          owner: "",
          owner_person_id: null,
          labels: [],
          blockers: [],
          created_at: "2026-04-22T00:00:00Z",
          updated_at: "2026-04-22T00:00:00Z",
          metadata: {},
        },
      ],
    });
    taskMock.mockResolvedValue({
      task: {
        task_ref: "scheduled:task_1",
        source: "scheduled",
        task_id: "task_1",
        title: "Prepare checklist",
        description: "Before launch",
        status: "pending",
        priority: "high",
        due_at: null,
        recurrence: null,
        project_id: "proj_1",
        owner: "",
        owner_person_id: null,
        labels: [],
        blockers: [],
        created_at: "2026-04-22T00:00:00Z",
        updated_at: "2026-04-22T00:00:00Z",
        metadata: {},
      },
    });
    updateTaskMock.mockResolvedValue({
      task: {
        task_ref: "scheduled:task_1",
        source: "scheduled",
        task_id: "task_1",
        title: "Prepare checklist",
        description: "Before launch",
        status: "done",
        priority: "high",
        due_at: null,
        recurrence: null,
        project_id: "proj_1",
        owner: "",
        owner_person_id: null,
        labels: [],
        blockers: [],
        created_at: "2026-04-22T00:00:00Z",
        updated_at: "2026-04-22T00:00:00Z",
        metadata: {},
      },
    });
    decisionsMock.mockResolvedValue({
      decisions: [
        { decision_ref: "runtime:dr_1", source: "runtime", decision_id: "dr_1", title: "launch.scope", status: "DECIDED", rationale: "Keep small", project: null, actor_type: "agent", actor_id: "planner", confidence: 0.8, evidence_refs: [], subject_ids: [], trace_id: "trace_1", created_at: "2026-04-22T00:00:00Z", timestamp: "2026-04-22T00:00:00Z", tags: ["launch"] },
      ],
    });
    decisionMock.mockResolvedValue({
      decision: { decision_ref: "runtime:dr_1", source: "runtime", decision_id: "dr_1", title: "launch.scope", status: "DECIDED", rationale: "Keep small", project: null, actor_type: "agent", actor_id: "planner", confidence: 0.8, evidence_refs: [], subject_ids: [], trace_id: "trace_1", created_at: "2026-04-22T00:00:00Z", timestamp: "2026-04-22T00:00:00Z", tags: ["launch"] },
      raw: { record_id: "dr_1" },
    });
    approvalsMock.mockResolvedValue({ approvals: [] });
    approvalMock.mockResolvedValue({ approval: {} as never });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders project detail with linked tasks, commitments, and decisions", async () => {
    renderPage();

    expect(await screen.findByText("Entity Graph")).toBeTruthy();
    expect(await screen.findByText("Todo, backlog, active work, and blocked execution.")).toBeTruthy();
    expect(screen.getByText("Backlog")).toBeTruthy();
    expect(screen.getByText("Todo")).toBeTruthy();
    expect(screen.getByText("Doing")).toBeTruthy();
    expect(screen.getByText("Blocked")).toBeTruthy();
    expect((await screen.findAllByText("Alpha")).length).toBeGreaterThan(0);
    expect(screen.getByText("Capture parking lot")).toBeTruthy();
    expect(await screen.findByText("Launch readiness")).toBeTruthy();
    expect(screen.getByText("Use launch terminology consistently.")).toBeTruthy();
    expect(screen.getByText("Launch brief")).toBeTruthy();
    expect(screen.getByText("Alice")).toBeTruthy();
    expect(screen.getByText("Launch chat")).toBeTruthy();
    expect(screen.getByText("Send reminder")).toBeTruthy();
    expect(screen.getByText("Read only first")).toBeTruthy();
  });

  it("updates task status from the task tab", async () => {
    const user = userEvent.setup();
    renderPage("/work?tab=tasks&id=scheduled%3Atask_1");

    expect((await screen.findAllByText("Prepare checklist")).length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "Mark done" }));

    await waitFor(() => {
      expect(updateTaskMock).toHaveBeenCalledWith("scheduled:task_1", { status: "done" });
    });
  });

  it("exposes people graph, commitment, conversation, event, and open-loop entities", async () => {
    const user = userEvent.setup();
    renderPage("/entities?tab=people&id=person_alice");

    expect(await screen.findByRole("heading", { name: "Entities", level: 1 })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Work Plan/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Follow-through/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /People & Threads/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Review Queue/ })).toBeTruthy();
    expect((await screen.findAllByText("People Graph")).length).toBeGreaterThan(0);
    expect((await screen.findAllByText("Alice")).length).toBeGreaterThan(0);
    expect(screen.getByText("Why this person matters")).toBeTruthy();
    expect(screen.getAllByText("owns launch reminder").length).toBeGreaterThan(0);

    await user.click(screen.getByRole("button", { name: /Follow-through/ }));
    await user.click(screen.getByRole("button", { name: /Commitments/ }));
    expect((await screen.findAllByText("Send launch reminder")).length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: /Send launch reminder/ }));
    expect(screen.getByText("Follow up before pilot.")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: /People & Threads/ }));
    await user.click(screen.getByRole("button", { name: /Conversations/ }));
    expect((await screen.findAllByText("Re: Launch")).length).toBeGreaterThan(0);
    expect(screen.getByText("Derived Commitments")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: /Follow-through/ }));
    await user.click(screen.getByRole("button", { name: /Events/ }));
    expect((await screen.findAllByText("Launch review")).length).toBeGreaterThan(0);
    expect(screen.getByText("Meeting Outputs")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: /Open Loops/ }));
    expect((await screen.findAllByText("Confirm launch owner")).length).toBeGreaterThan(0);
  });
});

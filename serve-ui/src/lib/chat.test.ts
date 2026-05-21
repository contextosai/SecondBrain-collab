import {
  HANDLED_EVENT_TYPES,
  createInitialStreamState,
  eventLabel,
  mergeMessages,
  normalizeQuotaPayload,
  reduceStreamEvent,
} from "./chat";

describe("chat stream reducer", () => {
  it("tracks token streaming and completion", () => {
    let state = createInitialStreamState("sess_1");
    state = reduceStreamEvent(state, { type: "token", payload: { text: "Hello" } });
    state = reduceStreamEvent(state, { type: "token", payload: { text: " world" } });
    state = reduceStreamEvent(state, {
      type: "completed",
      payload: { text: "Hello world", local_citations: [], web_citations: [] },
    });
    expect(state.assistantText).toBe("Hello world");
    expect(state.completed).toBe(true);
  });

  it("keeps streamed assistant text when completed payload text is blank", () => {
    let state = createInitialStreamState("sess_1");
    state = reduceStreamEvent(state, { type: "token", payload: { text: "Partial answer" } });
    state = reduceStreamEvent(state, {
      type: "completed",
      payload: { text: "", local_citations: [], web_citations: [] },
    });
    expect(state.assistantText).toBe("Partial answer");
    expect(state.completed).toBe(true);
  });

  it("uses the final response event text over a partial token buffer", () => {
    let state = createInitialStreamState("sess_1");
    state = reduceStreamEvent(state, { type: "token", payload: { text: "Part" } });
    state = reduceStreamEvent(state, {
      type: "response",
      payload: { text: "Complete answer" },
    });
    expect(state.assistantText).toBe("Complete answer");
  });

  it("captures approval-required events", () => {
    const state = reduceStreamEvent(createInitialStreamState(), {
      type: "approval_required",
      payload: { request_id: "req_1", tool_name: "write_file" },
    });
    expect(state.approval?.request_id).toBe("req_1");
  });

  it("captures session state and checkpoints", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, {
      type: "session_state",
      payload: { status: "running", session_id: "bg_1" },
    });
    state = reduceStreamEvent(state, {
      type: "session_checkpoint",
      payload: { checkpoint_type: "step", summary_text: "planned" },
    });
    expect(state.sessionState?.status).toBe("running");
    expect(state.checkpoints).toHaveLength(1);
  });

  it("tracks live tools by tool_call_id instead of tool name", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, {
      type: "tool_call",
      payload: { name: "local_search", arguments: { query: "one" }, tool_call_id: "call-1" },
    });
    state = reduceStreamEvent(state, {
      type: "tool_call",
      payload: { name: "local_search", arguments: { query: "two" }, tool_call_id: "call-2" },
    });
    state = reduceStreamEvent(state, {
      type: "tool_result",
      payload: { name: "local_search", tool_call_id: "call-2", result: { ok: true, value: 2 } },
    });

    expect(state.liveTools).toHaveLength(2);
    expect(state.liveTools.find(tool => tool.toolCallId === "call-1")?.status).toBe("pending");
    expect(state.liveTools.find(tool => tool.toolCallId === "call-2")?.status).toBe("ok");
  });

  it("captures tool outcomes and diagnostic events", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, {
      type: "tool_outcome",
      payload: { tool_name: "local_search", tool_call_id: "call-1", status: "timeout", elapsed_ms: 1200 },
    });
    state = reduceStreamEvent(state, {
      type: "context_warning",
      payload: { level: "critical", message: "Near budget" },
    });
    state = reduceStreamEvent(state, {
      type: "step_progress",
      payload: { step_id: "step-1", status: "running", wave: 0, description: "Inspect files" },
    });

    expect(state.liveTools[0]?.status).toBe("timeout");
    expect(state.contextWarnings).toHaveLength(1);
    expect(state.stepProgress).toHaveLength(1);
    expect(state.timeline.length).toBeGreaterThanOrEqual(3);
    expect(state.rawDiagnosticEvents).toHaveLength(2);
  });

  it("captures unified policy, hook, sandbox, transport, and subagent diagnostics", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, {
      type: "policy_decision",
      payload: { outcome: "approval_required", subject: "tool_execution", reason: "write requires approval" },
    });
    state = reduceStreamEvent(state, {
      type: "hook_event",
      payload: { phase: "pre_tool_use", tool_name: "write_file", status: "observed" },
    });
    state = reduceStreamEvent(state, {
      type: "sandbox_notice",
      payload: { resolved_backend: "local_in_process", isolation: "best_effort" },
    });
    state = reduceStreamEvent(state, {
      type: "transport_diagnostic",
      payload: { provider_requested: "anthropic", provider_actual: "openai", status: "degraded" },
    });
    state = reduceStreamEvent(state, {
      type: "loop_warning",
      payload: { status: "blocked", signal: "repeated_tool_signature", repeat_count: 3 },
    });
    state = reduceStreamEvent(state, {
      type: "subagent_event",
      payload: { agent_id: "subagent_1", status: "completed" },
    });

    expect(state.policyDecisions).toHaveLength(1);
    expect(state.hookEvents).toHaveLength(1);
    expect(state.sandboxNotices).toHaveLength(1);
    expect(state.transportDiagnostics).toHaveLength(1);
    expect(state.loopWarnings).toHaveLength(1);
    expect(state.subagentEvents).toHaveLength(1);
  });

  it("captures skill routing explain data from completed events", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, {
      type: "completed",
      payload: {
        text: "Done",
        selected_skills: ["reviewer"],
        skill_explain: {
          selected: ["reviewer"],
          decisions: [{ skill_name: "reviewer", selected: true, score: 0.91 }],
        },
      },
    });
    expect(state.selectedSkills).toEqual(["reviewer"]);
    expect(state.skillExplain?.selected).toEqual(["reviewer"]);
  });

  it("appends thinking and reflection traces in stream order", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, { type: "thinking", payload: { text: "First trace." } });
    state = reduceStreamEvent(state, { type: "thinking", payload: { text: "Second trace." } });
    state = reduceStreamEvent(state, { type: "reflection", payload: { text: "First reflection." } });
    state = reduceStreamEvent(state, { type: "reflection", payload: { text: "Second reflection." } });

    expect(state.thinkingText).toBe("First trace.\n\nSecond trace.");
    expect(state.reflection).toBe("First reflection.\n\nSecond reflection.");
  });

  it("merges completed trace fields without wiping streamed trace text", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, { type: "thinking", payload: { text: "Streamed trace." } });
    state = reduceStreamEvent(state, {
      type: "completed",
      payload: {
        text: "Done",
        thinking_text: "Streamed trace.",
        reflection_text: "Completed reflection.",
      },
    });

    expect(state.thinkingText).toBe("Streamed trace.");
    expect(state.reflection).toBe("Completed reflection.");
    expect(state.assistantText).toBe("Done");
  });

  it("normalizes usage quota payloads and usage availability", () => {
    const state = reduceStreamEvent(createInitialStreamState(), {
      type: "usage",
      payload: {
        input_tokens: 42,
        output_tokens: 17,
        cache_read_tokens: 11,
        cache_creation_tokens: 3,
        cost_usd: 0.0123,
        usage_available: false,
      },
    });

    expect(state.inputTokens).toBe(42);
    expect(state.outputTokens).toBe(17);
    expect(state.cacheReadTokens).toBe(11);
    expect(state.cacheCreationTokens).toBe(3);
    expect(state.costUsd).toBe(0.0123);
    expect(state.usageAvailable).toBe(false);
    expect(state.quota?.budget?.input_tokens).toBe(42);
    expect(state.quota?.budget?.usage_available).toBe(false);
  });

  it("preserves streamed usage and quota when completed payload is sparse", () => {
    let state = createInitialStreamState();
    state = reduceStreamEvent(state, {
      type: "usage",
      payload: {
        input_tokens: 10,
        output_tokens: 5,
        quota: { total_tokens: 15, max_session_tokens: 100 },
      },
    });
    state = reduceStreamEvent(state, {
      type: "completed",
      payload: { text: "Done" },
    });

    expect(state.inputTokens).toBe(10);
    expect(state.outputTokens).toBe(5);
    expect(state.quota?.budget?.total_tokens).toBe(15);
    expect(state.costUsd).toBeNull();
  });

  it("normalizes wrapped session quota payloads", () => {
    const quota = normalizeQuotaPayload({
      budget: { total_tokens: 20, max_session_tokens: 100 },
      decision: { status: "warned", reason: "near limit" },
    });

    expect(quota?.budget?.total_tokens).toBe(20);
    expect(quota?.decision?.status).toBe("warned");
  });

  it("merges optimistic user and assistant messages", () => {
    const merged = mergeMessages([{ role: "assistant", content: "Prior" }], "Question", {
      ...createInitialStreamState(),
      assistantText: "Answer",
      completed: true,
    });
    expect(merged).toHaveLength(3);
    expect(merged[1].content).toBe("Question");
    expect(merged[2].content).toBe("Answer");
  });

  it("covers the extended SSE contract", () => {
    expect(HANDLED_EVENT_TYPES.has("tool_outcome")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("tool_batch")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("tool_selected")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("tool_validation_error")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("context_warning")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("context_compacted")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("step_progress")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("policy_decision")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("hook_event")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("sandbox_notice")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("transport_diagnostic")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("loop_warning")).toBe(true);
    expect(HANDLED_EVENT_TYPES.has("subagent_event")).toBe(true);
  });

  it("keeps timeline labels explicit for handled non-content events", () => {
    const contentOnlyEvents = new Set(["token", "response"]);

    for (const eventType of HANDLED_EVENT_TYPES) {
      if (contentOnlyEvents.has(eventType)) continue;
      const label = eventLabel({ type: eventType, payload: {} });
      expect(label, `${eventType} should have a compact timeline label`).toBeTruthy();
    }
  });

  it("labels antahkarana events as runtime responsibility checks", () => {
    expect(eventLabel({
      type: "antahkarana",
      payload: { cognition_summary: { headline: "Draft next steps" } },
    })).toBe("Antahkarana runtime checked: Draft next steps");
    expect(eventLabel({
      type: "antahkarana",
      payload: { blocked: true, cognition_summary: { headline: "policy risk" } },
    })).toBe("Antahkarana guard blocked: policy risk");
  });

  it("tracks turn lifecycle events in the timeline", () => {
    let state = createInitialStreamState("sess_1");
    state = reduceStreamEvent(state, {
      type: "turn_start",
      payload: { session_id: "sess_1", turn_number: 2 },
    });
    state = reduceStreamEvent(state, {
      type: "turn_start_tools",
      payload: { tool_count: 3 },
    });
    state = reduceStreamEvent(state, {
      type: "turn_end",
      payload: { session_id: "sess_1" },
    });

    expect(state.timeline.map(event => event.type)).toEqual([
      "turn_start",
      "turn_start_tools",
      "turn_end",
    ]);
  });
});

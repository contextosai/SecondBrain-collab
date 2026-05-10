import Foundation

enum PreviewData {
    static let now = Date()

    static let chatSessions: [SBChatSession] = [
        SBChatSession(
            id: "chat_1",
            title: "Weekly Ops Review",
            updatedAt: now,
            tags: ["ops", "priority"],
            modelName: "gpt-5-mini",
            costUsd: 0.14,
            latencyMs: 840
        ),
        SBChatSession(
            id: "chat_2",
            title: "Travel Planning",
            updatedAt: now.addingTimeInterval(-3600),
            tags: ["travel"],
            modelName: "gemini-2.0-flash",
            costUsd: 0.08,
            latencyMs: 620
        ),
    ]

    static let chatMessages: [SBChatMessage] = [
        SBChatMessage(id: "m_1", sessionId: "chat_1", role: .user, text: "Summarize blockers.", createdAt: now.addingTimeInterval(-300)),
        SBChatMessage(id: "m_2", sessionId: "chat_1", role: .assistant, text: "Top blocker is approval backlog in gateway workflows.", createdAt: now.addingTimeInterval(-260)),
        SBChatMessage(id: "m_3", sessionId: "chat_1", role: .assistant, text: "I also found two stale automations.", createdAt: now.addingTimeInterval(-200)),
    ]

    static let searchResults: [SBSearchResult] = [
        SBSearchResult(id: "sr_1", type: .docs, title: "Gateway Improvement Plan", snippet: "Approval queue can grow without SLA...", score: 0.92, updatedAt: now.addingTimeInterval(-5000), source: "docs/gateway-improvement-plan.md"),
        SBSearchResult(id: "sr_2", type: .chats, title: "Weekly Ops Review", snippet: "Pending approval requests older than 24h", score: 0.80, updatedAt: now.addingTimeInterval(-7200), source: "chat_1"),
        SBSearchResult(id: "sr_3", type: .events, title: "approval_request", snippet: "Command requires explicit approval", score: 0.74, updatedAt: now.addingTimeInterval(-2600), source: "event:req_abc"),
    ]

    static let contextPacks: [SBContextPack] = [
        SBContextPack(
            id: "pack_1",
            name: "Ops Escalation Context",
            items: [
                SBPackItem(id: "pi_1", type: .searchResult, title: "Gateway Improvement Plan", note: "Focus on stale approvals", referencedId: "sr_1"),
                SBPackItem(id: "pi_2", type: .message, title: "Weekly Ops Message", note: nil, referencedId: "m_2"),
            ],
            updatedAt: now.addingTimeInterval(-3600),
            tokenEstimate: 1420
        )
    ]

    static let runs: [SBRun] = [
        SBRun(id: "run_1", title: "sb tasks run tg_100", status: .running, startedAt: now.addingTimeInterval(-180), durationMs: 180_000, costUsd: 0.21, trigger: "command"),
        SBRun(id: "run_2", title: "sb automations run --due-only", status: .failed, startedAt: now.addingTimeInterval(-7200), durationMs: 12_000, costUsd: 0.02, trigger: "automation"),
        SBRun(id: "run_3", title: "sb chat", status: .completed, startedAt: now.addingTimeInterval(-12_000), durationMs: 30_000, costUsd: 0.07, trigger: "chat"),
    ]

    static let traceEvents: [SBTraceEvent] = [
        SBTraceEvent(id: "te_1", runId: "run_1", ts: now.addingTimeInterval(-160), kind: "planning", summary: "Task graph loaded", payloadJson: "{\"task_graph_id\":\"tg_100\"}"),
        SBTraceEvent(id: "te_2", runId: "run_1", ts: now.addingTimeInterval(-120), kind: "retrieval", summary: "Context pack compiled", payloadJson: nil),
        SBTraceEvent(id: "te_3", runId: "run_1", ts: now.addingTimeInterval(-80), kind: "tool_call", summary: "run_command", payloadJson: "{\"command\":\"sb traces list\"}"),
        SBTraceEvent(
            id: "te_4",
            runId: "run_1",
            ts: now.addingTimeInterval(-40),
            kind: "tool_call",
            summary: "apply_patch • ok",
            payloadJson: """
            {
              "tool_name": "apply_patch",
              "status": "ok",
              "tool_args": {
                "patch": "*** Begin Patch\\n*** Update File: mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift\\n@@\\n-        case .diff:\\n+        case .review:\\n*** Update File: docs/ui/04-Screen-Specs.md\\n@@\\n-- Open run details, inspect trace events, tool calls, artifacts, and payload diffs.\\n+- Open run details, inspect trace events, changed files, artifacts, and payload diffs.\\n*** End Patch"
              },
              "tool_result": {
                "ok": true,
                "changed_files": [
                  "mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift",
                  "docs/ui/04-Screen-Specs.md"
                ]
              }
            }
            """
        ),
    ]

    static let approvals: [SBApproval] = [
        SBApproval(
            id: "req_abc",
            title: "Run side-effect command",
            riskLevel: .high,
            createdAt: now.addingTimeInterval(-400),
            previewText: "Will modify local state and write files.",
            diffText: "+ updated registry snapshot",
            status: .pending,
            command: "memory stats",
            effect: "side_effecting",
            reason: "Command writes memory audit records.",
            sourceLabel: "command_runner"
        ),
        SBApproval(
            id: "req_def",
            title: "Trigger integration sync",
            riskLevel: .medium,
            createdAt: now.addingTimeInterval(-1200),
            previewText: "Will call external API endpoint.",
            diffText: nil,
            status: .pending,
            command: "integrations sync-all --due-only",
            effect: "side_effecting",
            reason: "External network actions require explicit confirmation.",
            sourceLabel: "automation"
        ),
    ]

    static let commands: [SBCommand] = [
        SBCommand(
            path: ["sb", "chat"],
            title: "Chat",
            description: "Start interactive chat",
            flags: [
                SBFlag(name: "--stream", type: .bool, defaultValue: "false", help: "Enable streaming", required: false, enumValues: nil),
                SBFlag(name: "--provider", type: .string, defaultValue: "openai", help: "Provider name", required: false, enumValues: nil),
            ],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "tasks", "run"],
            title: "Run Task Graph",
            description: "Execute a planned task graph",
            flags: [
                SBFlag(name: "--json", type: .bool, defaultValue: "false", help: "JSON output", required: false, enumValues: nil),
                SBFlag(name: "--timeout-s", type: .int, defaultValue: "120", help: "Timeout seconds", required: false, enumValues: nil),
            ],
            riskLevel: .high
        ),
        SBCommand(
            path: ["sb", "travel", "plan"],
            title: "Travel Plan",
            description: "Generate a cognitive travel plan",
            flags: [],
            riskLevel: .medium
        ),
        SBCommand(
            path: ["sb", "memory", "stats"],
            title: "Memory Stats",
            description: "Show memory health snapshot",
            flags: [],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "automations", "doctor"],
            title: "Automations Doctor",
            description: "Diagnose automation issues",
            flags: [],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "automations", "fix"],
            title: "Automations Fix",
            description: "Apply automation remediation plan",
            flags: [],
            riskLevel: .high
        ),
        SBCommand(
            path: ["sb", "integrations", "sync-all"],
            title: "Integrations Sync All",
            description: "Run due integration sync jobs",
            flags: [],
            riskLevel: .medium
        ),
        SBCommand(
            path: ["sb", "traces", "list"],
            title: "Trace List",
            description: "List recent trace ids",
            flags: [],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "brain", "research-queue", "list"],
            title: "Research Queue List",
            description: "List queued research tasks",
            flags: [],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "kernel", "info"],
            title: "Kernel Info",
            description: "Show kernel package overview and feature inventory",
            flags: [],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "skills", "list"],
            title: "Skills List",
            description: "Discover local skill packs from skill roots",
            flags: [
                SBFlag(name: "--json", type: .bool, defaultValue: "false", help: "JSON output", required: false, enumValues: nil),
            ],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "agentic", "plan"],
            title: "Agentic Plan",
            description: "Generate a plan for GOAL without executing it",
            flags: [
                SBFlag(name: "goal", isPositional: true, type: .string, defaultValue: nil, help: "Goal prompt", required: true, enumValues: nil),
            ],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "harness", "list"],
            title: "Harness Status",
            description: "List bridge harness availability and capabilities",
            flags: [
                SBFlag(name: "--extended", type: .bool, defaultValue: "false", help: "Include probe-only CLIs", required: false, enumValues: nil),
            ],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "harness", "run"],
            title: "Harness Auto-Route",
            description: "Route a task to Claude Code, Codex, or Gemini",
            flags: [
                SBFlag(name: "task", isPositional: true, type: .string, defaultValue: nil, help: "Task prompt", required: true, enumValues: nil),
            ],
            riskLevel: .medium
        ),
        SBCommand(
            path: ["sb", "claude", "run"],
            title: "Claude Context Run",
            description: "Run Claude Code with SecondBrain context injected",
            flags: [
                SBFlag(name: "task", isPositional: true, type: .string, defaultValue: nil, help: "Task prompt", required: true, enumValues: nil),
            ],
            riskLevel: .medium
        ),
        SBCommand(
            path: ["sb", "codex", "run"],
            title: "Codex Suggest Review",
            description: "Run Codex with SecondBrain context injected",
            flags: [
                SBFlag(name: "task", isPositional: true, type: .string, defaultValue: nil, help: "Task prompt", required: true, enumValues: nil),
                SBFlag(name: "--approval-mode", type: .enumeration, defaultValue: "suggest", help: "Codex approval mode", required: false, enumValues: ["suggest", "auto-edit", "full-auto"]),
            ],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "superpowers", "sessions", "list"],
            title: "Bridge Sessions",
            description: "List durable Claude/Codex bridge sessions",
            flags: [
                SBFlag(name: "--json", type: .bool, defaultValue: "false", help: "JSON output", required: false, enumValues: nil),
            ],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "workspace-context", "status"],
            title: "Workspace Context Status",
            description: "Show bridge workspace-context status",
            flags: [],
            riskLevel: .readOnly
        ),
        SBCommand(
            path: ["sb", "brief"],
            title: "Ask My Life Brief",
            description: "Build a context pack and briefing for a moment prompt",
            flags: [
                SBFlag(name: "moment_prompt", isPositional: true, type: .string, defaultValue: nil, help: "Moment prompt", required: true, enumValues: nil),
                SBFlag(name: "--questions", type: .int, defaultValue: "7", help: "Questions count", required: false, enumValues: nil),
                SBFlag(name: "--no-llm", type: .bool, defaultValue: "false", help: "Skip LLM", required: false, enumValues: nil),
            ],
            riskLevel: .readOnly
        ),
    ]

    static let automations: [SBAutomation] = [
        SBAutomation(id: "auto_1", name: "Morning Health Check", commandTitle: "sb automations health --json", scheduleText: "Daily 09:00", isEnabled: true, nextRunAt: now.addingTimeInterval(3600), integrationType: "inbox", source: "01_inbox", latestRunStatus: "completed", lastSuccessAt: now.addingTimeInterval(-3600), lastError: nil, recentFailureCount: 0, runCount: 6),
        SBAutomation(id: "auto_2", name: "Nightly Sync", commandTitle: "sb integrations sync-all", scheduleText: "Daily 23:00", isEnabled: false, nextRunAt: nil, integrationType: "github", source: "owner/repo", latestRunStatus: "failed", lastSuccessAt: now.addingTimeInterval(-7200), lastError: "GitHub token missing", recentFailureCount: 2, runCount: 14),
    ]

    static let automationRuns: [SBAutomationRun] = [
        SBAutomationRun(id: "ar_1", automationId: "auto_1", trigger: "daemon", status: "completed", startedAt: now.addingTimeInterval(-3600), endedAt: now.addingTimeInterval(-3580), statsJson: "{\"indexed_count\":4}", errorText: nil),
        SBAutomationRun(id: "ar_2", automationId: "auto_1", trigger: "manual", status: "completed", startedAt: now.addingTimeInterval(-7200), endedAt: now.addingTimeInterval(-7180), statsJson: "{\"indexed_count\":2}", errorText: nil),
        SBAutomationRun(id: "ar_3", automationId: "auto_2", trigger: "daemon", status: "failed", startedAt: now.addingTimeInterval(-1200), endedAt: now.addingTimeInterval(-1180), statsJson: "{\"indexed_count\":0}", errorText: "GitHub token missing"),
    ]

    static let integrations: [SBIntegration] = [
        SBIntegration(id: "int_1", name: "Inbox Watch", integrationType: "inbox", status: "active", source: "01_inbox", due: true, updatedAt: now.addingTimeInterval(-1800), lastSuccessAt: now.addingTimeInterval(-3600), lastError: nil, latestRunStatus: "completed", recentFailureCount: 0, runCount: 8),
        SBIntegration(id: "int_2", name: "GitHub Repo", integrationType: "github", status: "active", source: "owner/repo", due: false, updatedAt: now.addingTimeInterval(-900), lastSuccessAt: now.addingTimeInterval(-5400), lastError: "Authentication failed", latestRunStatus: "failed", recentFailureCount: 1, runCount: 5),
    ]

    static let integrationRuns: [SBIntegrationRun] = [
        SBIntegrationRun(id: "ir_1", integrationId: "int_1", trigger: "manual", status: "completed", startedAt: now.addingTimeInterval(-3600), endedAt: now.addingTimeInterval(-3500), statsJson: "{\"indexed_count\":4}", errorText: nil),
        SBIntegrationRun(id: "ir_2", integrationId: "int_2", trigger: "daemon", status: "failed", startedAt: now.addingTimeInterval(-1200), endedAt: now.addingTimeInterval(-1100), statsJson: "{\"indexed_count\":0}", errorText: "Authentication failed"),
    ]

    static let memorySnapshot = SBMemorySnapshot(
        workingMemory: [
            SBMemoryEntry(id: "wm_1", title: "current_project", detail: "SecondBrainMac catch-up", kind: .working, createdAt: now.addingTimeInterval(-1800), updatedAt: now.addingTimeInterval(-600), status: "session_state", metadataSummary: "chat_1"),
        ],
        episodes: [
            SBMemoryEntry(id: "ep_1", title: "Ops Review", detail: "Weekly operations review and follow-ups", kind: .episode, createdAt: now.addingTimeInterval(-86400), updatedAt: now.addingTimeInterval(-86000), status: "meeting", metadataSummary: nil),
        ],
        episodicEvents: [],
        longTerm: [
            SBMemoryEntry(id: "ltm_1", title: "preference", detail: "Prefer daemon-first integrations with CLI fallback.", kind: .longTerm, createdAt: now.addingTimeInterval(-604800), updatedAt: now.addingTimeInterval(-86400), status: "active", metadataSummary: "preference"),
        ]
    )
}

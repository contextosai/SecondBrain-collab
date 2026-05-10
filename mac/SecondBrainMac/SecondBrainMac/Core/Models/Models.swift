import Foundation
import SwiftUI

enum SBSidebarSection: String, CaseIterable, Identifiable, Codable {
    case home = "Agent"
    case chat = "Chats"
    case commandRunner = "Terminal"
    case approvals = "Approvals"
    case runs = "Runs"
    case operations = "Operations"
    case search = "Search"
    case contextPacks = "Context Packs"
    case memory = "Memory"
    case settings = "Settings"

    static let allCases: [SBSidebarSection] = [
        .home,
        .chat,
        .commandRunner,
        .approvals,
        .runs,
        .operations,
        .search,
        .contextPacks,
        .memory,
        .settings,
    ]

    enum SidebarGroup: String, CaseIterable, Identifiable {
        case workspace = "Workspace"
        case library = "Library"
        case system = "System"

        var id: String { rawValue }
    }

    var id: String { rawValue }

    var group: SidebarGroup {
        switch self {
        case .home, .chat, .commandRunner, .approvals, .runs, .operations:
            return .workspace
        case .search, .contextPacks, .memory:
            return .library
        case .settings:
            return .system
        }
    }

    var iconName: String {
        switch self {
        case .home: return "sparkles"
        case .chat: return "bubble.left.and.bubble.right"
        case .commandRunner: return "terminal"
        case .approvals: return "checkmark.shield"
        case .runs: return "timeline.selection"
        case .operations: return "clock.arrow.circlepath"
        case .search: return "magnifyingglass"
        case .contextPacks: return "square.stack"
        case .memory: return "brain.head.profile"
        case .settings: return "gearshape"
        }
    }

    var subtitle: String {
        switch self {
        case .home:
            return "Recent sessions, launch workflows, and operator posture."
        case .chat:
            return "Conversation workspace with runtime controls and slash-command flows."
        case .commandRunner:
            return "Execution shell for structured forms, raw commands, and output."
        case .approvals:
            return "Blocked work awaiting review, approval, or denial."
        case .runs:
            return "Active work, recovery state, and execution telemetry."
        case .operations:
            return "Automation and integration control room."
        case .search:
            return "Retrieval workspace across docs, chats, events, and runs."
        case .contextPacks:
            return "Curated context bundles for execution and research."
        case .memory:
            return "Governed working, episodic, and long-term memory tiers."
        case .settings:
            return "Daemon, provider, and runtime control plane."
        }
    }

    var shortcutKey: KeyEquivalent {
        switch self {
        case .home: return "1"
        case .chat: return "2"
        case .commandRunner: return "3"
        case .approvals: return "4"
        case .runs: return "5"
        case .operations: return "6"
        case .search: return "7"
        case .contextPacks: return "8"
        case .memory: return "9"
        case .settings: return "0"
        }
    }

    var shortcutHint: String {
        switch self {
        case .settings:
            return "Cmd-0"
        default:
            let index = SBSidebarSection.allCases.firstIndex(of: self).map { $0 + 1 } ?? 0
            return "Cmd-\(index)"
        }
    }

    var commandMenuTitle: String {
        "Go \(rawValue)"
    }
}

enum SBAppRoute: Equatable {
    case section(SBSidebarSection)
    case newChat
    case session(String)
    case run(String)
    case taskResult(String)
    case approval(String)
    case operation(mode: SBOperationRouteMode, id: String)
    case memoryEntry(String)
    case contextPack(String)
    case searchResult(String)

    var sidebarSection: SBSidebarSection {
        switch self {
        case .section(let section):
            return section
        case .newChat, .session:
            return .chat
        case .run, .taskResult:
            return .runs
        case .approval:
            return .approvals
        case .operation:
            return .operations
        case .memoryEntry:
            return .memory
        case .contextPack:
            return .contextPacks
        case .searchResult:
            return .search
        }
    }
}

enum SBOperationRouteMode: String, Codable, CaseIterable, Equatable {
    case backgroundSessions
    case sessionAutomations
    case workflowAutomations
    case automations
    case integrations

    var queryValue: String { rawValue }
}

enum SBContextPackSurface: String, Codable, Equatable {
    case nativeEditor
    case sharedReadOnly
}

enum SBChatRole: String, Codable {
    case user
    case assistant
    case system
}

enum SBSearchResultType: String, Codable, CaseIterable {
    case docs
    case chats
    case decisions
    case events
    case runs
}

enum SBPackItemType: String, Codable {
    case message
    case searchResult
    case decision
    case event
    case file
    case run
}

enum SBRunStatus: String, Codable, CaseIterable {
    case queued
    case running
    case completed
    case failed
    case canceled
}

enum SBRiskLevel: String, Codable, CaseIterable {
    case readOnly = "read_only"
    case low
    case medium
    case high
}

enum SBApprovalStatus: String, Codable, CaseIterable {
    case pending
    case approved
    case denied
}

enum SBFlagValueType: String, Codable {
    case bool
    case string
    case int
    case enumeration = "enum"
}

enum SBUIMode: String, Codable, CaseIterable {
    case mock
    case live
}

struct SBChatSession: Identifiable, Codable, Equatable {
    let id: String
    var title: String
    var updatedAt: Date
    var tags: [String]
    var modelName: String
    var costUsd: Double?
    var latencyMs: Int?
}

struct SBChatMessage: Identifiable, Codable, Equatable {
    let id: String
    let sessionId: String
    let role: SBChatRole
    var text: String
    var createdAt: Date
}

struct SBChatSlashCommand: Identifiable, Codable, Equatable {
    var id: String { name }
    let name: String
    let group: String
    let description: String
    let example: String

    var usage: String { "/\(name)" }
}

struct SBChatWorkflowShortcut: Identifiable, Codable, Equatable, Hashable {
    let id: String
    let title: String
    let command: String
    let subtitle: String
    let requiredSlashCommand: String
}

struct SBIntentPromptTemplate: Identifiable, Equatable {
    enum Kind: String, Equatable {
        case scaffold
        case clarification
        case slowTask
        case review
    }

    let id: String
    let kind: Kind
    let title: String
    let subtitle: String
    let prompt: String

    static let desktopAgent: [SBIntentPromptTemplate] = [
        SBIntentPromptTemplate(
            id: "intent-template:scaffold",
            kind: .scaffold,
            title: "Intent Scaffold",
            subtitle: "Start with outcome, constraints, and delegation boundary instead of a blank prompt.",
            prompt: """
            Outcome:
            Constraints:
            Delegation boundary:
            Definition of done:
            """
        ),
        SBIntentPromptTemplate(
            id: "intent-template:clarify",
            kind: .clarification,
            title: "Clarify First",
            subtitle: "Ask the smallest set of follow-up questions before acting when the request is ambiguous.",
            prompt: """
            I need help with:

            Before taking action, ask the smallest set of clarifying questions needed to avoid the wrong move.
            """
        ),
        SBIntentPromptTemplate(
            id: "intent-template:slow-task",
            kind: .slowTask,
            title: "Slow Task Contract",
            subtitle: "Set the run contract up front for work that may take a while.",
            prompt: """
            Goal:
            Time or cost limit:
            Hard boundaries:
            Definition of done:
            Report conceptual breadcrumbs when direction changes:
            """
        ),
        SBIntentPromptTemplate(
            id: "intent-template:review",
            kind: .review,
            title: "Review Existing Work",
            subtitle: "Focus the agent on findings, regressions, and missing tests before summary.",
            prompt: """
            Review this work for bugs, risks, behavioral regressions, and missing tests.
            Prioritize findings over summary.
            """
        ),
    ]
}

enum SBChatWorkflowCatalog {
    static let recommended: [SBChatWorkflowShortcut] = [
        SBChatWorkflowShortcut(
            id: "chat-shortcut:brief",
            title: "Ask My Life Brief",
            command: "/brief I have a call with Alice in 10 minutes",
            subtitle: "Generate a retrieval-grounded briefing before a call",
            requiredSlashCommand: "brief"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:agent-travel",
            title: "Travel Agent",
            command: "/agent travel",
            subtitle: "Switch to the travel profile for the active chat",
            requiredSlashCommand: "agent"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:travel-plan",
            title: "Travel Plan",
            command: "/travel plan Goa --origin DEL --budget 50000",
            subtitle: "Run MCP-backed travel planning",
            requiredSlashCommand: "travel"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:memory-list",
            title: "Memory List",
            command: "/memory list --status active --limit 20",
            subtitle: "Inspect active memory entries",
            requiredSlashCommand: "memory"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:traces-list",
            title: "Trace Sweep",
            command: "/traces list --limit 25",
            subtitle: "Review recent execution traces",
            requiredSlashCommand: "traces"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:automations-health",
            title: "Automations Health",
            command: "/automation-status --max-stale-24h 0",
            subtitle: "Check automation freshness and failures",
            requiredSlashCommand: "automation-status"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:meeting-flow",
            title: "Meeting Flow",
            command: "/meeting-flow notes/team-sync.md --yes",
            subtitle: "Turn notes into decisions and execution-ready actions",
            requiredSlashCommand: "meeting-flow"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:release-flow",
            title: "Release Flow",
            command: "/release-flow ship registry updates --run --approve-plan --yes",
            subtitle: "Plan and execute a gated release workflow",
            requiredSlashCommand: "release-flow"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:incident-flow",
            title: "Incident Triage",
            command: "/incident-flow Action: @oncall roll back",
            subtitle: "Convert incident signals into a prioritized response plan",
            requiredSlashCommand: "incident-flow"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:delegate-flow",
            title: "Delegate Flow",
            command: "/delegate-flow investigate integration lag --to-agent researcher",
            subtitle: "Route delegated work through A2A metadata",
            requiredSlashCommand: "delegate-flow"
        ),
        SBChatWorkflowShortcut(
            id: "chat-shortcut:build-adk",
            title: "Build ADK",
            command: "/build-adk Design an approval-aware runtime agent --dry-run",
            subtitle: "Generate an ADK blueprint and scaffold guidance",
            requiredSlashCommand: "build-adk"
        ),
    ]

    static func availableShortcuts(from commands: [SBChatSlashCommand]) -> [SBChatWorkflowShortcut] {
        let discovered = Set(commands.map { $0.name.lowercased() })
        return recommended.filter { discovered.contains($0.requiredSlashCommand) }
    }
}

enum SBChatStreamEvent: Equatable {
    case session(String)
    case thinking(String)
    case token(String)
    case toolCall(name: String, arguments: String?)
    case toolResult(name: String, result: String?)
    case completed(sessionId: String?, text: String?)
    case error(String)
}

struct SBSearchResult: Identifiable, Codable, Equatable {
    let id: String
    let type: SBSearchResultType
    let title: String
    let snippet: String
    let score: Double?
    let updatedAt: Date
    let source: String
}

struct SBPackItem: Identifiable, Codable, Equatable {
    let id: String
    let type: SBPackItemType
    var title: String
    var note: String?
    var referencedId: String
}

struct SBContextPack: Identifiable, Codable, Equatable {
    let id: String
    var name: String
    var items: [SBPackItem]
    var updatedAt: Date
    var tokenEstimate: Int?
}

struct SBRun: Identifiable, Codable, Equatable {
    let id: String
    var title: String
    var status: SBRunStatus
    var startedAt: Date
    var durationMs: Int?
    var costUsd: Double?
    var trigger: String
}

struct SBTraceEvent: Identifiable, Codable, Equatable {
    let id: String
    let runId: String
    let ts: Date
    let kind: String
    let summary: String
    let payloadJson: String?
}

struct SBRunChangedFile: Identifiable, Equatable, Hashable {
    let path: String
    var diffText: String?

    var id: String { path }

    var displayName: String {
        let value = URL(fileURLWithPath: path).lastPathComponent
        return value.isEmpty ? path : value
    }

    var directoryPath: String? {
        let value = (path as NSString).deletingLastPathComponent
        guard !value.isEmpty, value != ".", value != path else { return nil }
        return value
    }

    func absolutePath(workspacePath: String) -> String {
        if path.hasPrefix("/") {
            return URL(fileURLWithPath: path).standardizedFileURL.path
        }
        let base = workspacePath.trimmingCharacters(in: .whitespacesAndNewlines)
        return URL(fileURLWithPath: base).appendingPathComponent(path).standardizedFileURL.path
    }
}

struct SBRunCodeReviewSummary: Equatable {
    let files: [SBRunChangedFile]
    let primaryDiffText: String?
    let sourceEventID: String?
    let sourceEventSummary: String?
    let diffCandidateCount: Int

    var hasChanges: Bool {
        !files.isEmpty || Self.normalized(primaryDiffText) != nil
    }

    func file(path: String?) -> SBRunChangedFile? {
        guard let path else { return nil }
        return files.first(where: { $0.path == path })
    }

    func diffText(for path: String?) -> String? {
        if let path, let diff = Self.normalized(file(path: path)?.diffText) {
            return diff
        }
        return Self.normalized(primaryDiffText)
    }

    static func derive(from events: [SBTraceEvent]) -> SBRunCodeReviewSummary {
        var orderedPaths: [String] = []
        var seenPaths = Set<String>()
        var diffByPath: [String: [String]] = [:]
        var primaryDiffText: String?
        var sourceEventID: String?
        var sourceEventSummary: String?
        var diffCandidateCount = 0

        for event in events.sorted(by: { $0.ts > $1.ts }) {
            let inspection = SBRunTracePayloadInspector.inspect(payloadJson: event.payloadJson)
            for path in inspection.paths {
                let normalizedPath = SBRunTracePayloadInspector.normalizePath(path)
                guard !normalizedPath.isEmpty else { continue }
                if seenPaths.insert(normalizedPath).inserted {
                    orderedPaths.append(normalizedPath)
                }
            }

            for diff in inspection.diffs {
                let normalizedDiff = normalized(diff)
                guard let normalizedDiff else { continue }
                diffCandidateCount += 1
                if primaryDiffText == nil {
                    primaryDiffText = normalizedDiff
                    sourceEventID = event.id
                    sourceEventSummary = event.summary
                }
                for chunk in SBRunTracePayloadInspector.diffChunks(from: normalizedDiff) {
                    let normalizedPath = SBRunTracePayloadInspector.normalizePath(chunk.path)
                    guard !normalizedPath.isEmpty else { continue }
                    if seenPaths.insert(normalizedPath).inserted {
                        orderedPaths.append(normalizedPath)
                    }
                    diffByPath[normalizedPath, default: []].append(chunk.text)
                }
            }
        }

        let files = orderedPaths.map { path in
            let diffText = normalized(diffByPath[path]?.joined(separator: "\n\n"))
            return SBRunChangedFile(path: path, diffText: diffText)
        }

        return SBRunCodeReviewSummary(
            files: files,
            primaryDiffText: normalized(primaryDiffText),
            sourceEventID: sourceEventID,
            sourceEventSummary: sourceEventSummary,
            diffCandidateCount: diffCandidateCount
        )
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBWorkspaceRepoFileState: Identifiable, Equatable {
    let path: String
    let indexStatus: Character
    let workTreeStatus: Character

    var id: String { path }

    var shortCode: String { "\(indexStatus)\(workTreeStatus)" }

    var isUntracked: Bool {
        indexStatus == "?" && workTreeStatus == "?"
    }

    var isIgnored: Bool {
        indexStatus == "!" && workTreeStatus == "!"
    }

    var isConflicted: Bool {
        switch shortCode {
        case "DD", "AU", "UD", "UA", "DU", "AA", "UU":
            return true
        default:
            return false
        }
    }

    var isStaged: Bool {
        !isUntracked && !isIgnored && indexStatus != " "
    }

    var hasWorkTreeChanges: Bool {
        !isUntracked && !isIgnored && workTreeStatus != " "
    }

    var statusLabel: String {
        if isConflicted { return "Conflict" }
        if isUntracked { return "Untracked" }
        if isStaged && hasWorkTreeChanges { return "Staged + Modified" }
        if isStaged { return "Staged" }
        if hasWorkTreeChanges { return "Modified" }
        return "Tracked"
    }
}

struct SBWorkspaceRepoSnapshot: Equatable {
    let branchLabel: String?
    let files: [SBWorkspaceRepoFileState]
    let errorMessage: String?

    static let empty = SBWorkspaceRepoSnapshot(branchLabel: nil, files: [], errorMessage: nil)

    var stagedCount: Int {
        files.filter(\.isStaged).count
    }

    var unstagedCount: Int {
        files.filter(\.hasWorkTreeChanges).count
    }

    var untrackedCount: Int {
        files.filter(\.isUntracked).count
    }

    var conflictedCount: Int {
        files.filter(\.isConflicted).count
    }

    var hasChanges: Bool {
        !files.isEmpty
    }

    func file(path: String?) -> SBWorkspaceRepoFileState? {
        guard let path else { return nil }
        return files.first(where: { $0.path == path })
    }

    static func parse(statusOutput: String, errorMessage: String? = nil) -> SBWorkspaceRepoSnapshot {
        let normalizedOutput = statusOutput.replacingOccurrences(of: "\r\n", with: "\n")
        let lines = normalizedOutput.components(separatedBy: "\n")
        var branchLabel: String?
        var files: [SBWorkspaceRepoFileState] = []

        for rawLine in lines {
            guard !rawLine.isEmpty else { continue }
            if rawLine.hasPrefix("## ") {
                let branch = rawLine.dropFirst(3).trimmingCharacters(in: .whitespacesAndNewlines)
                branchLabel = branch.isEmpty ? nil : branch
                continue
            }
            guard rawLine.count >= 3 else { continue }
            let indexStatus = rawLine[rawLine.startIndex]
            let workTreeStatus = rawLine[rawLine.index(after: rawLine.startIndex)]
            let pathStart = rawLine.index(rawLine.startIndex, offsetBy: 3)
            let rawPath = String(rawLine[pathStart...]).trimmingCharacters(in: .whitespacesAndNewlines)
            guard !rawPath.isEmpty else { continue }
            let path: String
            if let arrowRange = rawPath.range(of: " -> ") {
                path = String(rawPath[arrowRange.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines)
            } else {
                path = rawPath
            }
            guard !path.isEmpty else { continue }
            files.append(
                SBWorkspaceRepoFileState(
                    path: path,
                    indexStatus: indexStatus,
                    workTreeStatus: workTreeStatus
                )
            )
        }

        return SBWorkspaceRepoSnapshot(
            branchLabel: branchLabel,
            files: files,
            errorMessage: errorMessage
        )
    }
}

enum SBTaskDeliveryStatus: String, Codable, CaseIterable {
    case reviewPending = "review_pending"
    case ready
    case committed
    case delivered
}

struct SBTaskDeliveryRecord: Identifiable, Codable, Equatable {
    let runId: String
    var sessionId: String?
    var status: SBTaskDeliveryStatus
    var summaryText: String
    var commitMessage: String?
    var commitSummary: String?
    var updatedAt: Date

    var id: String { runId }
}

struct SBTaskDeliveryCheckpoint: Identifiable, Equatable {
    let id: String
    let label: String
    let isComplete: Bool
}

struct SBTaskDeliverySummary: Equatable {
    let status: SBTaskDeliveryStatus
    let title: String
    let subtitle: String
    let badgeText: String
    let summaryText: String
    let reviewStateText: String
    let repoStateText: String
    let commitMessage: String?
    let commitSummary: String?
    let checkpoints: [SBTaskDeliveryCheckpoint]

    static func derive(
        run: SBRun?,
        reviewSummary: SBRunCodeReviewSummary,
        repoSnapshot: SBWorkspaceRepoSnapshot,
        record: SBTaskDeliveryRecord?,
        assistantSummary: String?
    ) -> SBTaskDeliverySummary {
        let normalizedAssistantSummary = normalized(assistantSummary)
        let normalizedRecordSummary = normalized(record?.summaryText)
        let effectiveSummary = normalizedRecordSummary
            ?? normalizedAssistantSummary
            ?? normalized(run?.title)
            ?? "Capture the final task outcome before handing it off."

        let changeCount = reviewSummary.files.count
        let hasPendingWorkTreeChanges = repoSnapshot.unstagedCount > 0 || repoSnapshot.untrackedCount > 0
        let hasStagedChanges = repoSnapshot.stagedCount > 0
        let hasConflicts = repoSnapshot.conflictedCount > 0

        let effectiveStatus: SBTaskDeliveryStatus
        if let record {
            effectiveStatus = record.status
        } else if hasStagedChanges || (run?.status == .completed && !hasPendingWorkTreeChanges && !hasConflicts) {
            effectiveStatus = .ready
        } else {
            effectiveStatus = .reviewPending
        }

        let title: String
        let subtitle: String
        switch effectiveStatus {
        case .reviewPending:
            if run?.status == .running || run?.status == .queued {
                title = "Task is still running"
                subtitle = "Wait for execution to settle, then finalize the summary and reviewed edits."
            } else if hasConflicts {
                title = "Resolve repo conflicts before delivery"
                subtitle = "The workspace still has conflicted files, so this task is not ready to hand off."
            } else if hasPendingWorkTreeChanges {
                title = "Review and stage remaining edits"
                subtitle = "The task has local changes that still need review, staging, or cleanup."
            } else if changeCount > 0 {
                title = "Task edits need final review"
                subtitle = "The run produced code changes, but no final delivery record has been captured yet."
            } else {
                title = "Capture the task outcome"
                subtitle = "No delivery record is stored yet for this task."
            }
        case .ready:
            title = "Task ready for final delivery"
            subtitle = hasStagedChanges
                ? "Reviewed edits are staged and ready for commit or handoff."
                : "The task outcome is ready to be handed off."
        case .committed:
            title = "Commit recorded"
            subtitle = record?.commitSummary ?? "The task has a recorded commit and is ready for final delivery."
        case .delivered:
            title = "Task delivered"
            subtitle = record?.commitSummary ?? "Final summary and commit context are recorded for this task."
        }

        return SBTaskDeliverySummary(
            status: effectiveStatus,
            title: title,
            subtitle: subtitle,
            badgeText: badgeText(for: effectiveStatus),
            summaryText: effectiveSummary,
            reviewStateText: reviewStateText(
                changeCount: changeCount,
                hasConflicts: hasConflicts,
                hasPendingWorkTreeChanges: hasPendingWorkTreeChanges
            ),
            repoStateText: repoStateText(repoSnapshot),
            commitMessage: normalized(record?.commitMessage),
            commitSummary: normalized(record?.commitSummary),
            checkpoints: checkpoints(
                status: effectiveStatus,
                hasConflicts: hasConflicts,
                hasPendingWorkTreeChanges: hasPendingWorkTreeChanges
            )
        )
    }

    private static func reviewStateText(
        changeCount: Int,
        hasConflicts: Bool,
        hasPendingWorkTreeChanges: Bool
    ) -> String {
        if hasConflicts {
            return "\(changeCount) changed file(s) linked to this task. Conflicts still need resolution."
        }
        if changeCount == 0 {
            return "No changed files are linked to this task yet."
        }
        if hasPendingWorkTreeChanges {
            return "\(changeCount) changed file(s) linked to this task. Review and stage the remaining workspace edits."
        }
        return "\(changeCount) changed file(s) linked to this task."
    }

    private static func repoStateText(_ repoSnapshot: SBWorkspaceRepoSnapshot) -> String {
        if let errorMessage = normalized(repoSnapshot.errorMessage) {
            return errorMessage
        }

        let parts = [
            repoSnapshot.stagedCount > 0 ? "\(repoSnapshot.stagedCount) staged" : nil,
            repoSnapshot.unstagedCount > 0 ? "\(repoSnapshot.unstagedCount) unstaged" : nil,
            repoSnapshot.untrackedCount > 0 ? "\(repoSnapshot.untrackedCount) untracked" : nil,
            repoSnapshot.conflictedCount > 0 ? "\(repoSnapshot.conflictedCount) conflicted" : nil,
        ].compactMap { $0 }

        if parts.isEmpty {
            return repoSnapshot.branchLabel.map { "\($0) • working tree clean" } ?? "Working tree clean"
        }

        if let branchLabel = repoSnapshot.branchLabel, !branchLabel.isEmpty {
            return "\(branchLabel) • \(parts.joined(separator: " • "))"
        }
        return parts.joined(separator: " • ")
    }

    private static func checkpoints(
        status: SBTaskDeliveryStatus,
        hasConflicts: Bool,
        hasPendingWorkTreeChanges: Bool
    ) -> [SBTaskDeliveryCheckpoint] {
        [
            SBTaskDeliveryCheckpoint(
                id: "review",
                label: "Review task edits",
                isComplete: !hasConflicts && !hasPendingWorkTreeChanges
            ),
            SBTaskDeliveryCheckpoint(
                id: "commit",
                label: "Record commit",
                isComplete: status == .committed || status == .delivered
            ),
            SBTaskDeliveryCheckpoint(
                id: "deliver",
                label: "Deliver final task summary",
                isComplete: status == .delivered
            ),
        ]
    }

    private static func badgeText(for status: SBTaskDeliveryStatus) -> String {
        switch status {
        case .reviewPending:
            return "Review"
        case .ready:
            return "Ready"
        case .committed:
            return "Committed"
        case .delivered:
            return "Delivered"
        }
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBChatSupervisionSummary: Equatable {
    let title: String
    let subtitle: String
    let intentText: String
    let orchestrationText: String
    let verificationText: String
    let interventionText: String

    static func derive(
        sessionTitle: String?,
        run: SBRun?,
        pendingApprovalRequestId: String?,
        reviewSummary: SBRunCodeReviewSummary,
        deliverySummary: SBTaskDeliverySummary,
        resultRecord: SBTaskResultRecord?
    ) -> SBChatSupervisionSummary {
        let normalizedSessionTitle = normalized(sessionTitle)

        if let pendingApprovalRequestId, !pendingApprovalRequestId.isEmpty {
            return SBChatSupervisionSummary(
                title: "Approval required before execution continues",
                subtitle: "This thread is paused at a permission boundary. Review the next side effect before the agent proceeds.",
                intentText: normalizedSessionTitle ?? run?.title ?? "Clarify the task outcome before resuming execution.",
                orchestrationText: run?.title ?? "The active plan is waiting for human confirmation.",
                verificationText: "Check the approval preview, provenance, and affected systems before granting access.",
                interventionText: "High-stakes actions stay intentionally gated so the user remains cognitively responsible."
            )
        }

        if let run, run.status == .running || run.status == .queued {
            let verificationText: String
            if let resultRecord {
                verificationText = "Most recent receipt: \(resultRecord.changedFileCount) changed files and \(resultRecord.artifactPaths.count) exported artifact(s)."
            } else if reviewSummary.hasChanges {
                verificationText = "\(reviewSummary.files.count) changed file(s) are already visible for review while the run is still active."
            } else {
                verificationText = "Watch trace breadcrumbs and emerging artifacts to verify direction without reading every low-level event."
            }

            return SBChatSupervisionSummary(
                title: "Agent is executing the current plan",
                subtitle: "Use the orchestration layer to verify direction, approvals, and receipts instead of micromanaging each step.",
                intentText: normalizedSessionTitle ?? run.title,
                orchestrationText: "Current contract: \(run.title)",
                verificationText: verificationText,
                interventionText: "Interrupt, redirect, or tighten boundaries when intent changes or a plan looks unsafe."
            )
        }

        if let resultRecord {
            return SBChatSupervisionSummary(
                title: "Outcome is ready to inspect and hand off",
                subtitle: "The latest task already has a durable receipt. Verify the diff, summary, and published package before continuing.",
                intentText: normalizedSessionTitle ?? resultRecord.title,
                orchestrationText: deliverySummary.title,
                verificationText: "Published result v\(resultRecord.generation) preserves \(resultRecord.changedFileCount) changed files and \(resultRecord.artifactPaths.count) exported artifact(s).",
                interventionText: "Reopen or continue the lineage from this receipt instead of starting a new thread from scratch."
            )
        }

        return SBChatSupervisionSummary(
            title: "Clarify the outcome before execution",
            subtitle: "Good agentic chat starts with intent scaffolding, not a blank prompt. Define the outcome, constraints, and delegation boundary first.",
            intentText: normalizedSessionTitle ?? "No durable task goal is pinned yet.",
            orchestrationText: "The orchestration layer will stay quiet until a task, approval, or review surface needs attention.",
            verificationText: reviewSummary.hasChanges
                ? "\(reviewSummary.files.count) changed file(s) are already available to inspect."
                : "Verification becomes easier once the agent leaves a visible trail: trace breadcrumbs, diffs, or receipts.",
            interventionText: "Ask for clarifying questions first when the task is ambiguous or high stakes."
        )
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBChatWorkspaceGuide: Equatable {
    let focusTitle: String
    let focusDetail: String
    let nextTitle: String
    let nextDetail: String
    let recoveryTitle: String
    let recoveryDetail: String
    let emptyStateTitle: String
    let emptyStateDetail: String
    let composerHint: String

    static func derive(
        supervision: SBChatSupervisionSummary,
        pendingApprovalRequestId: String?,
        run: SBRun?,
        reviewSummary: SBRunCodeReviewSummary,
        resultRecord: SBTaskResultRecord?
    ) -> SBChatWorkspaceGuide {
        if let pendingApprovalRequestId, !pendingApprovalRequestId.isEmpty {
            return SBChatWorkspaceGuide(
                focusTitle: "Approval is blocking the next step",
                focusDetail: "Review the side effect before the agent continues.",
                nextTitle: "Open the approval preview",
                nextDetail: "Check the runnable command, affected systems, and intent match before granting access.",
                recoveryTitle: "If this looks wrong",
                recoveryDetail: "Pause here, tighten the task boundary, or redirect the plan before more work starts.",
                emptyStateTitle: "State the intended outcome",
                emptyStateDetail: "Keep the ask concrete so the next approval boundary is easy to evaluate.",
                composerHint: "Describe the result you want before approving more side effects."
            )
        }

        if let run, run.status == .running || run.status == .queued {
            return SBChatWorkspaceGuide(
                focusTitle: "The agent is already working",
                focusDetail: "Use this thread to verify direction, not to micromanage every step.",
                nextTitle: "Watch for receipts",
                nextDetail: supervision.verificationText,
                recoveryTitle: "Intervene only if the task changed",
                recoveryDetail: "Redirect, cancel, or tighten scope when the plan is off course or unsafe.",
                emptyStateTitle: "Keep the active task legible",
                emptyStateDetail: "New prompts should clarify or correct the current run, not start a second task casually.",
                composerHint: "Ask for a correction, constraint, or verification target while the run is active."
            )
        }

        if resultRecord != nil {
            return SBChatWorkspaceGuide(
                focusTitle: "A result is ready to review",
                focusDetail: "Inspect the diff, brief, and package before deciding whether to continue the lineage.",
                nextTitle: "Verify the handoff",
                nextDetail: supervision.verificationText,
                recoveryTitle: "Continue from the receipt",
                recoveryDetail: "Reopen or continue this delivered task instead of re-explaining the same work from scratch.",
                emptyStateTitle: "Review before you restart",
                emptyStateDetail: "A delivered result is already available. Start from that receipt if you want follow-up work.",
                composerHint: "Ask for a follow-up, correction, or continuation from the published result."
            )
        }

        let startDetail = reviewSummary.hasChanges
            ? "\(reviewSummary.files.count) changed file(s) are already visible, so define what should happen next before more execution."
            : "Describe the result, the constraints, and what the agent may or may not change."

        return SBChatWorkspaceGuide(
            focusTitle: "Start from the outcome",
            focusDetail: startDetail,
            nextTitle: "Let the agent clarify the missing pieces",
            nextDetail: "A good first turn is outcome, constraints, and delegation boundary. The agent should ask the smallest useful follow-up.",
            recoveryTitle: "Keep advanced controls secondary",
            recoveryDetail: "Runtime overrides, slash flows, and repo controls stay available, but they should not dominate the first screen.",
            emptyStateTitle: "Start with one concrete outcome",
            emptyStateDetail: "You do not need a perfect prompt. Name the result, the constraint, and the no-go boundary.",
            composerHint: "Outcome, constraints, and what the agent may run or edit."
        )
    }
}

struct SBChatWorkspacePresentation: Equatable {
    let statusText: String
    let statusDetail: String
    let shouldShowInspectorByDefault: Bool

    static func derive(
        pendingApprovalRequestId: String?,
        run: SBRun?,
        reviewSummary: SBRunCodeReviewSummary,
        resultRecord: SBTaskResultRecord?
    ) -> SBChatWorkspacePresentation {
        if let pendingApprovalRequestId, !pendingApprovalRequestId.isEmpty {
            return SBChatWorkspacePresentation(
                statusText: "Approval required",
                statusDetail: "The next step is blocked until you review the side effect.",
                shouldShowInspectorByDefault: true
            )
        }

        if let run, run.status == .running || run.status == .queued {
            return SBChatWorkspacePresentation(
                statusText: "Run in progress",
                statusDetail: "Keep the thread focused on course correction and verification while the agent works.",
                shouldShowInspectorByDefault: false
            )
        }

        if resultRecord != nil {
            return SBChatWorkspacePresentation(
                statusText: "Result ready",
                statusDetail: "The latest delivery already has a durable receipt you can inspect or continue from.",
                shouldShowInspectorByDefault: false
            )
        }

        if reviewSummary.hasChanges {
            return SBChatWorkspacePresentation(
                statusText: "Edits available",
                statusDetail: "Review the current diff before asking the agent to take another pass.",
                shouldShowInspectorByDefault: false
            )
        }

        return SBChatWorkspacePresentation(
            statusText: "Ready",
            statusDetail: "Start with one concrete outcome and keep the rest of the interface out of the way.",
            shouldShowInspectorByDefault: false
        )
    }
}

struct SBTaskResultRecord: Identifiable, Codable, Equatable {
    let runId: String
    var resultId: String
    var lineageId: String
    var generation: Int
    var parentResultId: String?
    var sessionId: String?
    var title: String
    var summaryText: String
    var commitMessage: String?
    var commitSummary: String?
    var deliveredAt: Date
    var changedFileCount: Int
    var changedPaths: [String]
    var triggerLabel: String? = nil
    var sourceEventID: String? = nil
    var sourceEventKind: String? = nil
    var sourceEventSummary: String? = nil
    var traceEventCount: Int = 0
    var toolCallCount: Int = 0
    var artifactDirectoryPath: String? = nil
    var artifactPaths: [String] = []
    var briefArtifactPath: String? = nil
    var manifestArtifactPath: String? = nil
    var lineageArtifactPath: String? = nil

    var id: String { resultId }

    init(
        runId: String,
        resultId: String = UUID().uuidString.lowercased(),
        lineageId: String? = nil,
        generation: Int = 1,
        parentResultId: String? = nil,
        sessionId: String?,
        title: String,
        summaryText: String,
        commitMessage: String?,
        commitSummary: String?,
        deliveredAt: Date,
        changedFileCount: Int,
        changedPaths: [String],
        triggerLabel: String? = nil,
        sourceEventID: String? = nil,
        sourceEventKind: String? = nil,
        sourceEventSummary: String? = nil,
        traceEventCount: Int = 0,
        toolCallCount: Int = 0,
        artifactDirectoryPath: String? = nil,
        artifactPaths: [String] = [],
        briefArtifactPath: String? = nil,
        manifestArtifactPath: String? = nil,
        lineageArtifactPath: String? = nil
    ) {
        self.runId = runId
        self.resultId = resultId
        self.lineageId = SBTaskResultRecord.normalized(lineageId) ?? SBTaskResultRecord.normalized(sessionId) ?? runId
        self.generation = max(1, generation)
        self.parentResultId = SBTaskResultRecord.normalized(parentResultId)
        self.sessionId = SBTaskResultRecord.normalized(sessionId)
        self.title = title
        self.summaryText = summaryText
        self.commitMessage = SBTaskResultRecord.normalized(commitMessage)
        self.commitSummary = SBTaskResultRecord.normalized(commitSummary)
        self.deliveredAt = deliveredAt
        self.changedFileCount = max(0, changedFileCount)
        self.changedPaths = changedPaths
        self.triggerLabel = SBTaskResultRecord.normalized(triggerLabel)
        self.sourceEventID = SBTaskResultRecord.normalized(sourceEventID)
        self.sourceEventKind = SBTaskResultRecord.normalized(sourceEventKind)
        self.sourceEventSummary = SBTaskResultRecord.normalized(sourceEventSummary)
        self.traceEventCount = max(0, traceEventCount)
        self.toolCallCount = max(0, toolCallCount)
        self.artifactDirectoryPath = SBTaskResultRecord.normalized(artifactDirectoryPath)
        self.artifactPaths = artifactPaths
        self.briefArtifactPath = SBTaskResultRecord.normalized(briefArtifactPath)
        self.manifestArtifactPath = SBTaskResultRecord.normalized(manifestArtifactPath)
        self.lineageArtifactPath = SBTaskResultRecord.normalized(lineageArtifactPath)
    }

    enum CodingKeys: String, CodingKey {
        case runId
        case resultId
        case lineageId
        case generation
        case parentResultId
        case sessionId
        case title
        case summaryText
        case commitMessage
        case commitSummary
        case deliveredAt
        case changedFileCount
        case changedPaths
        case triggerLabel
        case sourceEventID
        case sourceEventKind
        case sourceEventSummary
        case traceEventCount
        case toolCallCount
        case artifactDirectoryPath
        case artifactPaths
        case briefArtifactPath
        case manifestArtifactPath
        case lineageArtifactPath
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let runId = try container.decode(String.self, forKey: .runId)
        let sessionId = try container.decodeIfPresent(String.self, forKey: .sessionId)
        self.init(
            runId: runId,
            resultId: try container.decodeIfPresent(String.self, forKey: .resultId) ?? "result-\(runId)",
            lineageId: try container.decodeIfPresent(String.self, forKey: .lineageId),
            generation: try container.decodeIfPresent(Int.self, forKey: .generation) ?? 1,
            parentResultId: try container.decodeIfPresent(String.self, forKey: .parentResultId),
            sessionId: sessionId,
            title: try container.decode(String.self, forKey: .title),
            summaryText: try container.decode(String.self, forKey: .summaryText),
            commitMessage: try container.decodeIfPresent(String.self, forKey: .commitMessage),
            commitSummary: try container.decodeIfPresent(String.self, forKey: .commitSummary),
            deliveredAt: try container.decode(Date.self, forKey: .deliveredAt),
            changedFileCount: try container.decodeIfPresent(Int.self, forKey: .changedFileCount) ?? 0,
            changedPaths: try container.decodeIfPresent([String].self, forKey: .changedPaths) ?? [],
            triggerLabel: try container.decodeIfPresent(String.self, forKey: .triggerLabel),
            sourceEventID: try container.decodeIfPresent(String.self, forKey: .sourceEventID),
            sourceEventKind: try container.decodeIfPresent(String.self, forKey: .sourceEventKind),
            sourceEventSummary: try container.decodeIfPresent(String.self, forKey: .sourceEventSummary),
            traceEventCount: try container.decodeIfPresent(Int.self, forKey: .traceEventCount) ?? 0,
            toolCallCount: try container.decodeIfPresent(Int.self, forKey: .toolCallCount) ?? 0,
            artifactDirectoryPath: try container.decodeIfPresent(String.self, forKey: .artifactDirectoryPath),
            artifactPaths: try container.decodeIfPresent([String].self, forKey: .artifactPaths) ?? [],
            briefArtifactPath: try container.decodeIfPresent(String.self, forKey: .briefArtifactPath),
            manifestArtifactPath: try container.decodeIfPresent(String.self, forKey: .manifestArtifactPath),
            lineageArtifactPath: try container.decodeIfPresent(String.self, forKey: .lineageArtifactPath)
        )
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(runId, forKey: .runId)
        try container.encode(resultId, forKey: .resultId)
        try container.encode(lineageId, forKey: .lineageId)
        try container.encode(generation, forKey: .generation)
        try container.encodeIfPresent(parentResultId, forKey: .parentResultId)
        try container.encodeIfPresent(sessionId, forKey: .sessionId)
        try container.encode(title, forKey: .title)
        try container.encode(summaryText, forKey: .summaryText)
        try container.encodeIfPresent(commitMessage, forKey: .commitMessage)
        try container.encodeIfPresent(commitSummary, forKey: .commitSummary)
        try container.encode(deliveredAt, forKey: .deliveredAt)
        try container.encode(changedFileCount, forKey: .changedFileCount)
        try container.encode(changedPaths, forKey: .changedPaths)
        try container.encodeIfPresent(triggerLabel, forKey: .triggerLabel)
        try container.encodeIfPresent(sourceEventID, forKey: .sourceEventID)
        try container.encodeIfPresent(sourceEventKind, forKey: .sourceEventKind)
        try container.encodeIfPresent(sourceEventSummary, forKey: .sourceEventSummary)
        try container.encode(traceEventCount, forKey: .traceEventCount)
        try container.encode(toolCallCount, forKey: .toolCallCount)
        try container.encodeIfPresent(artifactDirectoryPath, forKey: .artifactDirectoryPath)
        try container.encode(artifactPaths, forKey: .artifactPaths)
        try container.encodeIfPresent(briefArtifactPath, forKey: .briefArtifactPath)
        try container.encodeIfPresent(manifestArtifactPath, forKey: .manifestArtifactPath)
        try container.encodeIfPresent(lineageArtifactPath, forKey: .lineageArtifactPath)
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBTaskResultBrief: Equatable {
    let title: String
    let markdown: String
    let artifactFileName: String
    let artifactPath: String?

    static func derive(
        record: SBTaskResultRecord,
        lineageSummary: SBTaskResultLineageSummary,
        deliveredDate: String? = nil
    ) -> SBTaskResultBrief {
        let deliveredText = deliveredDate ?? record.deliveredAt.formatted(date: .abbreviated, time: .shortened)
        var lines: [String] = []
        lines.append("# \(record.title)")
        lines.append("")
        lines.append(record.summaryText)
        lines.append("")
        lines.append("- Result: \(lineageSummary.historyLabel)")
        lines.append("- Delivered: \(deliveredText)")
        lines.append("- Run: \(record.runId)")
        if let sessionId = normalized(record.sessionId) {
            lines.append("- Session: \(sessionId)")
        }
        if let triggerLabel = normalized(record.triggerLabel) {
            lines.append("- Trigger: \(triggerLabel)")
        }
        if let commitMessage = normalized(record.commitMessage) {
            lines.append("- Commit: \(commitMessage)")
        }
        lines.append("- Review: \(record.changedFileCount) changed file\(record.changedFileCount == 1 ? "" : "s")")
        if record.traceEventCount > 0 || record.toolCallCount > 0 {
            lines.append("- Trace: \(record.traceEventCount) events, \(record.toolCallCount) tool calls")
        }
        if let sourceKind = normalized(record.sourceEventKind) {
            lines.append("- Source Kind: \(sourceKind)")
        }
        if let sourceSummary = normalized(record.sourceEventSummary) {
            lines.append("- Source Summary: \(sourceSummary)")
        }
        if let artifactDirectoryPath = normalized(record.artifactDirectoryPath) {
            lines.append("- Artifact Directory: \(artifactDirectoryPath)")
        }

        if !record.changedPaths.isEmpty {
            lines.append("")
            lines.append("## Changed Paths")
            lines.append(contentsOf: record.changedPaths.map { "- \($0)" })
        }

        if !record.artifactPaths.isEmpty {
            lines.append("")
            lines.append("## Artifacts")
            lines.append(contentsOf: record.artifactPaths.map { "- \($0)" })
        }

        return SBTaskResultBrief(
            title: record.title,
            markdown: lines.joined(separator: "\n"),
            artifactFileName: artifactFileName(generation: record.generation),
            artifactPath: normalized(record.briefArtifactPath)
        )
    }

    static func artifactFileName(generation: Int) -> String {
        "published-result-v\(max(1, generation)).md"
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBTaskResultArtifactManifest: Codable, Equatable {
    let title: String
    let runId: String
    let resultId: String
    let lineageId: String
    let generation: Int
    let historyLabel: String
    let sessionId: String?
    let deliveredAt: Date
    let summaryText: String
    let triggerLabel: String?
    let commitMessage: String?
    let commitSummary: String?
    let changedFileCount: Int
    let changedPaths: [String]
    let traceEventCount: Int
    let toolCallCount: Int
    let sourceEventID: String?
    let sourceEventKind: String?
    let sourceEventSummary: String?
    let artifactDirectoryPath: String?
    let artifactPaths: [String]
    let briefArtifactPath: String?
    let manifestArtifactPath: String?
    let lineageArtifactPath: String?

    static func derive(
        record: SBTaskResultRecord,
        lineageSummary: SBTaskResultLineageSummary
    ) -> SBTaskResultArtifactManifest {
        SBTaskResultArtifactManifest(
            title: record.title,
            runId: record.runId,
            resultId: record.resultId,
            lineageId: record.lineageId,
            generation: record.generation,
            historyLabel: lineageSummary.historyLabel,
            sessionId: normalized(record.sessionId),
            deliveredAt: record.deliveredAt,
            summaryText: record.summaryText,
            triggerLabel: normalized(record.triggerLabel),
            commitMessage: normalized(record.commitMessage),
            commitSummary: normalized(record.commitSummary),
            changedFileCount: record.changedFileCount,
            changedPaths: record.changedPaths,
            traceEventCount: record.traceEventCount,
            toolCallCount: record.toolCallCount,
            sourceEventID: normalized(record.sourceEventID),
            sourceEventKind: normalized(record.sourceEventKind),
            sourceEventSummary: normalized(record.sourceEventSummary),
            artifactDirectoryPath: normalized(record.artifactDirectoryPath),
            artifactPaths: record.artifactPaths,
            briefArtifactPath: normalized(record.briefArtifactPath),
            manifestArtifactPath: normalized(record.manifestArtifactPath),
            lineageArtifactPath: normalized(record.lineageArtifactPath)
        )
    }

    static func artifactFileName(generation: Int) -> String {
        "published-result-v\(max(1, generation)).json"
    }

    func jsonText() -> String? {
        guard let data = try? JSONEncoder.secondBrainEncoder().encode(self) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBTaskResultLineageArtifactManifest: Codable, Equatable {
    struct ResultEntry: Codable, Equatable, Identifiable {
        let resultId: String
        let generation: Int
        let runId: String
        let sessionId: String?
        let title: String
        let summaryText: String
        let deliveredAt: Date
        let changedFileCount: Int
        let traceEventCount: Int
        let toolCallCount: Int
        let triggerLabel: String?
        let sourceEventKind: String?
        let sourceEventSummary: String?
        let briefArtifactPath: String?
        let manifestArtifactPath: String?

        var id: String { resultId }
    }

    let lineageId: String
    let sessionId: String?
    let selectedResultId: String
    let latestResultId: String
    let latestGeneration: Int
    let historyLabel: String
    let artifactDirectoryPath: String?
    let lineageArtifactPath: String?
    let results: [ResultEntry]

    static func derive(
        lineage: [SBTaskResultRecord],
        selectedResultId: String?
    ) -> SBTaskResultLineageArtifactManifest? {
        let ordered = lineage.sorted(by: SBTaskResultLineageArtifactManifest.compareRecords)
        guard let latest = ordered.first else { return nil }
        let selected = ordered.first(where: { $0.resultId == selectedResultId }) ?? latest
        let summary = SBTaskResultLineageSummary.derive(from: ordered, selectedResultId: selected.resultId)

        return SBTaskResultLineageArtifactManifest(
            lineageId: latest.lineageId,
            sessionId: normalized(latest.sessionId),
            selectedResultId: selected.resultId,
            latestResultId: latest.resultId,
            latestGeneration: latest.generation,
            historyLabel: summary.historyLabel,
            artifactDirectoryPath: normalized(latest.artifactDirectoryPath),
            lineageArtifactPath: normalized(selected.lineageArtifactPath) ?? normalized(latest.lineageArtifactPath),
            results: ordered.map {
                ResultEntry(
                    resultId: $0.resultId,
                    generation: $0.generation,
                    runId: $0.runId,
                    sessionId: normalized($0.sessionId),
                    title: $0.title,
                    summaryText: $0.summaryText,
                    deliveredAt: $0.deliveredAt,
                    changedFileCount: $0.changedFileCount,
                    traceEventCount: $0.traceEventCount,
                    toolCallCount: $0.toolCallCount,
                    triggerLabel: normalized($0.triggerLabel),
                    sourceEventKind: normalized($0.sourceEventKind),
                    sourceEventSummary: normalized($0.sourceEventSummary),
                    briefArtifactPath: normalized($0.briefArtifactPath),
                    manifestArtifactPath: normalized($0.manifestArtifactPath)
                )
            }
        )
    }

    static func artifactFileName() -> String {
        "published-result-lineage.json"
    }

    func jsonText() -> String? {
        guard let data = try? JSONEncoder.secondBrainEncoder().encode(self) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private static func compareRecords(_ lhs: SBTaskResultRecord, _ rhs: SBTaskResultRecord) -> Bool {
        if lhs.deliveredAt == rhs.deliveredAt {
            if lhs.generation == rhs.generation {
                return lhs.resultId > rhs.resultId
            }
            return lhs.generation > rhs.generation
        }
        return lhs.deliveredAt > rhs.deliveredAt
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBTaskResultPackageAsset: Identifiable, Equatable {
    enum Kind: String, Equatable {
        case artifactDirectory
        case brief
        case manifest
        case lineageManifest
    }

    let kind: Kind
    let title: String
    let path: String?
    let previewText: String?
    let detailText: String?

    var id: String {
        "\(kind.rawValue):\(path ?? title)"
    }
}

struct SBTaskResultPackageSummary: Equatable {
    let versionLabel: String
    let deliveredLabel: String
    let traceLabel: String
    let sourceKindLabel: String?
    let sourceSummary: String?
    let changedFileCount: Int
    let artifactCount: Int
    let assets: [SBTaskResultPackageAsset]

    static func derive(
        record: SBTaskResultRecord,
        lineageSummary: SBTaskResultLineageSummary,
        brief: SBTaskResultBrief?,
        manifest: SBTaskResultArtifactManifest?,
        lineageManifest: SBTaskResultLineageArtifactManifest?
    ) -> SBTaskResultPackageSummary {
        var assets: [SBTaskResultPackageAsset] = []

        if let artifactDirectoryPath = normalized(record.artifactDirectoryPath) {
            assets.append(
                SBTaskResultPackageAsset(
                    kind: .artifactDirectory,
                    title: "Artifacts",
                    path: artifactDirectoryPath,
                    previewText: nil,
                    detailText: "\(record.artifactPaths.count) paths"
                )
            )
        }

        if let brief {
            assets.append(
                SBTaskResultPackageAsset(
                    kind: .brief,
                    title: "Brief",
                    path: normalized(brief.artifactPath),
                    previewText: brief.markdown,
                    detailText: brief.artifactFileName
                )
            )
        }

        if let manifest {
            assets.append(
                SBTaskResultPackageAsset(
                    kind: .manifest,
                    title: "Manifest",
                    path: normalized(manifest.manifestArtifactPath),
                    previewText: manifest.jsonText(),
                    detailText: SBTaskResultArtifactManifest.artifactFileName(generation: record.generation)
                )
            )
        }

        if let lineageManifest {
            assets.append(
                SBTaskResultPackageAsset(
                    kind: .lineageManifest,
                    title: "Lineage Manifest",
                    path: normalized(lineageManifest.lineageArtifactPath),
                    previewText: lineageManifest.jsonText(),
                    detailText: SBTaskResultLineageArtifactManifest.artifactFileName()
                )
            )
        }

        return SBTaskResultPackageSummary(
            versionLabel: lineageSummary.historyLabel,
            deliveredLabel: record.deliveredAt.formatted(date: .abbreviated, time: .shortened),
            traceLabel: "\(record.traceEventCount) events • \(record.toolCallCount) tools",
            sourceKindLabel: normalized(record.sourceEventKind)?.replacingOccurrences(of: "_", with: " ").capitalized,
            sourceSummary: normalized(record.sourceEventSummary),
            changedFileCount: record.changedFileCount,
            artifactCount: record.artifactPaths.count,
            assets: assets
        )
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBTaskResultProvenanceSnapshot: Equatable {
    let sourceEventID: String?
    let sourceEventKind: String?
    let sourceEventSummary: String?
    let traceEventCount: Int
    let toolCallCount: Int
    let artifactDirectoryPath: String
    let artifactPaths: [String]

    static func derive(
        run: SBRun,
        events: [SBTraceEvent],
        reviewSummary: SBRunCodeReviewSummary,
        workspacePath: String
    ) -> SBTaskResultProvenanceSnapshot {
        let sourceEvent = events.first(where: { $0.id == reviewSummary.sourceEventID })
        let normalizedWorkspace = workspacePath.trimmingCharacters(in: .whitespacesAndNewlines)
        let artifactDirectoryPath: String
        if normalizedWorkspace.isEmpty {
            artifactDirectoryPath = "brain/state/runs/\(run.id)"
        } else {
            artifactDirectoryPath = URL(fileURLWithPath: normalizedWorkspace)
                .appendingPathComponent("brain/state/runs/\(run.id)")
                .standardizedFileURL
                .path
        }

        var orderedPaths: [String] = []
        var seenPaths = Set<String>()

        func append(_ path: String) {
            let normalized = SBRunTracePayloadInspector.normalizePath(path)
            guard !normalized.isEmpty, seenPaths.insert(normalized).inserted else { return }
            orderedPaths.append(normalized)
        }

        reviewSummary.files.forEach { append($0.path) }
        for event in events {
            let inspection = SBRunTracePayloadInspector.inspect(payloadJson: event.payloadJson)
            inspection.paths.forEach(append)
        }

        return SBTaskResultProvenanceSnapshot(
            sourceEventID: sourceEvent?.id ?? reviewSummary.sourceEventID,
            sourceEventKind: sourceEvent?.kind,
            sourceEventSummary: sourceEvent?.summary ?? reviewSummary.sourceEventSummary,
            traceEventCount: events.count,
            toolCallCount: events.filter { $0.kind == "tool_call" }.count,
            artifactDirectoryPath: artifactDirectoryPath,
            artifactPaths: orderedPaths
        )
    }
}

struct SBTaskResultWorkspaceSummary: Equatable {
    let totalCount: Int
    let lineageCount: Int
    let deliveredTodayCount: Int
    let committedCount: Int
    let latestTitle: String?

    static func derive(from results: [SBTaskResultRecord], now: Date = Date()) -> SBTaskResultWorkspaceSummary {
        let calendar = Calendar.current
        return SBTaskResultWorkspaceSummary(
            totalCount: results.count,
            lineageCount: Set(results.map(\.lineageId)).count,
            deliveredTodayCount: results.filter { calendar.isDate($0.deliveredAt, inSameDayAs: now) }.count,
            committedCount: results.filter { normalized($0.commitMessage) != nil }.count,
            latestTitle: results.sorted(by: { $0.deliveredAt > $1.deliveredAt }).first?.title
        )
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBTaskResultLineageSummary: Equatable {
    let selectedResultId: String?
    let latestResultId: String?
    let previousResultId: String?
    let totalCount: Int
    let selectedGeneration: Int
    let latestGeneration: Int

    var hasMultipleGenerations: Bool {
        totalCount > 1
    }

    var versionLabel: String {
        "v\(selectedGeneration)"
    }

    var historyLabel: String {
        hasMultipleGenerations ? "v\(selectedGeneration) of \(latestGeneration)" : "v\(selectedGeneration)"
    }

    static func derive(from lineage: [SBTaskResultRecord], selectedResultId: String? = nil) -> SBTaskResultLineageSummary {
        let ordered = lineage.sorted(by: {
            if $0.generation == $1.generation {
                return $0.deliveredAt > $1.deliveredAt
            }
            return $0.generation > $1.generation
        })
        let selected = ordered.first(where: { $0.resultId == selectedResultId }) ?? ordered.first
        let previous = ordered.drop(while: { $0.resultId != selected?.resultId }).dropFirst().first
        return SBTaskResultLineageSummary(
            selectedResultId: selected?.resultId,
            latestResultId: ordered.first?.resultId,
            previousResultId: previous?.resultId,
            totalCount: ordered.count,
            selectedGeneration: selected?.generation ?? 1,
            latestGeneration: ordered.first?.generation ?? 1
        )
    }
}

private enum SBRunTracePayloadInspector {
    private static let pathKeys: Set<String> = [
        "path",
        "file",
        "file_path",
        "filepath",
        "target_path",
        "relative_path",
        "source_path",
    ]

    private static let pathCollectionKeys: Set<String> = [
        "files",
        "paths",
        "artifacts",
        "changed_files",
        "edited_files",
        "output_files",
        "touched_files",
    ]

    private static let diffKeys: Set<String> = [
        "diff",
        "patch",
        "diff_text",
        "patch_text",
    ]

    struct InspectionResult {
        var paths: [String]
        var diffs: [String]
    }

    struct DiffChunk {
        let path: String
        let text: String
    }

    static func inspect(payloadJson: String?) -> InspectionResult {
        guard let payloadJson else { return InspectionResult(paths: [], diffs: []) }
        let trimmed = payloadJson.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return InspectionResult(paths: [], diffs: []) }

        var paths: [String] = []
        var diffs: [String] = []
        var seenPaths = Set<String>()
        var seenDiffs = Set<String>()

        func appendPath(_ value: String) {
            let normalized = normalizePath(value)
            guard !normalized.isEmpty, seenPaths.insert(normalized).inserted else { return }
            paths.append(normalized)
        }

        func appendDiff(_ value: String) {
            let normalized = value.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !normalized.isEmpty, seenDiffs.insert(normalized).inserted else { return }
            diffs.append(normalized)
            for chunk in diffChunks(from: normalized) {
                appendPath(chunk.path)
            }
        }

        func collectPaths(from value: Any) {
            switch value {
            case let string as String:
                if looksLikeFilePath(string) {
                    appendPath(string)
                }
            case let array as [Any]:
                array.forEach { collectPaths(from: $0) }
            case let dictionary as [String: Any]:
                dictionary.values.forEach { collectPaths(from: $0) }
            default:
                break
            }
        }

        func collectDiffs(from value: Any) {
            switch value {
            case let string as String:
                if looksLikeDiff(string) {
                    appendDiff(string)
                }
            case let array as [Any]:
                array.forEach { collectDiffs(from: $0) }
            case let dictionary as [String: Any]:
                dictionary.values.forEach { collectDiffs(from: $0) }
            default:
                break
            }
        }

        func walk(_ value: Any, key: String?) {
            switch value {
            case let dictionary as [String: Any]:
                for (nestedKey, nestedValue) in dictionary {
                    let lowerKey = nestedKey.lowercased()
                    if pathKeys.contains(lowerKey) || pathCollectionKeys.contains(lowerKey) {
                        collectPaths(from: nestedValue)
                    }
                    if diffKeys.contains(lowerKey) {
                        collectDiffs(from: nestedValue)
                    }
                    walk(nestedValue, key: lowerKey)
                }
            case let array as [Any]:
                array.forEach { walk($0, key: key) }
            case let string as String:
                if let key, (pathKeys.contains(key) || pathCollectionKeys.contains(key)), looksLikeFilePath(string) {
                    appendPath(string)
                }
                if let key, diffKeys.contains(key), looksLikeDiff(string) {
                    appendDiff(string)
                }
            default:
                break
            }
        }

        if let data = trimmed.data(using: .utf8),
           let json = try? JSONSerialization.jsonObject(with: data)
        {
            walk(json, key: nil)
        } else {
            if looksLikeDiff(trimmed) {
                appendDiff(trimmed)
            } else if looksLikeFilePath(trimmed) {
                appendPath(trimmed)
            }
        }

        return InspectionResult(paths: paths, diffs: diffs)
    }

    static func diffChunks(from text: String) -> [DiffChunk] {
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        var chunks: [DiffChunk] = []
        var currentPath: String?
        var currentLines: [String] = []

        func flush() {
            guard let activePath = currentPath else { return }
            let joined = currentLines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !joined.isEmpty else {
                currentLines = []
                currentPath = nil
                return
            }
            chunks.append(DiffChunk(path: activePath, text: joined))
            currentLines = []
            currentPath = nil
        }

        for line in lines {
            if let path = diffHeaderPath(from: line) {
                flush()
                currentPath = normalizePath(path)
                currentLines = [line]
                continue
            }

            if currentPath != nil {
                currentLines.append(line)
            }
        }

        flush()

        if chunks.isEmpty {
            let fallbackPaths = extractPathsFromPatchText(text)
            return fallbackPaths.map { DiffChunk(path: $0, text: text) }
        }

        return chunks
    }

    static func normalizePath(_ value: String) -> String {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
        if trimmed.hasPrefix("a/") || trimmed.hasPrefix("b/") {
            return String(trimmed.dropFirst(2))
        }
        return trimmed
    }

    private static func looksLikeFilePath(_ value: String) -> Bool {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !trimmed.contains("\n"), trimmed.count < 512 else { return false }
        if trimmed.hasPrefix("/") || trimmed.hasPrefix("./") || trimmed.hasPrefix("../") {
            return true
        }
        if trimmed.contains("/") {
            return true
        }
        return trimmed.range(of: #"[A-Za-z0-9._-]+\.[A-Za-z0-9._-]+"#, options: .regularExpression) != nil
    }

    private static func looksLikeDiff(_ value: String) -> Bool {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        return trimmed.contains("diff --git ")
            || trimmed.contains("\n@@")
            || trimmed.hasPrefix("@@")
            || trimmed.contains("*** Begin Patch")
            || trimmed.contains("*** Update File:")
            || trimmed.contains("\n--- ")
    }

    private static func diffHeaderPath(from line: String) -> String? {
        if line.hasPrefix("*** Update File: ") {
            return String(line.dropFirst("*** Update File: ".count))
        }
        if line.hasPrefix("*** Add File: ") {
            return String(line.dropFirst("*** Add File: ".count))
        }
        if line.hasPrefix("*** Delete File: ") {
            return String(line.dropFirst("*** Delete File: ".count))
        }
        if line.hasPrefix("*** Move to: ") {
            return String(line.dropFirst("*** Move to: ".count))
        }
        if line.hasPrefix("diff --git ") {
            let parts = line.split(separator: " ")
            if parts.count >= 4 {
                return String(parts[3])
            }
            if parts.count >= 3 {
                return String(parts[2])
            }
        }
        if line.hasPrefix("+++ b/") {
            return String(line.dropFirst("+++ b/".count))
        }
        if line.hasPrefix("--- a/") {
            return String(line.dropFirst("--- a/".count))
        }
        return nil
    }

    private static func extractPathsFromPatchText(_ text: String) -> [String] {
        var paths: [String] = []
        var seen = Set<String>()
        for line in text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init) {
            guard let path = diffHeaderPath(from: line) else { continue }
            let normalized = normalizePath(path)
            guard !normalized.isEmpty, seen.insert(normalized).inserted else { continue }
            paths.append(normalized)
        }
        return paths
    }
}

struct SBApproval: Identifiable, Codable, Equatable {
    let id: String
    var title: String
    var riskLevel: SBRiskLevel
    var createdAt: Date
    var previewText: String
    var previewTitle: String? = nil
    var diffText: String?
    var status: SBApprovalStatus
    var command: String? = nil
    var effect: String? = nil
    var reason: String? = nil
    var sourceLabel: String? = nil
    var displayText: String? = nil
    var pattern: String? = nil
    var workingDirectory: String? = nil
    var chatMessage: String? = nil
    var chatProvider: String? = nil
    var chatModel: String? = nil
    var goal: String? = nil
    var backgroundSessionId: String? = nil
    var toolId: String? = nil
    var persistRuleSupported: Bool = false
    var ruleScopeOptions: [SBApprovalScopeOption] = []
    var defaultRuleScope: String? = nil
    var rawPayloadJSON: String? = nil
}

struct SBApprovalScopeOption: Codable, Equatable, Hashable, Identifiable {
    var id: String { value }
    let value: String
    let label: String
    let description: String
}

struct SBFlag: Identifiable, Codable, Equatable {
    var id: String { "\(isPositional ? "arg" : "flag"):\(name)" }
    var name: String
    var cliToken: String? = nil
    var isPositional: Bool = false
    var type: SBFlagValueType
    var defaultValue: String?
    var help: String
    var required: Bool?
    var enumValues: [String]?
    var allowsMultiple: Bool? = nil

    init(
        name: String,
        cliToken: String? = nil,
        isPositional: Bool = false,
        type: SBFlagValueType,
        defaultValue: String?,
        help: String,
        required: Bool?,
        enumValues: [String]?,
        allowsMultiple: Bool? = nil
    ) {
        self.name = name
        self.cliToken = cliToken
        self.isPositional = isPositional
        self.type = type
        self.defaultValue = defaultValue
        self.help = help
        self.required = required
        self.enumValues = enumValues
        self.allowsMultiple = allowsMultiple
    }

    enum CodingKeys: String, CodingKey {
        case name
        case cliToken
        case isPositional
        case type
        case defaultValue
        case help
        case required
        case enumValues
        case allowsMultiple
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        name = try container.decode(String.self, forKey: .name)
        cliToken = try container.decodeIfPresent(String.self, forKey: .cliToken)
        isPositional = try container.decodeIfPresent(Bool.self, forKey: .isPositional) ?? false
        type = try container.decode(SBFlagValueType.self, forKey: .type)
        defaultValue = try container.decodeIfPresent(String.self, forKey: .defaultValue)
        help = try container.decode(String.self, forKey: .help)
        required = try container.decodeIfPresent(Bool.self, forKey: .required)
        enumValues = try container.decodeIfPresent([String].self, forKey: .enumValues)
        allowsMultiple = try container.decodeIfPresent(Bool.self, forKey: .allowsMultiple)
    }
}

struct SBCommand: Identifiable, Codable, Equatable {
    var id: String { path.joined(separator: " ") }
    var path: [String]
    var title: String
    var description: String
    var flags: [SBFlag]
    var riskLevel: SBRiskLevel
}

struct SBAutomation: Identifiable, Codable, Equatable {
    let id: String
    var name: String
    var commandTitle: String
    var scheduleText: String
    var isEnabled: Bool
    var nextRunAt: Date?
    var integrationType: String? = nil
    var source: String? = nil
    var latestRunStatus: String? = nil
    var lastSuccessAt: Date? = nil
    var lastError: String? = nil
    var recentFailureCount: Int? = nil
    var runCount: Int? = nil
}

struct SBAutomationRun: Identifiable, Codable, Equatable {
    let id: String
    var automationId: String
    var trigger: String
    var status: String
    var startedAt: Date
    var endedAt: Date?
    var statsJson: String?
    var errorText: String?
}

struct SBIntegration: Identifiable, Codable, Equatable {
    let id: String
    var name: String
    var integrationType: String
    var status: String
    var source: String
    var due: Bool
    var updatedAt: Date?
    var lastSuccessAt: Date?
    var lastError: String?
    var latestRunStatus: String?
    var recentFailureCount: Int
    var runCount: Int
}

struct SBIntegrationRun: Identifiable, Codable, Equatable {
    let id: String
    var integrationId: String
    var trigger: String
    var status: String
    var startedAt: Date
    var endedAt: Date?
    var statsJson: String?
    var errorText: String?
}

enum SBMemoryEntryKind: String, Codable, CaseIterable {
    case working
    case episode
    case episodicEvent
    case longTerm
}

struct SBMemoryEntry: Identifiable, Codable, Equatable {
    let id: String
    var title: String
    var detail: String
    var kind: SBMemoryEntryKind
    var createdAt: Date?
    var updatedAt: Date?
    var status: String?
    var metadataSummary: String?
}

struct SBMemorySnapshot: Codable, Equatable {
    var workingMemory: [SBMemoryEntry]
    var episodes: [SBMemoryEntry]
    var episodicEvents: [SBMemoryEntry]
    var longTerm: [SBMemoryEntry]

    static let empty = SBMemorySnapshot(
        workingMemory: [],
        episodes: [],
        episodicEvents: [],
        longTerm: []
    )
}

struct SBCommandRunResult: Codable, Equatable {
    var command: String
    var output: String
    var exitCode: Int
    var startedAt: Date
    var durationMs: Int
}

struct SBModelCatalog: Codable, Equatable {
    var provider: String
    var source: String?
    var models: [String]
    var warning: String?
}

struct SBServiceVersionInfo: Codable, Equatable {
    var service: String
    var schemaVersion: String?
    var rootCommand: String?
    var stateDir: String?
}

struct SBServiceDiagnostics: Equatable {
    var modeLabel: String
    var daemonReachable: Bool
    var serviceName: String?
    var localSchemaVersion: String?
    var daemonSchemaVersion: String?
    var localRootCommand: String?
    var daemonRootCommand: String?
    var localCommandCount: Int?
    var daemonCommandCount: Int?
    var schemaSource: String
    var fallbackReason: String?
    var warningMessage: String?
    var errorMessage: String?

    static func mock(local: (schemaVersion: String?, rootCommand: String?, commandCount: Int?)?) -> SBServiceDiagnostics {
        SBServiceDiagnostics(
            modeLabel: "MOCK",
            daemonReachable: false,
            serviceName: nil,
            localSchemaVersion: local?.schemaVersion,
            daemonSchemaVersion: nil,
            localRootCommand: local?.rootCommand,
            daemonRootCommand: nil,
            localCommandCount: local?.commandCount,
            daemonCommandCount: nil,
            schemaSource: "local",
            fallbackReason: "MOCK mode uses local preview data and local schema metadata.",
            warningMessage: nil,
            errorMessage: nil
        )
    }
}

struct SBServiceDiagnosticsAction: Identifiable, Equatable {
    enum Kind: Equatable {
        case openSettings
        case checkDaemon
        case startDaemon
        case openCommand
    }

    var id: String {
        switch kind {
        case .openSettings:
            return "open_settings"
        case .checkDaemon:
            return "check_daemon"
        case .startDaemon:
            return "start_daemon"
        case .openCommand:
            return "open_command:\(rawCommand ?? expectedPath ?? title)"
        }
    }

    let kind: Kind
    let title: String
    let subtitle: String
    let rawCommand: String?
    let expectedPath: String?

    static func derive(from diagnostics: SBServiceDiagnostics, availableCommands: [SBCommand]) -> [SBServiceDiagnosticsAction] {
        let commandPaths = Set(availableCommands.map { $0.path.joined(separator: " ") })
        let warning = diagnostics.warningMessage ?? ""
        let authFailure = Self.isAuthFailure(diagnostics.errorMessage)
        let schemaFallback = diagnostics.schemaSource != "daemon"
        let hasSchemaDrift = warning.contains("Schema version mismatch")
            || warning.contains("Root command mismatch")
            || warning.contains("CLI schema drift detected")
        var actions: [SBServiceDiagnosticsAction] = []

        if !diagnostics.daemonReachable {
            if !authFailure, commandPaths.contains("sb serve") {
                actions.append(
                    SBServiceDiagnosticsAction(
                        kind: .startDaemon,
                        title: "Start Daemon",
                        subtitle: "Launch `sb serve` for LIVE mode connectivity",
                        rawCommand: "sb serve",
                        expectedPath: "sb serve"
                    )
                )
            }
            actions.append(
                SBServiceDiagnosticsAction(
                    kind: .openSettings,
                    title: "Open Settings",
                    subtitle: authFailure
                        ? "Reload the serve token from local auth state"
                        : "Review daemon URL, token, and local auth state",
                    rawCommand: nil,
                    expectedPath: nil
                )
            )
        } else if schemaFallback || hasSchemaDrift {
            actions.append(
                SBServiceDiagnosticsAction(
                    kind: .checkDaemon,
                    title: "Retry Diagnostics",
                    subtitle: "Probe `/health`, `/version`, and current schema state again",
                    rawCommand: nil,
                    expectedPath: nil
                )
            )
        }

        if commandPaths.contains("sb ui-schema") {
            if hasSchemaDrift {
                actions.append(
                    SBServiceDiagnosticsAction(
                        kind: .openCommand,
                        title: "Regenerate Local Schema",
                        subtitle: "Rewrite the committed CLI schema snapshot from the current repo",
                        rawCommand: "sb ui-schema --write-default",
                        expectedPath: "sb ui-schema"
                    )
                )
            }

            if schemaFallback || hasSchemaDrift {
                actions.append(
                    SBServiceDiagnosticsAction(
                        kind: .openCommand,
                        title: "Inspect Schema Drift",
                        subtitle: "Check local CLI schema status before falling back again",
                        rawCommand: "sb ui-schema --check",
                        expectedPath: "sb ui-schema"
                    )
                )
            }
        }

        var seen = Set<String>()
        return actions.filter { action in
            seen.insert(action.id).inserted
        }
    }

    static func isAuthFailure(_ message: String?) -> Bool {
        let value = message?.lowercased() ?? ""
        return value.contains("401") || value.contains("unauthorized") || value.contains("auth")
    }
}

struct SBServiceDiagnosticsSummary: Equatable {
    enum Tone: Equatable {
        case info
        case warning
        case success
    }

    let title: String
    let subtitle: String
    let detail: String?
    let tone: Tone

    static func derive(mode: SBUIMode, diagnostics: SBServiceDiagnostics) -> SBServiceDiagnosticsSummary {
        let detail = [
            diagnostics.warningMessage,
            diagnostics.errorMessage,
            diagnostics.fallbackReason,
        ]
        .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
        .first(where: { !$0.isEmpty })

        switch mode {
        case .mock:
            return SBServiceDiagnosticsSummary(
                title: "MOCK mode is active",
                subtitle: "Preview data and local CLI schema metadata are in use.",
                detail: detail,
                tone: .info
            )
        case .live:
            if !diagnostics.daemonReachable {
                if SBServiceDiagnosticsAction.isAuthFailure(diagnostics.errorMessage) {
                    return SBServiceDiagnosticsSummary(
                        title: "LIVE daemon auth failed",
                        subtitle: "Reload the serve token from local auth state before using daemon-backed controls.",
                        detail: detail,
                        tone: .warning
                    )
                }
                return SBServiceDiagnosticsSummary(
                    title: "LIVE mode is degraded",
                    subtitle: "The daemon is unreachable or the app is relying on local fallback paths.",
                    detail: detail,
                    tone: .warning
                )
            }
            if let warning = diagnostics.warningMessage, !warning.isEmpty {
                return SBServiceDiagnosticsSummary(
                    title: "Schema drift needs attention",
                    subtitle: "The daemon is reachable, but local and daemon command metadata do not match.",
                    detail: warning,
                    tone: .warning
                )
            }
            if diagnostics.schemaSource != "daemon" {
                return SBServiceDiagnosticsSummary(
                    title: "CLI schema fallback is active",
                    subtitle: "The app is using local schema metadata instead of the daemon schema.",
                    detail: detail,
                    tone: .warning
                )
            }
            return SBServiceDiagnosticsSummary(
                title: "LIVE mode is healthy",
                subtitle: "Daemon connectivity and CLI schema look aligned.",
                detail: detail,
                tone: .success
            )
        }
    }
}

struct SBTerminalWorkspaceGuide: Equatable {
    let startTitle: String
    let startDetail: String
    let libraryDetail: String
    let recoveryTitle: String
    let recoveryDetail: String
    let outputDetail: String

    static func derive(
        diagnosticsSummary: SBServiceDiagnosticsSummary,
        pendingApprovalRequestId: String?,
        isRunning: Bool,
        workflowCount: Int,
        presetCount: Int
    ) -> SBTerminalWorkspaceGuide {
        if let pendingApprovalRequestId, !pendingApprovalRequestId.isEmpty {
            return SBTerminalWorkspaceGuide(
                startTitle: "Execution is paused at an approval boundary",
                startDetail: "Resolve the pending approval before drafting more side-effecting work.",
                libraryDetail: "Use the library only if you need to inspect or adjust the exact command behind the blocked request.",
                recoveryTitle: "Approval recovery is the priority",
                recoveryDetail: "Open the approval, inspect the runnable command, or approve and re-run from the recovery rail.",
                outputDetail: "Console output is secondary while the request is waiting for approval \(pendingApprovalRequestId)."
            )
        }

        if isRunning {
            return SBTerminalWorkspaceGuide(
                startTitle: "A command is already in flight",
                startDetail: "Use Terminal to supervise the active run, not to queue up extra work casually.",
                libraryDetail: "Reach for the library only when you need a deliberate correction or follow-up command.",
                recoveryTitle: "Runtime visibility matters more than new input",
                recoveryDetail: "Diagnostics and console history should stay easy to reach while a command is running.",
                outputDetail: "Stay on the console while the command streams output and approval boundaries."
            )
        }

        if diagnosticsSummary.tone == .warning {
            return SBTerminalWorkspaceGuide(
                startTitle: "Start with a safe command or workflow",
                startDetail: "The runtime is degraded, so prefer read-only inspection before high-risk execution.",
                libraryDetail: "Use the library when you know the exact CLI surface you want to inspect.",
                recoveryTitle: diagnosticsSummary.title,
                recoveryDetail: diagnosticsSummary.subtitle,
                outputDetail: "Recovery details belong in the recovery rail; keep the console focused on actual command output."
            )
        }

        return SBTerminalWorkspaceGuide(
            startTitle: "Start from a workflow, preset, or capability",
            startDetail: workflowCount > 0
                ? "Use a recognized workflow or preset instead of composing every command from scratch."
                : "Choose a command path, then tighten flags only when the goal is clear.",
            libraryDetail: "Drop into the full library only when you need precise CLI control beyond the suggested starts.",
            recoveryTitle: "Recovery is available but secondary",
            recoveryDetail: presetCount > 0
                ? "You already have reusable presets. Diagnostics and approvals only need attention when execution drifts."
                : "Diagnostics, approvals, and runtime detail stay available without dominating the default view.",
            outputDetail: "The console should stay quiet until a real command runs."
        )
    }
}

enum SBWorkflowKind: String, Codable, CaseIterable {
    case travel
    case memory
    case automations
    case integrations
    case operations
    case research
    case kernel
    case skills
    case agentic
    case superpowers
    case meeting
    case briefing
    case growth
}

struct SBWorkflowShortcut: Identifiable, Codable, Equatable, Hashable {
    let id: String
    let kind: SBWorkflowKind
    let title: String
    let subtitle: String
    let command: String
    let expectedCommandPath: String
    let approvalRisk: SBRiskLevel
    let preferredSection: SBSidebarSection

    static let architectureSpotlight: [SBWorkflowShortcut] = [
        SBWorkflowShortcut(
            id: "workflow:briefing-call",
            kind: .briefing,
            title: "Ask My Life Brief",
            subtitle: "Generate a pre-call context briefing with grounded prompts",
            command: "sb brief \"I have a call with Alice in 10 minutes\" --questions 7",
            expectedCommandPath: "sb brief",
            approvalRisk: .readOnly,
            preferredSection: .chat
        ),
        SBWorkflowShortcut(
            id: "workflow:travel-plan",
            kind: .travel,
            title: "Cognitive Travel Plan",
            subtitle: "Run live travel planning pipeline with MCP sources",
            command: "sb travel plan Goa --origin DEL --budget 50000",
            expectedCommandPath: "sb travel plan",
            approvalRisk: .medium,
            preferredSection: .chat
        ),
        SBWorkflowShortcut(
            id: "workflow:memory-stats",
            kind: .memory,
            title: "Memory Health Snapshot",
            subtitle: "Inspect working/episodic/long-term memory stats",
            command: "sb memory stats",
            expectedCommandPath: "sb memory stats",
            approvalRisk: .readOnly,
            preferredSection: .memory
        ),
        SBWorkflowShortcut(
            id: "workflow:kernel-info",
            kind: .kernel,
            title: "Kernel Inventory",
            subtitle: "Inspect core kernel features and capability inventory",
            command: "sb kernel info",
            expectedCommandPath: "sb kernel info",
            approvalRisk: .readOnly,
            preferredSection: .runs
        ),
        SBWorkflowShortcut(
            id: "workflow:kernel-tools",
            kind: .kernel,
            title: "Kernel Tool Registry",
            subtitle: "List tools exposed through the kernel registry",
            command: "sb kernel tools",
            expectedCommandPath: "sb kernel tools",
            approvalRisk: .readOnly,
            preferredSection: .runs
        ),
        SBWorkflowShortcut(
            id: "workflow:skills-list",
            kind: .skills,
            title: "Skills Catalog",
            subtitle: "Discover installed local skill packs",
            command: "sb skills list --json",
            expectedCommandPath: "sb skills list",
            approvalRisk: .readOnly,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:skills-validate",
            kind: .skills,
            title: "Skills Validate",
            subtitle: "Validate skill packs against SKILL.md rules",
            command: "sb skills validate --json",
            expectedCommandPath: "sb skills validate",
            approvalRisk: .readOnly,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:agentic-plan",
            kind: .agentic,
            title: "Agentic Plan",
            subtitle: "Run Planner-only mode for a goal without execution",
            command: "sb agentic plan \"improve onboarding UX\"",
            expectedCommandPath: "sb agentic plan",
            approvalRisk: .readOnly,
            preferredSection: .chat
        ),
        SBWorkflowShortcut(
            id: "workflow:agentic-run",
            kind: .agentic,
            title: "Agentic Runtime Loop",
            subtitle: "Execute full Planner → Executor → Critic loop",
            command: "sb agentic run \"triage integration incidents\"",
            expectedCommandPath: "sb agentic run",
            approvalRisk: .medium,
            preferredSection: .chat
        ),
        SBWorkflowShortcut(
            id: "workflow:superpowers-harness-status",
            kind: .superpowers,
            title: "Harness Status",
            subtitle: "Probe Claude Code, Codex, Gemini, and detected bridge CLIs",
            command: "sb harness list --extended",
            expectedCommandPath: "sb harness list",
            approvalRisk: .readOnly,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:superpowers-harness-run",
            kind: .superpowers,
            title: "Harness Auto-Route",
            subtitle: "Route a task to the best available context-injected bridge",
            command: "sb harness run \"explain the current workspace\"",
            expectedCommandPath: "sb harness run",
            approvalRisk: .medium,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:superpowers-claude",
            kind: .superpowers,
            title: "Claude Context Run",
            subtitle: "Run Claude Code with SecondBrain vault context injected",
            command: "sb claude run \"summarize active open loops\" --context \"open loops\"",
            expectedCommandPath: "sb claude run",
            approvalRisk: .medium,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:superpowers-codex",
            kind: .superpowers,
            title: "Codex Suggest Review",
            subtitle: "Run Codex in read-only suggest mode with vault context",
            command: "sb codex run \"review the current workspace for risks\" --approval-mode suggest --context \"current workspace\"",
            expectedCommandPath: "sb codex run",
            approvalRisk: .readOnly,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:superpowers-sessions",
            kind: .superpowers,
            title: "Bridge Sessions",
            subtitle: "List durable Claude/Codex bridge session aliases and workdirs",
            command: "sb superpowers sessions list --json",
            expectedCommandPath: "sb superpowers sessions list",
            approvalRisk: .readOnly,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:superpowers-workspace-context",
            kind: .superpowers,
            title: "Workspace Context Status",
            subtitle: "Inspect the standing context block prepended to bridge calls",
            command: "sb workspace-context status",
            expectedCommandPath: "sb workspace-context status",
            approvalRisk: .readOnly,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:meeting-extract",
            kind: .meeting,
            title: "Meeting Extract",
            subtitle: "Extract actions, risks, and follow-ups from transcript",
            command: "sb meeting extract notes/team_sync.md",
            expectedCommandPath: "sb meeting extract",
            approvalRisk: .readOnly,
            preferredSection: .chat
        ),
        SBWorkflowShortcut(
            id: "workflow:listen-devices",
            kind: .meeting,
            title: "Audio Device Probe",
            subtitle: "List available capture devices for live call intelligence",
            command: "sb listen devices",
            expectedCommandPath: "sb listen devices",
            approvalRisk: .readOnly,
            preferredSection: .settings
        ),
        SBWorkflowShortcut(
            id: "workflow:automations-doctor",
            kind: .automations,
            title: "Automation Doctor",
            subtitle: "Diagnose failing/stale automations and remediation hints",
            command: "sb automations doctor --max-failing 0",
            expectedCommandPath: "sb automations doctor",
            approvalRisk: .readOnly,
            preferredSection: .operations
        ),
        SBWorkflowShortcut(
            id: "workflow:automations-fix",
            kind: .automations,
            title: "Automation Auto-Fix",
            subtitle: "Apply approved remediation for unhealthy automations",
            command: "sb automations fix --only failing --apply",
            expectedCommandPath: "sb automations fix",
            approvalRisk: .high,
            preferredSection: .operations
        ),
        SBWorkflowShortcut(
            id: "workflow:integrations-sync",
            kind: .integrations,
            title: "Integrations Sync (Due)",
            subtitle: "Execute due integrations across sources",
            command: "sb integrations sync-all --due-only",
            expectedCommandPath: "sb integrations sync-all",
            approvalRisk: .medium,
            preferredSection: .operations
        ),
        SBWorkflowShortcut(
            id: "workflow:ops-traces",
            kind: .operations,
            title: "Operational Trace Sweep",
            subtitle: "Inspect recent system traces and failures",
            command: "sb traces list --limit 50",
            expectedCommandPath: "sb traces list",
            approvalRisk: .readOnly,
            preferredSection: .runs
        ),
        SBWorkflowShortcut(
            id: "workflow:research-queue",
            kind: .research,
            title: "Brain Research Queue",
            subtitle: "Review queued research work and run priorities",
            command: "sb brain research-queue list",
            expectedCommandPath: "sb brain research-queue list",
            approvalRisk: .readOnly,
            preferredSection: .commandRunner
        ),
        SBWorkflowShortcut(
            id: "workflow:marketer-plan",
            kind: .growth,
            title: "Marketer Plan",
            subtitle: "Generate end-to-end campaign plan from a short brief",
            command: "sb marketer plan \"Launch campaign for Q2 product release\"",
            expectedCommandPath: "sb marketer plan",
            approvalRisk: .medium,
            preferredSection: .chat
        ),
    ]
}

enum SBCommandCatalog {
    static let preferredCapabilityOrder = [
        "chat", "agentic", "harness", "claude", "codex", "superpowers",
        "workspace-context", "kernel", "skills", "search", "memory",
        "automations", "integrations", "traces", "brief", "meeting",
        "travel", "brain", "ingest", "listen",
    ]

    static func discoverCapabilityPrefixes(from commands: [SBCommand], limit: Int = 12) -> [String] {
        let discovered = Set(
            commands.compactMap { command -> String? in
                guard command.path.count >= 2, command.path[0] == "sb" else { return nil }
                let prefix = command.path[1].trimmingCharacters(in: .whitespacesAndNewlines)
                return prefix.isEmpty ? nil : prefix
            }
        )

        var ordered = preferredCapabilityOrder.filter(discovered.contains)
        ordered.append(contentsOf: discovered.subtracting(ordered).sorted())
        return Array(ordered.prefix(limit))
    }

    static func capabilityLabel(for prefix: String) -> String {
        switch prefix {
        case "agentic": return "Plans"
        case "automations": return "Automations"
        case "brain": return "Brain"
        case "brief": return "Briefs"
        case "chat": return "Chat"
        case "claude": return "Claude"
        case "codex": return "Codex"
        case "harness": return "Harness"
        case "ingest": return "Ingest"
        case "integrations": return "Integrations"
        case "kernel": return "Kernel"
        case "listen": return "Listen"
        case "meeting": return "Meetings"
        case "memory": return "Memory"
        case "search": return "Search"
        case "skills": return "Skills"
        case "superpowers": return "Superpowers"
        case "traces": return "Traces"
        case "travel": return "Travel"
        case "ui-schema": return "UI Schema"
        case "workspace-context": return "Workspace Context"
        default:
            return prefix.replacingOccurrences(of: "-", with: " ").capitalized
        }
    }

    static func availableWorkflows(from commands: [SBCommand]) -> [SBWorkflowShortcut] {
        let availablePaths = Set(commands.map { $0.path.joined(separator: " ") })
        return SBWorkflowShortcut.architectureSpotlight
            .filter { availablePaths.contains($0.expectedCommandPath) }
            .sorted { lhs, rhs in
                if lhs.kind == rhs.kind { return lhs.title < rhs.title }
                return lhs.kind.rawValue < rhs.kind.rawValue
            }
    }
}

enum SBCommandCenterActionKind: String, Codable, CaseIterable {
    case newChat
    case openTerminal
    case runLastCommand
    case refreshWorkspace
    case cancelActiveRun
}

struct SBCommandCenterAction: Identifiable, Codable, Equatable, Hashable {
    let id: String
    let kind: SBCommandCenterActionKind
    let title: String
    let subtitle: String
    let symbolName: String
    let keyboardHint: String?
    let command: String?
}

struct SBCommandCenterTriageSummary: Equatable {
    let doNowTitle: String
    let doNowDetail: String
    let clarifyTitle: String
    let clarifyDetail: String
    let canWaitTitle: String
    let canWaitDetail: String

    static func derive(
        operatorPulse: SBOperatorPulseSummary,
        diagnosticsActions: [SBServiceDiagnosticsAction],
        pendingApprovalCount: Int,
        runningRunCount: Int
    ) -> SBCommandCenterTriageSummary {
        if pendingApprovalCount > 0 {
            return SBCommandCenterTriageSummary(
                doNowTitle: pendingApprovalCount == 1 ? "Review 1 blocked approval" : "Review \(pendingApprovalCount) blocked approvals",
                doNowDetail: "Approval is the authority boundary. Clear the blocked side effect before launching more work.",
                clarifyTitle: "Match preview to intent",
                clarifyDetail: "Use the approval preview, provenance, and runnable command to confirm the side effect is still the one you want.",
                canWaitTitle: "Search can wait",
                canWaitDetail: "Navigation, published results, and extra commands are secondary until blocked work is resolved."
            )
        }

        if operatorPulse.level != .info || !diagnosticsActions.isEmpty {
            return SBCommandCenterTriageSummary(
                doNowTitle: "Recover runtime health",
                doNowDetail: "The shell is signaling degraded daemon or schema posture. Fix that before trusting new execution.",
                clarifyTitle: "Confirm the failure mode",
                clarifyDetail: "Check whether this is reachability, auth, or schema drift so the recovery action matches the actual fault.",
                canWaitTitle: "New work can wait",
                canWaitDetail: "Use the command center for recovery first. New chats and workflows are lower leverage until runtime health is stable."
            )
        }

        if runningRunCount > 0 {
            return SBCommandCenterTriageSummary(
                doNowTitle: runningRunCount == 1 ? "Supervise 1 active run" : "Supervise \(runningRunCount) active runs",
                doNowDetail: "Use the command center to re-enter slow work, not to interrupt it casually.",
                clarifyTitle: "Intervene only with a reason",
                clarifyDetail: "Cancel or redirect a run only if scope changed, the task is stuck, or an approval boundary needs human judgment.",
                canWaitTitle: "Browsing can wait",
                canWaitDetail: "Section jumps and command search are useful, but supervision matters more while work is already in motion."
            )
        }

        return SBCommandCenterTriageSummary(
            doNowTitle: "Start from the outcome",
            doNowDetail: operatorPulse.subtitle,
            clarifyTitle: "Search for intent, not syntax",
            clarifyDetail: "Use the command center to find the workspace, workflow, or result that matches the goal instead of remembering exact command names.",
            canWaitTitle: "Low-risk browsing is fine",
            canWaitDetail: "With no blocked work or degraded runtime, you can safely explore sections, results, and reusable workflows."
        )
    }
}

enum SBCommandCenterCatalog {
    static func quickActions(lastCommand: String?, hasActiveRun: Bool) -> [SBCommandCenterAction] {
        var actions: [SBCommandCenterAction] = []

        if hasActiveRun {
            actions.append(
                SBCommandCenterAction(
                    id: "command-center:cancel-active-run",
                    kind: .cancelActiveRun,
                    title: "Cancel Active Run",
                    subtitle: "Stop the currently running task and preserve recovery state.",
                    symbolName: "stop.circle",
                    keyboardHint: "Cmd-.",
                    command: nil
                )
            )
        }

        actions.append(
            contentsOf: [
                SBCommandCenterAction(
                    id: "command-center:new-chat",
                    kind: .newChat,
                    title: "New Chat",
                    subtitle: "Open a fresh conversation workspace.",
                    symbolName: "square.and.pencil",
                    keyboardHint: "Cmd-N",
                    command: nil
                ),
                SBCommandCenterAction(
                    id: "command-center:open-terminal",
                    kind: .openTerminal,
                    title: "Open Terminal",
                    subtitle: "Jump into the execution shell and command drafts.",
                    symbolName: "terminal",
                    keyboardHint: "Cmd-3",
                    command: nil
                ),
            ]
        )

        if let lastCommand = lastCommand?.trimmingCharacters(in: .whitespacesAndNewlines), !lastCommand.isEmpty {
            actions.append(
                SBCommandCenterAction(
                    id: "command-center:run-last-command",
                    kind: .runLastCommand,
                    title: "Run Last Command",
                    subtitle: lastCommand,
                    symbolName: "arrow.clockwise.circle",
                    keyboardHint: "Cmd-R",
                    command: lastCommand
                )
            )
        }

        actions.append(
            SBCommandCenterAction(
                id: "command-center:refresh-workspace",
                kind: .refreshWorkspace,
                title: "Refresh Workspace",
                subtitle: "Reload daemon connectivity, entities, and command inventory.",
                symbolName: "arrow.triangle.2.circlepath",
                keyboardHint: nil,
                command: nil
            )
        )

        return actions
    }

    static func paletteWorkflows(from commands: [SBCommand]) -> [SBWorkflowShortcut] {
        let availablePaths = Set(commands.map { $0.path.joined(separator: " ") })
        return SBWorkflowShortcut.architectureSpotlight.filter { workflow in
            availablePaths.contains(workflow.expectedCommandPath)
        }
    }
}

struct SBConnectivityBanner: Equatable {
    enum Level {
        case info
        case warning
        case error
    }

    var level: Level
    var message: String
}

struct SBWorkspaceNotice: Equatable {
    let level: SBConnectivityBanner.Level
    let symbolName: String
    let title: String
    let subtitle: String
    let detail: String?

    static func derive(
        mode: SBUIMode,
        diagnostics: SBServiceDiagnostics,
        liveErrorMessage: String?
    ) -> SBWorkspaceNotice? {
        guard mode == .live else { return nil }

        let diagnosticsSummary = SBServiceDiagnosticsSummary.derive(mode: mode, diagnostics: diagnostics)
        let normalizedLiveError = liveErrorMessage?.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedDiagnosticsDetail = diagnosticsSummary.detail?.trimmingCharacters(in: .whitespacesAndNewlines)
        let detail = [normalizedLiveError, normalizedDiagnosticsDetail].first { candidate in
            guard let candidate else { return false }
            return !candidate.isEmpty
        } ?? nil

        if !diagnostics.daemonReachable {
            let authFailure = SBServiceDiagnosticsAction.isAuthFailure(diagnostics.errorMessage)
            return SBWorkspaceNotice(
                level: .error,
                symbolName: "bolt.horizontal.circle",
                title: authFailure ? "LIVE daemon auth failed" : "LIVE daemon is unavailable",
                subtitle: authFailure
                    ? "Reload the serve token from local auth state before using daemon-backed controls."
                    : "This workspace is showing fallback data until daemon connectivity is restored.",
                detail: detail
            )
        }

        if diagnosticsSummary.tone == .warning {
            return SBWorkspaceNotice(
                level: .warning,
                symbolName: "exclamationmark.triangle",
                title: diagnosticsSummary.title,
                subtitle: diagnosticsSummary.subtitle,
                detail: detail
            )
        }

        guard let normalizedLiveError, !normalizedLiveError.isEmpty else { return nil }

        return SBWorkspaceNotice(
            level: .warning,
            symbolName: "arrow.triangle.2.circlepath.circle",
            title: "Workspace refresh needs retry",
            subtitle: "The latest daemon-backed request returned an operational warning. Retry here or recover from Settings.",
            detail: normalizedLiveError
        )
    }
}

struct SBOperatorPulseSummary: Equatable {
    let level: SBConnectivityBanner.Level
    let title: String
    let subtitle: String
    let detail: String?
    let modeBadgeText: String
    let healthBadgeText: String
    let approvalsBadgeText: String
    let runsBadgeText: String
    let focusBadgeText: String?

    static func derive(
        mode: SBUIMode,
        diagnostics: SBServiceDiagnostics,
        activeRun: SBRun?,
        pendingApprovalCount: Int,
        runningRunCount: Int,
        daemonControlMessage: String?
    ) -> SBOperatorPulseSummary {
        let diagnosticsSummary = SBServiceDiagnosticsSummary.derive(mode: mode, diagnostics: diagnostics)
        let normalizedDaemonMessage = daemonControlMessage?.trimmingCharacters(in: .whitespacesAndNewlines)
        let fallbackDetail = diagnosticsSummary.detail?.trimmingCharacters(in: .whitespacesAndNewlines)
        let detailCandidates: [String?] = [normalizedDaemonMessage, fallbackDetail]
        let detail = detailCandidates.first { candidate in
            guard let candidate else { return false }
            return !candidate.isEmpty
        } ?? nil

        let activeRunCount = max(
            runningRunCount,
            activeRun.map { $0.status == .running || $0.status == .queued ? 1 : 0 } ?? 0
        )
        let modeBadgeText = mode == .live ? "LIVE" : "MOCK"
        let healthBadgeText: String
        if mode == .mock {
            healthBadgeText = "Mock Data"
        } else if !diagnostics.daemonReachable {
            healthBadgeText = SBServiceDiagnosticsAction.isAuthFailure(diagnostics.errorMessage)
                ? "Auth Required"
                : "Daemon Down"
        } else if (diagnostics.warningMessage?.isEmpty == false) || diagnostics.schemaSource != "daemon" {
            healthBadgeText = "Schema Drift"
        } else {
            healthBadgeText = "Daemon OK"
        }

        let approvalsBadgeText: String
        switch pendingApprovalCount {
        case 0:
            approvalsBadgeText = "No Blocks"
        case 1:
            approvalsBadgeText = "1 Blocked"
        default:
            approvalsBadgeText = "\(pendingApprovalCount) Blocked"
        }

        let runsBadgeText: String
        switch activeRunCount {
        case 0:
            runsBadgeText = "Idle"
        case 1:
            runsBadgeText = "1 Active"
        default:
            runsBadgeText = "\(activeRunCount) Active"
        }

        let focusBadgeText = activeRun?.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
            ? activeRun?.title
            : nil

        if pendingApprovalCount > 0 {
            let title = pendingApprovalCount == 1
                ? "1 approval is blocking work"
                : "\(pendingApprovalCount) approvals are blocking work"
            let subtitle = activeRunCount > 0
                ? "Resolve blocked work before the active run can safely continue."
                : "Review blocked work or hand it off into a recovery workflow."
            return SBOperatorPulseSummary(
                level: .warning,
                title: title,
                subtitle: subtitle,
                detail: detail,
                modeBadgeText: modeBadgeText,
                healthBadgeText: healthBadgeText,
                approvalsBadgeText: approvalsBadgeText,
                runsBadgeText: runsBadgeText,
                focusBadgeText: focusBadgeText
            )
        }

        if mode == .live && !diagnostics.daemonReachable {
            return SBOperatorPulseSummary(
                level: .error,
                title: "Daemon recovery is required",
                subtitle: "LIVE mode is active, but the shell is operating against fallback data until connectivity is restored.",
                detail: detail,
                modeBadgeText: modeBadgeText,
                healthBadgeText: healthBadgeText,
                approvalsBadgeText: approvalsBadgeText,
                runsBadgeText: runsBadgeText,
                focusBadgeText: focusBadgeText
            )
        }

        if diagnosticsSummary.tone == .warning {
            return SBOperatorPulseSummary(
                level: .warning,
                title: diagnosticsSummary.title,
                subtitle: diagnosticsSummary.subtitle,
                detail: detail,
                modeBadgeText: modeBadgeText,
                healthBadgeText: healthBadgeText,
                approvalsBadgeText: approvalsBadgeText,
                runsBadgeText: runsBadgeText,
                focusBadgeText: focusBadgeText
            )
        }

        if activeRunCount > 0 {
            let title = activeRun?.title ?? "\(activeRunCount) runs are active"
            let subtitle = activeRunCount == 1
                ? "Execution is underway. Monitor the run drawer or jump into Runs for recovery."
                : "\(activeRunCount) runs are active. Monitor the run drawer or jump into Runs for recovery."
            return SBOperatorPulseSummary(
                level: .info,
                title: title,
                subtitle: subtitle,
                detail: detail,
                modeBadgeText: modeBadgeText,
                healthBadgeText: healthBadgeText,
                approvalsBadgeText: approvalsBadgeText,
                runsBadgeText: runsBadgeText,
                focusBadgeText: focusBadgeText
            )
        }

        if mode == .mock {
            return SBOperatorPulseSummary(
                level: .info,
                title: "Workspace ready in MOCK mode",
                subtitle: "Preview data is active. Switch to LIVE when you want daemon-backed execution.",
                detail: detail,
                modeBadgeText: modeBadgeText,
                healthBadgeText: healthBadgeText,
                approvalsBadgeText: approvalsBadgeText,
                runsBadgeText: runsBadgeText,
                focusBadgeText: focusBadgeText
            )
        }

        return SBOperatorPulseSummary(
            level: .info,
            title: "Workspace ready",
            subtitle: "Daemon connectivity, approvals, and run supervision look healthy.",
            detail: detail,
            modeBadgeText: modeBadgeText,
            healthBadgeText: healthBadgeText,
            approvalsBadgeText: approvalsBadgeText,
            runsBadgeText: runsBadgeText,
            focusBadgeText: focusBadgeText
        )
    }
}

struct SBApprovalWorkspaceSummary: Equatable {
    let pendingCount: Int
    let highRiskCount: Int
    let commandBackedCount: Int

    static func derive(from approvals: [SBApproval]) -> SBApprovalWorkspaceSummary {
        SBApprovalWorkspaceSummary(
            pendingCount: approvals.count,
            highRiskCount: approvals.filter { $0.riskLevel == .high }.count,
            commandBackedCount: approvals.filter { SBSupervisionCatalog.runnableCommand(for: $0) != nil }.count
        )
    }
}

struct SBApprovalClarificationItem: Identifiable, Equatable {
    let id: String
    let title: String
    let detail: String
}

struct SBApprovalDecisionDigest: Equatable {
    let urgencyTitle: String
    let urgencyDetail: String
    let whyNowText: String
    let recommendationText: String
    let uncertaintyText: String
    let deferText: String
    let clarificationItems: [SBApprovalClarificationItem]

    static func derive(
        approval: SBApproval,
        recoveryContext: SBApprovalRecoveryContext?,
        runnableCommand: String?
    ) -> SBApprovalDecisionDigest {
        let urgencyTitle: String
        let urgencyDetail: String
        let recommendationText: String
        let deferText: String

        switch approval.riskLevel {
        case .high:
            urgencyTitle = "High-risk side effect"
            urgencyDetail = "This request can change local or external state in a way that is hard to undo. Review the preview and provenance before granting access."
            recommendationText = "Approve only when the preview, reason, and exact command all line up with the intended outcome."
            deferText = "Safe default: deny or inspect in Terminal first if any part of the request feels underspecified."
        case .medium:
            urgencyTitle = "Meaningful side effect"
            urgencyDetail = "This request reaches beyond passive inspection. Confirm the target and timing before letting the task continue."
            recommendationText = "Approve only if the side effect is expected and the external or persistent target still makes sense now."
            deferText = "If timing or target is unclear, deny and let the task be retried with a clearer request."
        case .low:
            urgencyTitle = "Low-risk action"
            urgencyDetail = "This is a lighter-weight change, but it still crosses an authority boundary that should stay explicit."
            recommendationText = "Approve if the preview matches the requested task and the side effect is proportionate."
            deferText = "This can usually wait if it does not unblock active work."
        case .readOnly:
            urgencyTitle = "Unexpected approval boundary"
            urgencyDetail = "A read-mostly action still requested consent. Treat the approval boundary itself as a signal to inspect provenance."
            recommendationText = "Approve only if the request still makes sense after checking the preview and source."
            deferText = "If the boundary looks accidental, deny and inspect the underlying command before retrying."
        }

        let whyNowText: String
        if let recoveryContext {
            whyNowText = recoveryContext.subtitle
        } else if let sourceLabel = approval.sourceLabel?.trimmingCharacters(in: .whitespacesAndNewlines), !sourceLabel.isEmpty {
            switch sourceLabel {
            case "automation":
                whyNowText = "An automation reached a side-effect boundary and paused so a person can decide whether to continue."
            case "command_runner":
                whyNowText = "A live command reached a deliberate permission boundary before it changed state."
            case "chat":
                whyNowText = "The active conversation delegated work up to a side effect, then stopped for explicit approval."
            default:
                whyNowText = "The runtime paused before a side effect so authority stays explicit instead of implicit."
            }
        } else {
            whyNowText = "The runtime stopped at the moment where human authority should become explicit."
        }

        let uncertaintyText: String
        if approval.diffText?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true {
            if runnableCommand == nil {
                uncertaintyText = "Context is thin here: there is no diff preview and no runnable command attached. Ask for more detail or deny if provenance is unclear."
            } else {
                uncertaintyText = "There is no diff preview, so the command and effect framing matter more than usual before you approve."
            }
        } else if runnableCommand == nil {
            uncertaintyText = "A diff preview exists, but there is no runnable command attached. Treat the preview as the source of truth and deny if it looks incomplete."
        } else {
            uncertaintyText = "The preview is usable, but it still helps to open the exact command whenever the blast radius feels larger than expected."
        }

        var clarificationItems: [SBApprovalClarificationItem] = [
            SBApprovalClarificationItem(
                id: "\(approval.id):preview",
                title: "Match the preview to the request",
                detail: approval.previewText
            )
        ]

        if let reason = approval.reason?.trimmingCharacters(in: .whitespacesAndNewlines), !reason.isEmpty {
            clarificationItems.append(
                SBApprovalClarificationItem(
                    id: "\(approval.id):reason",
                    title: "Confirm the underlying intent",
                    detail: reason
                )
            )
        }

        if let effect = approval.effect?.trimmingCharacters(in: .whitespacesAndNewlines), !effect.isEmpty {
            clarificationItems.append(
                SBApprovalClarificationItem(
                    id: "\(approval.id):effect",
                    title: "Check the blast radius",
                    detail: effect.replacingOccurrences(of: "_", with: " ").capitalized
                )
            )
        }

        if let runnableCommand, !runnableCommand.isEmpty {
            clarificationItems.append(
                SBApprovalClarificationItem(
                    id: "\(approval.id):command",
                    title: "Open the exact command if needed",
                    detail: runnableCommand
                )
            )
        }

        return SBApprovalDecisionDigest(
            urgencyTitle: urgencyTitle,
            urgencyDetail: urgencyDetail,
            whyNowText: whyNowText,
            recommendationText: recommendationText,
            uncertaintyText: uncertaintyText,
            deferText: deferText,
            clarificationItems: clarificationItems
        )
    }
}

struct SBRunWorkspaceSummary: Equatable {
    let runningCount: Int
    let failedCount: Int
    let automationTriggeredCount: Int
    let totalCostUsd: Double

    static func derive(from runs: [SBRun]) -> SBRunWorkspaceSummary {
        SBRunWorkspaceSummary(
            runningCount: runs.filter { $0.status == .running }.count,
            failedCount: runs.filter { $0.status == .failed }.count,
            automationTriggeredCount: runs.filter { $0.trigger == "automation" }.count,
            totalCostUsd: runs.compactMap(\.costUsd).reduce(0, +)
        )
    }
}

struct SBRunConceptualBreadcrumb: Identifiable, Equatable {
    let id: String
    let title: String
    let detail: String
}

struct SBRunSlowAIDigest: Equatable {
    let title: String
    let subtitle: String
    let contractText: String
    let estimateText: String
    let boundaryText: String
    let definitionOfDoneText: String
    let verificationText: String
    let resumptionText: String
    let salvageText: String
    let breadcrumbs: [SBRunConceptualBreadcrumb]

    static func derive(
        run: SBRun?,
        events: [SBTraceEvent],
        reviewSummary: SBRunCodeReviewSummary,
        resultRecord: SBTaskResultRecord?,
        recoveryActions: [SBRunRecoveryAction]
    ) -> SBRunSlowAIDigest {
        guard let run else {
            return SBRunSlowAIDigest(
                title: "No run selected",
                subtitle: "Pick a run to see its contract, breadcrumbs, and recovery posture.",
                contractText: "No run contract available.",
                estimateText: "No estimate available.",
                boundaryText: "No execution boundary is visible until a run is selected.",
                definitionOfDoneText: "No completion criteria are visible until a run is selected.",
                verificationText: "No run is active, so there is nothing to verify yet.",
                resumptionText: "Select a run to resume context after switching away.",
                salvageText: "No salvage value is available without a selected run.",
                breadcrumbs: []
            )
        }

        let sortedEvents = events.sorted(by: { $0.ts < $1.ts })
        let conceptualEvents = sortedEvents.filter { event in
            !normalized(event.summary).map { $0.isEmpty }!
        }
        let breadcrumbs = conceptualBreadcrumbs(from: conceptualEvents)

        let title: String
        let subtitle: String
        switch run.status {
        case .queued:
            title = "Run is queued behind the current workload"
            subtitle = "Queued work needs a clear contract and an easy reboarding path before execution starts."
        case .running:
            title = "Run is executing as slow AI"
            subtitle = "Focus on direction, receipts, and intervention points instead of raw low-level logs."
        case .completed:
            title = "Run completed and is ready for evaluation"
            subtitle = "Verification now matters more than execution speed. Inspect the receipts before handing the work off."
        case .failed:
            title = "Run needs recovery or replay"
            subtitle = "A failed long-running task should expose what can be reused instead of forcing a restart from scratch."
        case .canceled:
            title = "Run was canceled before completion"
            subtitle = "Reboard quickly from the partial work and decide whether to resume, replay, or discard."
        }

        let contractText = "Objective: \(run.title)"

        let estimateText: String = {
            let durationText = run.durationMs.map { "\($0 / 1000)s elapsed" } ?? "duration unknown"
            if let costUsd = run.costUsd {
                return "\(durationText) • observed cost \(String(format: "$%.2f", costUsd)) • no explicit cost cap recorded"
            }
            return "\(durationText) • no explicit estimate or cost cap recorded"
        }()

        let boundaryText: String = {
            if !recoveryActions.isEmpty {
                return "Execution can be interrupted or redirected through \(recoveryActions.count) recovery path(s) derived from the CLI surface."
            }
            if run.title.hasPrefix("sb tasks run") {
                return "Task execution may continue across multiple steps and request approvals before side effects."
            }
            if run.trigger == "automation" {
                return "Automation-triggered work should be supervised through receipts and replay paths rather than hidden background state."
            }
            return "No explicit execution boundary was recorded, so treat this run as reviewable before any further delegation."
        }()

        let definitionOfDoneText: String = {
            if let resultRecord {
                return "Done means the published receipt, artifacts, and final summary all match the intended outcome for \(resultRecord.title)."
            }
            if reviewSummary.hasChanges {
                return "Done means the changed files are reviewed, repo state is clean enough to hand off, and the final summary is captured."
            }
            return "Done means the run leaves a legible receipt: a clear summary, artifact, or reviewable trace outcome."
        }()

        let verificationText: String = {
            if let resultRecord {
                return "Current receipt: \(resultRecord.changedFileCount) changed files, \(resultRecord.artifactPaths.count) artifact(s), \(resultRecord.traceEventCount) trace event(s)."
            }
            if reviewSummary.hasChanges {
                return "Review \(reviewSummary.files.count) changed file(s) and any patch evidence before trusting the outcome."
            }
            if let latestBreadcrumb = breadcrumbs.last {
                return "Latest conceptual breadcrumb: \(latestBreadcrumb.detail)"
            }
            return "No conceptual breadcrumbs or receipts are available yet; monitor the trace for the first meaningful checkpoint."
        }()

        let resumptionText: String = {
            let latestSummary = breadcrumbs.last?.detail ?? sortedEvents.last?.summary ?? "No conceptual step has been recorded yet."
            return "If you come back later: this run started \(run.startedAt.formatted(date: .abbreviated, time: .shortened)), is now \(run.status.rawValue), and the latest meaningful update is “\(latestSummary)”."
        }()

        let salvageText: String = {
            if let resultRecord {
                return "Salvage value: reuse \(resultRecord.artifactPaths.count) artifact(s), \(resultRecord.changedFileCount) changed file(s), and the published brief/manifest without rerunning everything."
            }
            if reviewSummary.hasChanges {
                return "Salvage value: \(reviewSummary.files.count) changed file(s) and \(reviewSummary.diffCandidateCount) diff candidate(s) already exist even if the run stops now."
            }
            if !sortedEvents.isEmpty {
                return "Salvage value: \(sortedEvents.count) trace event(s) provide partial context for replay or manual continuation."
            }
            return "No reusable salvage is visible yet."
        }()

        return SBRunSlowAIDigest(
            title: title,
            subtitle: subtitle,
            contractText: contractText,
            estimateText: estimateText,
            boundaryText: boundaryText,
            definitionOfDoneText: definitionOfDoneText,
            verificationText: verificationText,
            resumptionText: resumptionText,
            salvageText: salvageText,
            breadcrumbs: breadcrumbs
        )
    }

    private static func conceptualBreadcrumbs(from events: [SBTraceEvent]) -> [SBRunConceptualBreadcrumb] {
        var seenPairs = Set<String>()
        return events.compactMap { event in
            let detail = normalized(event.summary) ?? ""
            let title = normalized(event.kind.replacingOccurrences(of: "_", with: " ").capitalized) ?? "Step"
            let signature = "\(title)|\(detail)"
            guard !detail.isEmpty, seenPairs.insert(signature).inserted else { return nil }
            return SBRunConceptualBreadcrumb(
                id: event.id,
                title: title,
                detail: detail
            )
        }
        .suffix(4)
        .map { $0 }
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct SBOperationsWorkspaceSummary: Equatable {
    let automationCount: Int
    let enabledAutomationCount: Int
    let unhealthyAutomationCount: Int
    let integrationCount: Int
    let dueIntegrationCount: Int
    let failingIntegrationCount: Int

    static func derive(
        automations: [SBAutomation],
        integrations: [SBIntegration]
    ) -> SBOperationsWorkspaceSummary {
        SBOperationsWorkspaceSummary(
            automationCount: automations.count,
            enabledAutomationCount: automations.filter(\.isEnabled).count,
            unhealthyAutomationCount: automations.filter {
                ($0.recentFailureCount ?? 0) > 0 || (($0.latestRunStatus ?? "").lowercased() == "failed")
            }.count,
            integrationCount: integrations.count,
            dueIntegrationCount: integrations.filter(\.due).count,
            failingIntegrationCount: integrations.filter {
                $0.recentFailureCount > 0 || (($0.latestRunStatus ?? "").lowercased() == "failed")
            }.count
        )
    }
}

struct SBMemoryWorkspaceSummary: Equatable {
    let workingCount: Int
    let episodeCount: Int
    let eventCount: Int
    let longTermCount: Int

    var totalCount: Int {
        workingCount + episodeCount + eventCount + longTermCount
    }

    var governedActionCount: Int {
        workingCount + longTermCount
    }

    static func derive(from snapshot: SBMemorySnapshot) -> SBMemoryWorkspaceSummary {
        SBMemoryWorkspaceSummary(
            workingCount: snapshot.workingMemory.count,
            episodeCount: snapshot.episodes.count,
            eventCount: snapshot.episodicEvents.count,
            longTermCount: snapshot.longTerm.count
        )
    }
}

struct SBAgentWorkspaceDigest: Equatable {
    let level: SBConnectivityBanner.Level
    let title: String
    let subtitle: String
    let nextActionTitle: String
    let nextActionSubtitle: String
    let contractText: String
    let verificationText: String
    let frictionText: String
    let salvageText: String?

    static func derive(
        mode: SBUIMode,
        diagnostics: SBServiceDiagnostics,
        approvals: [SBApproval],
        runs: [SBRun],
        results: [SBTaskResultRecord]
    ) -> SBAgentWorkspaceDigest {
        let pendingApprovals = approvals.filter { $0.status == .pending }
        let activeRun = runs.first(where: { $0.status == .running || $0.status == .queued })
        let latestResult = results.sorted(by: { $0.deliveredAt > $1.deliveredAt }).first

        if mode == .live, !diagnostics.daemonReachable {
            return SBAgentWorkspaceDigest(
                level: .error,
                title: "Live delegation is blocked by daemon health",
                subtitle: diagnostics.errorMessage ?? diagnostics.warningMessage ?? "Fix daemon connectivity before trusting live execution.",
                nextActionTitle: "Recover daemon connectivity",
                nextActionSubtitle: diagnostics.fallbackReason ?? "Review daemon URL, auth, and runtime state.",
                contractText: activeRun?.title ?? "No active run contract is available while the daemon is degraded.",
                verificationText: latestResult.map {
                    "Most recent published result: \($0.title)"
                } ?? "Use delivered receipts and local artifacts while live execution is unavailable.",
                frictionText: "Do not delegate new high-stakes work until live execution is healthy again.",
                salvageText: latestResult.map {
                    "Salvage available: \($0.changedFileCount) changed files and \($0.artifactPaths.count) artifact(s)."
                }
            )
        }

        if let firstApproval = pendingApprovals.first {
            return SBAgentWorkspaceDigest(
                level: .warning,
                title: "\(pendingApprovals.count) step(s) are waiting for supervision",
                subtitle: "Intent-based work pauses at approval boundaries. Review the proposed side effect before the agent continues.",
                nextActionTitle: firstApproval.title,
                nextActionSubtitle: firstApproval.previewText,
                contractText: activeRun?.title ?? "No active run contract is linked yet.",
                verificationText: "Check the affected systems, rationale, and provenance before approving the next action.",
                frictionText: "Deliberate friction is a safety feature here: approval is the moment where human authority becomes explicit.",
                salvageText: latestResult.map {
                    "Last delivered result still provides \($0.artifactPaths.count) artifact(s) and \($0.changedFileCount) changed files to reuse."
                }
            )
        }

        if let activeRun {
            let runDurationText: String
            if let durationMs = activeRun.durationMs, durationMs > 0 {
                runDurationText = "Running for \(durationMs / 1000)s"
            } else {
                runDurationText = activeRun.startedAt.formatted(date: .abbreviated, time: .shortened)
            }

            return SBAgentWorkspaceDigest(
                level: .info,
                title: "Agent is executing a bounded contract",
                subtitle: "The shell should optimize for verification efficiency: watch the plan, receipts, and interruptions rather than raw click throughput.",
                nextActionTitle: activeRun.title,
                nextActionSubtitle: runDurationText,
                contractText: "Current run contract: \(activeRun.title)",
                verificationText: latestResult.map {
                    "Latest published receipt remains available as a fallback: \($0.title)"
                } ?? "Any changed files, traces, and receipts should surface in Chat and Runs while the work progresses.",
                frictionText: "Intervene when the goal changes, a permission boundary appears, or the receipt no longer matches the intended outcome.",
                salvageText: latestResult.map {
                    "Salvage value: \($0.artifactPaths.count) artifact(s) and \($0.changedFileCount) changed files remain reopenable."
                }
            )
        }

        if let latestResult {
            return SBAgentWorkspaceDigest(
                level: .info,
                title: "Start from the latest durable outcome",
                subtitle: "Published task receipts should be easier to reopen, inspect, and continue than starting from a blank surface.",
                nextActionTitle: latestResult.title,
                nextActionSubtitle: latestResult.deliveredAt.formatted(date: .abbreviated, time: .shortened),
                contractText: "Published result packages preserve lineage, brief, manifest, and restart paths.",
                verificationText: "\(latestResult.changedFileCount) changed files and \(latestResult.artifactPaths.count) artifact(s) are already available for inspection.",
                frictionText: "Use the receipt and lineage history to verify what changed before resuming or rerunning the task.",
                salvageText: "Salvage value: \(latestResult.artifactPaths.count) artifact(s) can be reopened without repeating the whole run."
            )
        }

        return SBAgentWorkspaceDigest(
            level: .info,
            title: "Delegate outcomes, not commands",
            subtitle: "A usable desktop agent starts with intent capture, then reveals orchestration and receipts before it asks for trust.",
            nextActionTitle: "Start a new agent task",
            nextActionSubtitle: "State the outcome, constraints, and delegation boundary in Chat.",
            contractText: "High-stakes actions should stay reviewable through approvals, runs, and delivery receipts.",
            verificationText: "Optimize for evaluability: make it easy to tell whether the AI understood the task and whether the output is fit for purpose.",
            frictionText: "When the stakes are high, ask for clarifying questions first and keep execution inside explicit boundaries.",
            salvageText: nil
        )
    }
}

enum SBMemoryCatalog {
    static func memoryWorkflows(from commands: [SBCommand]) -> [SBWorkflowShortcut] {
        let availablePaths = Set(commands.map { $0.path.joined(separator: " ") })
        return SBWorkflowShortcut.architectureSpotlight.filter { workflow in
            workflow.kind == .memory && availablePaths.contains(workflow.expectedCommandPath)
        }
    }
}

struct SBSearchWorkspaceSummary: Equatable {
    let totalCount: Int
    let filteredCount: Int
    let highConfidenceCount: Int
    let selectedTypeCount: Int

    static func derive(
        results: [SBSearchResult],
        selectedTypes: Set<SBSearchResultType>
    ) -> SBSearchWorkspaceSummary {
        let filtered = results.filter { selectedTypes.contains($0.type) }
        return SBSearchWorkspaceSummary(
            totalCount: results.count,
            filteredCount: filtered.count,
            highConfidenceCount: filtered.filter { ($0.score ?? 0) >= 0.8 }.count,
            selectedTypeCount: selectedTypes.count
        )
    }
}

struct SBContextPackWorkspaceSummary: Equatable {
    let packCount: Int
    let itemCount: Int
    let tokenEstimateTotal: Int
    let packsWithNotesCount: Int

    static func derive(from packs: [SBContextPack]) -> SBContextPackWorkspaceSummary {
        SBContextPackWorkspaceSummary(
            packCount: packs.count,
            itemCount: packs.reduce(0) { $0 + $1.items.count },
            tokenEstimateTotal: packs.reduce(0) { $0 + ($1.tokenEstimate ?? 0) },
            packsWithNotesCount: packs.filter { pack in
                pack.items.contains(where: { note in
                    guard let text = note.note?.trimmingCharacters(in: .whitespacesAndNewlines) else { return false }
                    return !text.isEmpty
                })
            }.count
        )
    }
}

enum SBLibraryCatalog {
    static func libraryWorkflows(from commands: [SBCommand]) -> [SBWorkflowShortcut] {
        let availablePaths = Set(commands.map { $0.path.joined(separator: " ") })
        return SBWorkflowShortcut.architectureSpotlight.filter { workflow in
            switch workflow.expectedCommandPath {
            case "sb brief", "sb brain research-queue list":
                return availablePaths.contains(workflow.expectedCommandPath)
            default:
                return false
            }
        }
    }

    static func icon(for type: SBSearchResultType) -> String {
        switch type {
        case .docs:
            return "doc.text"
        case .chats:
            return "bubble.left.and.bubble.right"
        case .decisions:
            return "checklist"
        case .events:
            return "waveform.path.ecg"
        case .runs:
            return "bolt.horizontal.circle"
        }
    }

    static func color(for type: SBSearchResultType) -> Color {
        switch type {
        case .docs:
            return .blue
        case .chats:
            return .green
        case .decisions:
            return .orange
        case .events:
            return .pink
        case .runs:
            return .red
        }
    }

    static func title(for type: SBPackItemType) -> String {
        switch type {
        case .message:
            return "Message"
        case .searchResult:
            return "Search"
        case .decision:
            return "Decision"
        case .event:
            return "Event"
        case .file:
            return "File"
        case .run:
            return "Run"
        }
    }
}

struct SBSettingsWorkspaceSummary: Equatable {
    let modeLabel: String
    let daemonReachable: Bool
    let discoveredModelCount: Int
    let overrideCount: Int
    let recoveryActionCount: Int

    static func derive(
        mode: SBUIMode,
        diagnostics: SBServiceDiagnostics,
        modelCatalog: SBModelCatalog,
        overrides: [String: String],
        recoveryActions: [SBServiceDiagnosticsAction]
    ) -> SBSettingsWorkspaceSummary {
        SBSettingsWorkspaceSummary(
            modeLabel: mode == .live ? "LIVE" : "MOCK",
            daemonReachable: diagnostics.daemonReachable,
            discoveredModelCount: modelCatalog.models.count,
            overrideCount: overrides.count,
            recoveryActionCount: recoveryActions.count
        )
    }
}

enum SBSettingsCatalog {
    static func settingsWorkflows(from commands: [SBCommand]) -> [SBWorkflowShortcut] {
        let availablePaths = Set(commands.map { $0.path.joined(separator: " ") })
        return SBWorkflowShortcut.architectureSpotlight.filter { workflow in
            workflow.preferredSection == .settings && availablePaths.contains(workflow.expectedCommandPath)
        }
    }
}

enum SBSupervisionCatalog {
    static func runnableCommand(for approval: SBApproval) -> String? {
        guard var command = approval.command?.trimmingCharacters(in: .whitespacesAndNewlines), !command.isEmpty else {
            return nil
        }
        if command.hasPrefix("sb ") || command == "sb" {
            return command
        }
        command = command.replacingOccurrences(of: #"^\./"#, with: "", options: .regularExpression)
        return "sb \(command)"
    }

    static func supervisionWorkflows(from commands: [SBCommand]) -> [SBWorkflowShortcut] {
        let availablePaths = Set(commands.map { $0.path.joined(separator: " ") })
        return SBWorkflowShortcut.architectureSpotlight.filter { workflow in
            switch workflow.kind {
            case .operations, .automations, .integrations:
                return availablePaths.contains(workflow.expectedCommandPath)
            default:
                return false
            }
        }
    }
}

struct SBApprovalRecoveryContext: Equatable {
    var requestId: String
    var title: String
    var subtitle: String
    var command: String?
}

private enum SBTaskRuntimeCommandSupport {
    static func matchingPath(for rawCommand: String, in commands: [SBCommand]) -> String? {
        let normalized = rawCommand.trimmingCharacters(in: .whitespacesAndNewlines)
        let candidates = commands
            .map { $0.path.joined(separator: " ") }
            .sorted { $0.count > $1.count }
        return candidates.first { normalized == $0 || normalized.hasPrefix("\($0) ") }
    }

    static func taskGraphId(from title: String) -> String? {
        let prefix = "sb tasks run "
        guard title.hasPrefix(prefix) else { return nil }
        let suffix = title.dropFirst(prefix.count)
        let taskId = suffix.split(separator: " ").first.map(String.init)
        guard let taskId, !taskId.isEmpty else { return nil }
        return taskId
    }
}

struct SBRunRecoveryAction: Identifiable, Equatable {
    enum Kind: Equatable {
        case rerun
        case replayTrace
        case taskStatus
        case taskResume
        case automationFailures
    }

    var id: String { "\(kindLabel):\(rawCommand)" }
    let kind: Kind
    let title: String
    let subtitle: String
    let rawCommand: String
    let expectedPath: String?

    private var kindLabel: String {
        switch kind {
        case .rerun:
            return "rerun"
        case .replayTrace:
            return "replay"
        case .taskStatus:
            return "task_status"
        case .taskResume:
            return "task_resume"
        case .automationFailures:
            return "automation_failures"
        }
    }

    static func derive(for run: SBRun, availableCommands: [SBCommand]) -> [SBRunRecoveryAction] {
        let commandPaths = Set(availableCommands.map { $0.path.joined(separator: " ") })
        var actions: [SBRunRecoveryAction] = []

        let trimmedTitle = run.title.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmedTitle.hasPrefix("sb ") {
            let expectedPath = SBTaskRuntimeCommandSupport.matchingPath(for: trimmedTitle, in: availableCommands)
            actions.append(
                SBRunRecoveryAction(
                    kind: .rerun,
                    title: "Rerun Command",
                    subtitle: "Open the original command in Terminal",
                    rawCommand: trimmedTitle,
                    expectedPath: expectedPath
                )
            )
        }

        if commandPaths.contains("sb traces replay") {
            actions.append(
                SBRunRecoveryAction(
                    kind: .replayTrace,
                    title: "Replay Trace",
                    subtitle: "Replay this run through the trace CLI flow",
                    rawCommand: "sb traces replay \(run.id)",
                    expectedPath: "sb traces replay"
                )
            )
        }

        if let taskId = SBTaskRuntimeCommandSupport.taskGraphId(from: trimmedTitle),
           commandPaths.contains("sb tasks status") {
            actions.append(
                SBRunRecoveryAction(
                    kind: .taskStatus,
                    title: "Task Status",
                    subtitle: "Inspect current task-graph state before recovery",
                    rawCommand: "sb tasks status \(taskId)",
                    expectedPath: "sb tasks status"
                )
            )
        }

        if let taskId = SBTaskRuntimeCommandSupport.taskGraphId(from: trimmedTitle),
           run.status != .completed,
           commandPaths.contains("sb tasks resume") {
            actions.append(
                SBRunRecoveryAction(
                    kind: .taskResume,
                    title: "Resume Task",
                    subtitle: "Resume blocked, failed, or partial task execution",
                    rawCommand: "sb tasks resume \(taskId)",
                    expectedPath: "sb tasks resume"
                )
            )
        }

        if (run.trigger == "automation" || trimmedTitle.contains("automations")),
           commandPaths.contains("sb automations failures") {
            actions.append(
                SBRunRecoveryAction(
                    kind: .automationFailures,
                    title: "Automation Failures",
                    subtitle: "Inspect recent failing automation runs",
                    rawCommand: "sb automations failures --limit 20",
                    expectedPath: "sb automations failures"
                )
            )
        }

        return actions
    }
}

struct SBTaskResultRecoveryAction: Identifiable, Equatable {
    enum Kind: Equatable {
        case rerun
        case replayTrace
        case taskStatus
        case taskResume
    }

    var id: String { "\(kindLabel):\(rawCommand)" }
    let kind: Kind
    let title: String
    let subtitle: String
    let rawCommand: String
    let expectedPath: String?

    private var kindLabel: String {
        switch kind {
        case .rerun:
            return "rerun"
        case .replayTrace:
            return "replay"
        case .taskStatus:
            return "task_status"
        case .taskResume:
            return "task_resume"
        }
    }

    static func derive(for record: SBTaskResultRecord, availableCommands: [SBCommand]) -> [SBTaskResultRecoveryAction] {
        let commandPaths = Set(availableCommands.map { $0.path.joined(separator: " ") })
        let trimmedTitle = record.title.trimmingCharacters(in: .whitespacesAndNewlines)
        var actions: [SBTaskResultRecoveryAction] = []

        if trimmedTitle.hasPrefix("sb ") {
            actions.append(
                SBTaskResultRecoveryAction(
                    kind: .rerun,
                    title: "Rerun Command",
                    subtitle: "Open the original task command in Terminal",
                    rawCommand: trimmedTitle,
                    expectedPath: SBTaskRuntimeCommandSupport.matchingPath(for: trimmedTitle, in: availableCommands)
                )
            )
        }

        if commandPaths.contains("sb traces replay") {
            actions.append(
                SBTaskResultRecoveryAction(
                    kind: .replayTrace,
                    title: "Replay Trace",
                    subtitle: "Replay the linked run from its published result",
                    rawCommand: "sb traces replay \(record.runId)",
                    expectedPath: "sb traces replay"
                )
            )
        }

        if let taskId = SBTaskRuntimeCommandSupport.taskGraphId(from: trimmedTitle),
           commandPaths.contains("sb tasks status") {
            actions.append(
                SBTaskResultRecoveryAction(
                    kind: .taskStatus,
                    title: "Task Status",
                    subtitle: "Inspect current task-graph state before continuing",
                    rawCommand: "sb tasks status \(taskId)",
                    expectedPath: "sb tasks status"
                )
            )
        }

        if let taskId = SBTaskRuntimeCommandSupport.taskGraphId(from: trimmedTitle),
           commandPaths.contains("sb tasks resume") {
            actions.append(
                SBTaskResultRecoveryAction(
                    kind: .taskResume,
                    title: "Resume Task",
                    subtitle: "Continue the linked task graph from this delivered result",
                    rawCommand: "sb tasks resume \(taskId)",
                    expectedPath: "sb tasks resume"
                )
            )
        }

        return actions
    }
}

struct SBSelectionState: Equatable {
    var sessionId: String?
    var runId: String?
    var taskResultId: String?
    var approvalId: String?
    var operationMode: SBOperationRouteMode?
    var operationId: String?
    var memoryId: String?
    var packId: String?
    var searchId: String?

    mutating func apply(_ route: SBAppRoute) {
        switch route {
        case .section:
            break
        case .newChat:
            self = SBSelectionState()
        case .session(let id):
            self = SBSelectionState(sessionId: id)
        case .run(let id):
            self = SBSelectionState(runId: id)
        case .taskResult(let id):
            self = SBSelectionState(taskResultId: id)
        case .approval(let id):
            self = SBSelectionState(approvalId: id)
        case .operation(let mode, let id):
            self = SBSelectionState(operationMode: mode, operationId: id)
        case .memoryEntry(let id):
            self = SBSelectionState(memoryId: id)
        case .contextPack(let id):
            self = SBSelectionState(packId: id)
        case .searchResult(let id):
            self = SBSelectionState(searchId: id)
        }
    }
}

struct SBSearchPresentationState: Equatable {
    var requestedQuery: String?
    var shouldFocusQuery: Bool
    var requestRevision: Int

    init(requestedQuery: String? = nil, shouldFocusQuery: Bool = false, requestRevision: Int = 0) {
        self.requestedQuery = requestedQuery
        self.shouldFocusQuery = shouldFocusQuery
        self.requestRevision = requestRevision
    }
}

struct SBChatDraftPresentationState: Equatable {
    var requestedDraftText: String?
    var requestRevision: Int

    init(requestedDraftText: String? = nil, requestRevision: Int = 0) {
        self.requestedDraftText = requestedDraftText
        self.requestRevision = requestRevision
    }
}

extension JSONDecoder {
    static func secondBrainDecoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return decoder
    }
}

extension JSONEncoder {
    static func secondBrainEncoder() -> JSONEncoder {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        return encoder
    }
}

import Foundation
import XCTest
@testable import SecondBrainMac

final class MacShellCatalogTests: XCTestCase {
    func testSidebarSectionsUseAgentFirstNavigationOrder() {
        XCTAssertEqual(SBSidebarSection.home.rawValue, "Agent")
        XCTAssertEqual(SBSidebarSection.commandRunner.rawValue, "Terminal")
        XCTAssertEqual(Array(SBSidebarSection.allCases.prefix(4)), [.home, .chat, .commandRunner, .approvals])
        XCTAssertEqual(SBSidebarSection.search.group, .library)
        XCTAssertEqual(SBSidebarSection.settings.group, .system)
        XCTAssertEqual(SBSidebarSection.home.shortcutHint, "Cmd-1")
        XCTAssertEqual(SBSidebarSection.settings.shortcutHint, "Cmd-0")
    }

    func testPaletteFindsCommandAndSection() {
        let commands = PreviewData.commands
        let entries = SBPaletteFilter.entries(
            query: "tasks run",
            actions: [],
            diagnosticsActions: [],
            sections: SBSidebarSection.allCases,
            commands: commands,
            workflows: SBWorkflowShortcut.architectureSpotlight,
            sessions: PreviewData.chatSessions,
            automations: PreviewData.automations,
            integrations: PreviewData.integrations,
            runs: PreviewData.runs,
            packs: PreviewData.contextPacks
        )

        XCTAssertTrue(entries.contains(where: { $0.title.contains("sb tasks run") }))

        let sectionEntries = SBPaletteFilter.entries(
            query: "approvals",
            actions: [],
            diagnosticsActions: [],
            sections: SBSidebarSection.allCases,
            commands: [],
            workflows: [],
            sessions: [],
            automations: [],
            integrations: [],
            runs: [],
            packs: []
        )
        XCTAssertTrue(sectionEntries.contains(where: { $0.title == "Approvals" }))
    }

    func testPaletteFindsArchitectureWorkflowShortcut() {
        let entries = SBPaletteFilter.entries(
            query: "travel plan",
            actions: [],
            diagnosticsActions: [],
            sections: SBSidebarSection.allCases,
            commands: PreviewData.commands,
            workflows: SBWorkflowShortcut.architectureSpotlight,
            sessions: [],
            automations: [],
            integrations: [],
            runs: [],
            packs: []
        )

        XCTAssertTrue(entries.contains(where: { $0.title == "Cognitive Travel Plan" }))
    }

    func testArchitectureSpotlightIncludesKernelSkillsAndAgentic() {
        let shortcuts = SBWorkflowShortcut.architectureSpotlight
        XCTAssertTrue(shortcuts.contains(where: { $0.expectedCommandPath == "sb kernel info" }))
        XCTAssertTrue(shortcuts.contains(where: { $0.expectedCommandPath == "sb skills list" }))
        XCTAssertTrue(shortcuts.contains(where: { $0.expectedCommandPath == "sb agentic plan" }))
        XCTAssertTrue(shortcuts.contains(where: { $0.expectedCommandPath == "sb harness list" }))
        XCTAssertTrue(shortcuts.contains(where: { $0.expectedCommandPath == "sb codex run" }))
    }

    func testArchitectureSpotlightHasUniqueIDs() {
        let ids = SBWorkflowShortcut.architectureSpotlight.map(\.id)
        XCTAssertEqual(Set(ids).count, ids.count)
    }

    func testCommandCatalogDiscoversCapabilitiesAndLabelsPreferredPrefixes() {
        let commands = [
            SBCommand(path: ["sb", "search"], title: "search", description: "", flags: [], riskLevel: .readOnly),
            SBCommand(path: ["sb", "agentic", "plan"], title: "agentic plan", description: "", flags: [], riskLevel: .readOnly),
            SBCommand(path: ["sb", "memory", "stats"], title: "memory stats", description: "", flags: [], riskLevel: .readOnly),
            SBCommand(path: ["sb", "foo"], title: "foo", description: "", flags: [], riskLevel: .readOnly),
        ]

        let prefixes = SBCommandCatalog.discoverCapabilityPrefixes(from: commands, limit: 10)

        XCTAssertEqual(prefixes.prefix(3), ["agentic", "search", "memory"])
        XCTAssertEqual(SBCommandCatalog.capabilityLabel(for: "agentic"), "Plans")
        XCTAssertEqual(SBCommandCatalog.capabilityLabel(for: "ui-schema"), "UI Schema")
        XCTAssertEqual(SBCommandCatalog.capabilityLabel(for: "foo-bar"), "Foo Bar")
    }

    func testCommandCenterCatalogBuildsQuickActionsAndPaletteWorkflowSubset() {
        let actions = SBCommandCenterCatalog.quickActions(
            lastCommand: "sb status",
            hasActiveRun: true
        )

        XCTAssertEqual(
            actions.map(\.kind),
            [.cancelActiveRun, .newChat, .openTerminal, .runLastCommand, .refreshWorkspace]
        )
        XCTAssertEqual(actions.first?.keyboardHint, "Cmd-.")
        XCTAssertEqual(actions.first(where: { $0.kind == .runLastCommand })?.command, "sb status")

        let workflows = SBCommandCenterCatalog.paletteWorkflows(from: PreviewData.commands)
        XCTAssertTrue(workflows.contains(where: { $0.expectedCommandPath == "sb brief" }))
        XCTAssertFalse(workflows.contains(where: { $0.expectedCommandPath == "sb foo" }))
    }

    func testTerminalWorkspaceGuidePrioritizesApprovalBoundaryAndHealthyStartState() {
        let warningDiagnostics = SBServiceDiagnosticsSummary(
            title: "LIVE mode is degraded",
            subtitle: "The daemon is unreachable or the app is relying on local fallback paths.",
            detail: nil,
            tone: .warning
        )
        let blockedGuide = SBTerminalWorkspaceGuide.derive(
            diagnosticsSummary: warningDiagnostics,
            pendingApprovalRequestId: "req_abc",
            isRunning: false,
            workflowCount: 4,
            presetCount: 2
        )

        XCTAssertTrue(blockedGuide.startTitle.contains("approval boundary"))
        XCTAssertTrue(blockedGuide.recoveryDetail.contains("approval"))

        let healthyDiagnostics = SBServiceDiagnosticsSummary(
            title: "LIVE mode is healthy",
            subtitle: "Daemon connectivity and CLI schema look aligned.",
            detail: nil,
            tone: .success
        )
        let healthyGuide = SBTerminalWorkspaceGuide.derive(
            diagnosticsSummary: healthyDiagnostics,
            pendingApprovalRequestId: nil,
            isRunning: false,
            workflowCount: 3,
            presetCount: 1
        )

        XCTAssertEqual(healthyGuide.startTitle, "Start from a workflow, preset, or capability")
        XCTAssertTrue(healthyGuide.libraryDetail.contains("precise CLI control"))
    }

    func testIntentPromptTemplatesCoverScaffoldingClarificationAndSlowTaskContracts() {
        let templates = SBIntentPromptTemplate.desktopAgent

        XCTAssertEqual(templates.map(\.kind), [.scaffold, .clarification, .slowTask, .review])
        XCTAssertTrue(templates[0].prompt.contains("Outcome:"))
        XCTAssertTrue(templates[0].prompt.contains("Delegation boundary:"))
        XCTAssertTrue(templates[2].prompt.contains("Definition of done:"))
        XCTAssertTrue(templates[2].prompt.contains("conceptual breadcrumbs"))
    }

    func testOperatorPulseSummaryPrioritizesBlockedWorkAndHealthyIdleStates() {
        let degradedDiagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: false,
            serviceName: "secondbrain",
            localSchemaVersion: "1",
            daemonSchemaVersion: nil,
            localRootCommand: "sb",
            daemonRootCommand: nil,
            localCommandCount: 12,
            daemonCommandCount: nil,
            schemaSource: "local",
            fallbackReason: "Using fallback",
            warningMessage: nil,
            errorMessage: "Daemon unreachable"
        )

        let blockedSummary = SBOperatorPulseSummary.derive(
            mode: .live,
            diagnostics: degradedDiagnostics,
            activeRun: PreviewData.runs.first(where: { $0.status == .running }),
            pendingApprovalCount: 2,
            runningRunCount: 1,
            daemonControlMessage: "Port 8765 is already in use."
        )
        XCTAssertEqual(blockedSummary.level, .warning)
        XCTAssertEqual(blockedSummary.title, "2 approvals are blocking work")
        XCTAssertEqual(blockedSummary.healthBadgeText, "Daemon Down")
        XCTAssertEqual(blockedSummary.runsBadgeText, "1 Active")
        XCTAssertEqual(blockedSummary.detail, "Port 8765 is already in use.")

        let healthyDiagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: true,
            serviceName: "secondbrain",
            localSchemaVersion: "1",
            daemonSchemaVersion: "1",
            localRootCommand: "sb",
            daemonRootCommand: "sb",
            localCommandCount: 12,
            daemonCommandCount: 12,
            schemaSource: "daemon",
            fallbackReason: nil,
            warningMessage: nil,
            errorMessage: nil
        )

        let healthySummary = SBOperatorPulseSummary.derive(
            mode: .live,
            diagnostics: healthyDiagnostics,
            activeRun: nil,
            pendingApprovalCount: 0,
            runningRunCount: 0,
            daemonControlMessage: nil
        )
        XCTAssertEqual(healthySummary.level, SBConnectivityBanner.Level.info)
        XCTAssertEqual(healthySummary.title, "Workspace ready")
        XCTAssertEqual(healthySummary.healthBadgeText, "Daemon OK")
        XCTAssertEqual(healthySummary.approvalsBadgeText, "No Blocks")
        XCTAssertEqual(healthySummary.runsBadgeText, "Idle")
    }

    func testCommandCenterTriageSummaryPrioritizesBlockedApprovals() {
        let diagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: true,
            serviceName: "secondbrain",
            localSchemaVersion: "1",
            daemonSchemaVersion: "1",
            localRootCommand: "sb",
            daemonRootCommand: "sb",
            localCommandCount: 12,
            daemonCommandCount: 12,
            schemaSource: "daemon",
            fallbackReason: nil,
            warningMessage: nil,
            errorMessage: nil
        )

        let summary = SBCommandCenterTriageSummary.derive(
            operatorPulse: SBOperatorPulseSummary.derive(
                mode: .live,
                diagnostics: diagnostics,
                activeRun: PreviewData.runs.first(where: { $0.status == .running }),
                pendingApprovalCount: 2,
                runningRunCount: 1,
                daemonControlMessage: nil
            ),
            diagnosticsActions: [],
            pendingApprovalCount: 2,
            runningRunCount: 1
        )

        XCTAssertEqual(summary.doNowTitle, "Review 2 blocked approvals")
        XCTAssertTrue(summary.clarifyDetail.contains("preview"))
        XCTAssertTrue(summary.canWaitDetail.contains("Navigation"))
    }

    func testAgentWorkspaceDigestPrioritizesApprovalBoundariesAheadOfActiveRuns() {
        let diagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: true,
            serviceName: "secondbrain",
            localSchemaVersion: "1",
            daemonSchemaVersion: "1",
            localRootCommand: "sb",
            daemonRootCommand: "sb",
            localCommandCount: 12,
            daemonCommandCount: 12,
            schemaSource: "daemon",
            fallbackReason: nil,
            warningMessage: nil,
            errorMessage: nil
        )

        let digest = SBAgentWorkspaceDigest.derive(
            mode: .live,
            diagnostics: diagnostics,
            approvals: PreviewData.approvals,
            runs: PreviewData.runs,
            results: []
        )

        XCTAssertEqual(digest.level, .warning)
        XCTAssertEqual(digest.title, "2 step(s) are waiting for supervision")
        XCTAssertEqual(digest.nextActionTitle, PreviewData.approvals[0].title)
        XCTAssertTrue(digest.contractText.contains("sb tasks run tg_100"))
    }

    func testChatSupervisionSummaryEmphasizesVerificationWhileRunIsActive() {
        let reviewSummary = SBRunCodeReviewSummary(
            files: [SBRunChangedFile(path: "mac/SecondBrainMac/SecondBrainMac/Features/Chat/ChatView.swift", diffText: nil)],
            primaryDiffText: nil,
            sourceEventID: nil,
            sourceEventSummary: nil,
            diffCandidateCount: 0
        )
        let deliverySummary = SBTaskDeliverySummary.derive(
            run: PreviewData.runs[0],
            reviewSummary: reviewSummary,
            repoSnapshot: .empty,
            record: nil,
            assistantSummary: nil
        )

        let summary = SBChatSupervisionSummary.derive(
            sessionTitle: "Fix the chat surface",
            run: PreviewData.runs[0],
            pendingApprovalRequestId: nil,
            reviewSummary: reviewSummary,
            deliverySummary: deliverySummary,
            resultRecord: nil
        )

        XCTAssertEqual(summary.title, "Agent is executing the current plan")
        XCTAssertEqual(summary.intentText, "Fix the chat surface")
        XCTAssertTrue(summary.verificationText.contains("changed file"))
        XCTAssertTrue(summary.interventionText.contains("Interrupt, redirect"))
    }

    func testChatWorkspaceGuideKeepsStartAndApprovalStatesConcise() {
        let emptyReviewSummary = SBRunCodeReviewSummary(
            files: [],
            primaryDiffText: nil,
            sourceEventID: nil,
            sourceEventSummary: nil,
            diffCandidateCount: 0
        )

        let startSummary = SBChatSupervisionSummary(
            title: "Clarify the outcome before execution",
            subtitle: "Good agentic chat starts with intent scaffolding.",
            intentText: "No durable task goal is pinned yet.",
            orchestrationText: "The orchestration layer will stay quiet until needed.",
            verificationText: "Verification becomes easier once the agent leaves a visible trail.",
            interventionText: "Ask for clarifying questions first."
        )

        let startGuide = SBChatWorkspaceGuide.derive(
            supervision: startSummary,
            pendingApprovalRequestId: nil,
            run: nil,
            reviewSummary: emptyReviewSummary,
            resultRecord: nil
        )

        XCTAssertEqual(startGuide.focusTitle, "Start from the outcome")
        XCTAssertTrue(startGuide.composerHint.contains("Outcome"))

        let approvalGuide = SBChatWorkspaceGuide.derive(
            supervision: startSummary,
            pendingApprovalRequestId: "req_123",
            run: nil,
            reviewSummary: emptyReviewSummary,
            resultRecord: nil
        )

        XCTAssertTrue(approvalGuide.focusTitle.contains("Approval"))
        XCTAssertTrue(approvalGuide.nextDetail.contains("runnable command"))
    }

    func testChatWorkspacePresentationKeepsInspectorClosedUnlessBlocked() {
        let emptyReviewSummary = SBRunCodeReviewSummary(
            files: [],
            primaryDiffText: nil,
            sourceEventID: nil,
            sourceEventSummary: nil,
            diffCandidateCount: 0
        )

        let defaultPresentation = SBChatWorkspacePresentation.derive(
            pendingApprovalRequestId: nil,
            run: nil,
            reviewSummary: emptyReviewSummary,
            resultRecord: nil
        )

        XCTAssertEqual(defaultPresentation.statusText, "Ready")
        XCTAssertFalse(defaultPresentation.shouldShowInspectorByDefault)

        let approvalPresentation = SBChatWorkspacePresentation.derive(
            pendingApprovalRequestId: "req_123",
            run: nil,
            reviewSummary: emptyReviewSummary,
            resultRecord: nil
        )

        XCTAssertEqual(approvalPresentation.statusText, "Approval required")
        XCTAssertTrue(approvalPresentation.shouldShowInspectorByDefault)
    }

    func testRunSlowAIDigestBuildsContractBreadcrumbsAndSalvageValue() {
        let events = [
            SBTraceEvent(
                id: "event_1",
                runId: "run_1",
                ts: Date(timeIntervalSince1970: 10),
                kind: "planning",
                summary: "Task graph loaded",
                payloadJson: nil
            ),
            SBTraceEvent(
                id: "event_2",
                runId: "run_1",
                ts: Date(timeIntervalSince1970: 20),
                kind: "retrieval",
                summary: "Context pack compiled",
                payloadJson: nil
            ),
            SBTraceEvent(
                id: "event_3",
                runId: "run_1",
                ts: Date(timeIntervalSince1970: 30),
                kind: "tool_call",
                summary: "apply_patch • ok",
                payloadJson: nil
            ),
        ]
        let reviewSummary = SBRunCodeReviewSummary(
            files: [
                SBRunChangedFile(path: "mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift", diffText: "*** Update File")
            ],
            primaryDiffText: "*** Begin Patch",
            sourceEventID: "event_3",
            sourceEventSummary: "apply_patch • ok",
            diffCandidateCount: 1
        )

        let digest = SBRunSlowAIDigest.derive(
            run: PreviewData.runs[0],
            events: events,
            reviewSummary: reviewSummary,
            resultRecord: nil,
            recoveryActions: [
                SBRunRecoveryAction(kind: .rerun, title: "Rerun", subtitle: "Run again", rawCommand: "sb tasks run tg_100", expectedPath: "sb tasks run")
            ]
        )

        XCTAssertEqual(digest.title, "Run is executing as slow AI")
        XCTAssertTrue(digest.contractText.contains("sb tasks run tg_100"))
        XCTAssertTrue(digest.boundaryText.contains("recovery path"))
        XCTAssertTrue(digest.definitionOfDoneText.contains("changed files"))
        XCTAssertEqual(digest.breadcrumbs.map(\.detail), [
            "Task graph loaded",
            "Context pack compiled",
            "apply_patch • ok",
        ])
        XCTAssertTrue(digest.resumptionText.contains("latest meaningful update"))
        XCTAssertTrue(digest.salvageText.contains("changed file"))
    }

    func testRunCodeReviewSummaryDerivesChangedFilesAndPatchChunksFromTracePayloads() {
        let events = [
            SBTraceEvent(
                id: "event_patch",
                runId: "run_1",
                ts: Date(),
                kind: "tool_call",
                summary: "apply_patch • ok",
                payloadJson: """
                {
                  "tool_name": "apply_patch",
                  "tool_args": {
                    "patch": "*** Begin Patch\\n*** Update File: mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift\\n@@\\n- old\\n+ new\\n*** Update File: docs/ui/04-Screen-Specs.md\\n@@\\n- before\\n+ after\\n*** End Patch"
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
            )
        ]

        let summary = SBRunCodeReviewSummary.derive(from: events)

        XCTAssertTrue(summary.hasChanges)
        XCTAssertEqual(summary.files.map(\.path), [
            "mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift",
            "docs/ui/04-Screen-Specs.md",
        ])
        XCTAssertEqual(summary.sourceEventID, "event_patch")
        XCTAssertEqual(summary.sourceEventSummary, "apply_patch • ok")
        XCTAssertEqual(summary.diffCandidateCount, 1)
        XCTAssertTrue(summary.diffText(for: "mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift")?.contains("*** Update File: mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift") ?? false)
        XCTAssertTrue(summary.diffText(for: "docs/ui/04-Screen-Specs.md")?.contains("*** Update File: docs/ui/04-Screen-Specs.md") ?? false)
    }

    func testWorkspaceFileActionsQuotesGitDiffCommands() {
        XCTAssertEqual(
            SBWorkspaceFileActions.gitDiffCommand(for: "docs/ui/04-Screen-Specs.md"),
            "git diff -- docs/ui/04-Screen-Specs.md"
        )
        XCTAssertEqual(
            SBWorkspaceFileActions.gitDiffCommand(for: "docs/ui/Spec Draft.md"),
            "git diff -- 'docs/ui/Spec Draft.md'"
        )
    }

    func testWorkspaceReviewActionsExposeAcceptRejectAndCommitFlow() {
        let selectedFile = SBRunChangedFile(
            path: "docs/ui/Spec Draft.md",
            diffText: "*** Update File: docs/ui/Spec Draft.md"
        )
        let summary = SBRunCodeReviewSummary(
            files: [
                selectedFile,
                SBRunChangedFile(path: "mac/SecondBrainMac/SecondBrainMac/Features/Chat/ChatView.swift", diffText: nil),
            ],
            primaryDiffText: "*** Begin Patch",
            sourceEventID: "event_1",
            sourceEventSummary: "apply_patch • ok",
            diffCandidateCount: 1
        )

        let actions = SBWorkspaceReviewActions.derive(summary: summary, selectedFile: selectedFile)

        XCTAssertEqual(actions.map(\.kind), [
            .workspaceStatus,
            .reviewSelectedDiff,
            .acceptSelectedEdit,
            .rejectSelectedEdit,
            .acceptReviewedEdits,
            .draftCommit,
        ])
        XCTAssertEqual(actions[2].rawCommand, "git add -- 'docs/ui/Spec Draft.md'")
        XCTAssertEqual(actions[3].rawCommand, "git restore --source=HEAD -- 'docs/ui/Spec Draft.md'")
        XCTAssertEqual(
            actions[4].rawCommand,
            "git add -- 'docs/ui/Spec Draft.md' mac/SecondBrainMac/SecondBrainMac/Features/Chat/ChatView.swift"
        )
        XCTAssertEqual(actions[5].rawCommand, "git commit -m 'Review agent task edits'")
    }

    func testWorkspaceRepoSnapshotParsesPorcelainStatus() {
        let snapshot = SBWorkspaceRepoSnapshot.parse(
            statusOutput: """
            ## main...origin/main [ahead 1]
            M  mac/SecondBrainMac/SecondBrainMac/Features/Chat/ChatView.swift
             M docs/ui/04-Screen-Specs.md
            ?? docs/ui/Spec Draft.md
            R  old/path.swift -> mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift
            """
        )

        XCTAssertEqual(snapshot.branchLabel, "main...origin/main [ahead 1]")
        XCTAssertEqual(snapshot.stagedCount, 2)
        XCTAssertEqual(snapshot.unstagedCount, 1)
        XCTAssertEqual(snapshot.untrackedCount, 1)
        XCTAssertEqual(
            snapshot.file(path: "mac/SecondBrainMac/SecondBrainMac/Features/Runs/RunsView.swift")?.statusLabel,
            "Staged"
        )
        XCTAssertEqual(snapshot.file(path: "docs/ui/Spec Draft.md")?.statusLabel, "Untracked")
        XCTAssertEqual(snapshot.file(path: "docs/ui/04-Screen-Specs.md")?.statusLabel, "Modified")
    }

    func testTaskDeliverySummaryTracksReviewReadyCommittedAndDeliveredStates() {
        let run = SBRun(
            id: "run_1",
            title: "sb task build agent",
            status: .completed,
            startedAt: Date(),
            durationMs: 1200,
            costUsd: 0.42,
            trigger: "chat"
        )
        let reviewSummary = SBRunCodeReviewSummary(
            files: [SBRunChangedFile(path: "mac/SecondBrainMac/SecondBrainMac/Features/Chat/ChatView.swift", diffText: "*** Update File")],
            primaryDiffText: "*** Begin Patch",
            sourceEventID: "event_1",
            sourceEventSummary: "apply_patch • ok",
            diffCandidateCount: 1
        )
        let pendingRepo = SBWorkspaceRepoSnapshot(
            branchLabel: "main",
            files: [
                SBWorkspaceRepoFileState(path: "mac/SecondBrainMac/SecondBrainMac/Features/Chat/ChatView.swift", indexStatus: " ", workTreeStatus: "M"),
            ],
            errorMessage: nil
        )

        let pendingSummary = SBTaskDeliverySummary.derive(
            run: run,
            reviewSummary: reviewSummary,
            repoSnapshot: pendingRepo,
            record: nil,
            assistantSummary: "Ship the chat delivery loop."
        )

        XCTAssertEqual(pendingSummary.status, .reviewPending)
        XCTAssertEqual(pendingSummary.badgeText, "Review")
        XCTAssertTrue(pendingSummary.reviewStateText.contains("Review and stage"))

        let stagedRepo = SBWorkspaceRepoSnapshot(
            branchLabel: "main",
            files: [
                SBWorkspaceRepoFileState(path: "mac/SecondBrainMac/SecondBrainMac/Features/Chat/ChatView.swift", indexStatus: "M", workTreeStatus: " "),
            ],
            errorMessage: nil
        )

        let readySummary = SBTaskDeliverySummary.derive(
            run: run,
            reviewSummary: reviewSummary,
            repoSnapshot: stagedRepo,
            record: nil,
            assistantSummary: "Ship the chat delivery loop."
        )

        XCTAssertEqual(readySummary.status, .ready)
        XCTAssertEqual(readySummary.badgeText, "Ready")

        let committedRecord = SBTaskDeliveryRecord(
            runId: "run_1",
            sessionId: "session_1",
            status: .committed,
            summaryText: "Agent task finalized and committed.",
            commitMessage: "Finalize task delivery loop",
            commitSummary: "[main 1234567] Finalize task delivery loop",
            updatedAt: Date()
        )
        let committedSummary = SBTaskDeliverySummary.derive(
            run: run,
            reviewSummary: reviewSummary,
            repoSnapshot: .empty,
            record: committedRecord,
            assistantSummary: nil
        )

        XCTAssertEqual(committedSummary.status, .committed)
        XCTAssertEqual(committedSummary.commitMessage, "Finalize task delivery loop")
        XCTAssertEqual(committedSummary.checkpoints.first(where: { $0.id == "commit" })?.isComplete, true)

        let deliveredSummary = SBTaskDeliverySummary.derive(
            run: run,
            reviewSummary: reviewSummary,
            repoSnapshot: .empty,
            record: SBTaskDeliveryRecord(
                runId: "run_1",
                sessionId: "session_1",
                status: .delivered,
                summaryText: "Task delivered to the operator.",
                commitMessage: "Finalize task delivery loop",
                commitSummary: "[main 1234567] Finalize task delivery loop",
                updatedAt: Date()
            ),
            assistantSummary: nil
        )

        XCTAssertEqual(deliveredSummary.status, .delivered)
        XCTAssertEqual(deliveredSummary.badgeText, "Delivered")
        XCTAssertEqual(deliveredSummary.checkpoints.last?.isComplete, true)
    }

    func testTaskResultWorkspaceSummaryCapturesPublishedArtifacts() {
        let now = Date()
        let results = [
            SBTaskResultRecord(
                runId: "run_1",
                sessionId: "session_1",
                title: "Ship task delivery loop",
                summaryText: "Task delivered with reviewed repo changes.",
                commitMessage: "Finalize task delivery loop",
                commitSummary: "[main 1234567] Finalize task delivery loop",
                deliveredAt: now,
                changedFileCount: 2,
                changedPaths: ["a.swift", "b.swift"]
            ),
            SBTaskResultRecord(
                runId: "run_2",
                sessionId: nil,
                title: "Refresh background task stream",
                summaryText: "Run completed and was handed off.",
                commitMessage: nil,
                commitSummary: nil,
                deliveredAt: now.addingTimeInterval(-90_000),
                changedFileCount: 0,
                changedPaths: []
            ),
        ]

        let summary = SBTaskResultWorkspaceSummary.derive(from: results, now: now)

        XCTAssertEqual(summary.totalCount, 2)
        XCTAssertEqual(summary.lineageCount, 2)
        XCTAssertEqual(summary.deliveredTodayCount, 1)
        XCTAssertEqual(summary.committedCount, 1)
        XCTAssertEqual(summary.latestTitle, "Ship task delivery loop")
    }

    func testTaskResultLineageSummaryTracksGenerationsAndFallbackSelection() {
        let now = Date()
        let lineage = [
            SBTaskResultRecord(
                runId: "run_1",
                resultId: "result-1",
                lineageId: "session_1",
                generation: 1,
                sessionId: "session_1",
                title: "Ship task delivery loop",
                summaryText: "First publish.",
                commitMessage: nil,
                commitSummary: nil,
                deliveredAt: now.addingTimeInterval(-300),
                changedFileCount: 1,
                changedPaths: ["a.swift"]
            ),
            SBTaskResultRecord(
                runId: "run_1",
                resultId: "result-2",
                lineageId: "session_1",
                generation: 2,
                parentResultId: "result-1",
                sessionId: "session_1",
                title: "Ship task delivery loop",
                summaryText: "Second publish.",
                commitMessage: "Finalize publish flow",
                commitSummary: nil,
                deliveredAt: now,
                changedFileCount: 2,
                changedPaths: ["a.swift", "b.swift"]
            ),
        ]

        let summary = SBTaskResultLineageSummary.derive(from: lineage, selectedResultId: "result-1")

        XCTAssertEqual(summary.selectedResultId, "result-1")
        XCTAssertEqual(summary.latestResultId, "result-2")
        XCTAssertEqual(summary.previousResultId, nil)
        XCTAssertEqual(summary.totalCount, 2)
        XCTAssertEqual(summary.selectedGeneration, 1)
        XCTAssertEqual(summary.latestGeneration, 2)
        XCTAssertTrue(summary.hasMultipleGenerations)
        XCTAssertEqual(summary.historyLabel, "v1 of 2")
    }

    func testTaskResultProvenanceSnapshotDerivesTraceCountsAndArtifactLocations() {
        let run = SBRun(
            id: "run_42",
            title: "sb tasks run tg_200",
            status: .completed,
            startedAt: Date(),
            durationMs: 1_000,
            costUsd: nil,
            trigger: "daemon"
        )
        let events = [
            SBTraceEvent(
                id: "event-1",
                runId: "run_42",
                ts: Date(),
                kind: "tool_call",
                summary: "apply_patch • completed",
                payloadJson: #"{"patch":"*** Begin Patch\n*** Update File: mac/SecondBrainMac/SecondBrainMac/Core/State/AppState.swift\n@@\n-foo\n+bar\n*** End Patch","artifacts":["docs/ui/04-Screen-Specs.md"]}"#
            ),
            SBTraceEvent(
                id: "event-2",
                runId: "run_42",
                ts: Date().addingTimeInterval(1),
                kind: "trace",
                summary: "completed",
                payloadJson: nil
            ),
        ]
        let reviewSummary = SBRunCodeReviewSummary.derive(from: events)

        let provenance = SBTaskResultProvenanceSnapshot.derive(
            run: run,
            events: events,
            reviewSummary: reviewSummary,
            workspacePath: "/opt/SecondBrain"
        )

        XCTAssertEqual(provenance.sourceEventID, "event-1")
        XCTAssertEqual(provenance.sourceEventKind, "tool_call")
        XCTAssertEqual(provenance.traceEventCount, 2)
        XCTAssertEqual(provenance.toolCallCount, 1)
        XCTAssertEqual(
            provenance.artifactDirectoryPath,
            "/opt/SecondBrain/brain/state/runs/run_42"
        )
        XCTAssertTrue(provenance.artifactPaths.contains("mac/SecondBrainMac/SecondBrainMac/Core/State/AppState.swift"))
        XCTAssertTrue(provenance.artifactPaths.contains("docs/ui/04-Screen-Specs.md"))
    }

    func testTaskResultBriefDerivesStructuredMarkdownAndArtifactName() {
        let record = SBTaskResultRecord(
            runId: "run_42",
            resultId: "result_42",
            lineageId: "session_42",
            generation: 2,
            parentResultId: "result_41",
            sessionId: "session_42",
            title: "Ship desktop task result export",
            summaryText: "Export a durable markdown handoff brief for delivered tasks.",
            commitMessage: "Export task result brief",
            commitSummary: nil,
            deliveredAt: Date(timeIntervalSince1970: 1_715_000_000),
            changedFileCount: 2,
            changedPaths: [
                "mac/SecondBrainMac/SecondBrainMac/Core/State/AppState.swift",
                "docs/ui/04-Screen-Specs.md",
            ],
            triggerLabel: "chat",
            sourceEventID: "event_42",
            sourceEventKind: "tool_call",
            sourceEventSummary: "apply_patch • completed",
            traceEventCount: 5,
            toolCallCount: 2,
            artifactDirectoryPath: "/tmp/run_42",
            artifactPaths: ["docs/ui/04-Screen-Specs.md"],
            briefArtifactPath: "/tmp/run_42/published-result-v2.md",
            manifestArtifactPath: "/tmp/run_42/published-result-v2.json"
        )

        let brief = SBTaskResultBrief.derive(
            record: record,
            lineageSummary: SBTaskResultLineageSummary.derive(from: [record], selectedResultId: record.resultId),
            deliveredDate: "May 8, 2024 at 10:13 AM"
        )

        XCTAssertEqual(brief.artifactFileName, "published-result-v2.md")
        XCTAssertEqual(brief.artifactPath, "/tmp/run_42/published-result-v2.md")
        XCTAssertTrue(brief.markdown.contains("# Ship desktop task result export"))
        XCTAssertTrue(brief.markdown.contains("- Result: v2"))
        XCTAssertTrue(brief.markdown.contains("- Commit: Export task result brief"))
        XCTAssertTrue(brief.markdown.contains("## Changed Paths"))
        XCTAssertTrue(brief.markdown.contains("## Artifacts"))
    }

    func testTaskResultArtifactManifestDerivesStructuredJSONAndArtifactName() {
        let record = SBTaskResultRecord(
            runId: "run_9",
            resultId: "result_9",
            lineageId: "session_9",
            generation: 3,
            parentResultId: "result_8",
            sessionId: "session_9",
            title: "Publish result package manifest",
            summaryText: "Persist a machine-readable result manifest beside the markdown brief.",
            commitMessage: "Publish result package manifest",
            commitSummary: "[main abc1234] Publish result package manifest",
            deliveredAt: Date(timeIntervalSince1970: 1_715_100_000),
            changedFileCount: 1,
            changedPaths: ["mac/SecondBrainMac/SecondBrainMac/Core/Models/Models.swift"],
            triggerLabel: "daemon",
            sourceEventID: "event_9",
            sourceEventKind: "tool_call",
            sourceEventSummary: "write manifest • completed",
            traceEventCount: 7,
            toolCallCount: 3,
            artifactDirectoryPath: "/tmp/run_9",
            artifactPaths: ["brain/state/runs/run_9/output.txt"],
            briefArtifactPath: "/tmp/run_9/published-result-v3.md",
            manifestArtifactPath: "/tmp/run_9/published-result-v3.json",
            lineageArtifactPath: "/tmp/run_9/published-result-lineage.json"
        )

        let manifest = SBTaskResultArtifactManifest.derive(
            record: record,
            lineageSummary: SBTaskResultLineageSummary.derive(from: [record], selectedResultId: record.resultId)
        )

        XCTAssertEqual(SBTaskResultArtifactManifest.artifactFileName(generation: 3), "published-result-v3.json")
        XCTAssertEqual(manifest.historyLabel, "v3")
        XCTAssertEqual(manifest.manifestArtifactPath, "/tmp/run_9/published-result-v3.json")
        XCTAssertEqual(manifest.briefArtifactPath, "/tmp/run_9/published-result-v3.md")
        XCTAssertEqual(manifest.lineageArtifactPath, "/tmp/run_9/published-result-lineage.json")
        let manifestText = manifest.jsonText()
        XCTAssertTrue(manifestText?.contains("\"resultId\" : \"result_9\"") ?? false)
        XCTAssertTrue(manifestText?.contains("\"historyLabel\" : \"v3\"") ?? false)
    }

    func testTaskResultLineageArtifactManifestTracksLatestGenerationAndHistory() {
        let older = SBTaskResultRecord(
            runId: "run_10",
            resultId: "result_10",
            lineageId: "session_10",
            generation: 1,
            parentResultId: nil,
            sessionId: "session_10",
            title: "First publish",
            summaryText: "Initial result export.",
            commitMessage: nil,
            commitSummary: nil,
            deliveredAt: Date(timeIntervalSince1970: 1_715_300_000),
            changedFileCount: 1,
            changedPaths: ["a.swift"],
            triggerLabel: "chat",
            sourceEventID: "event_10",
            sourceEventKind: "tool_call",
            sourceEventSummary: "publish_result • completed",
            traceEventCount: 4,
            toolCallCount: 2,
            artifactDirectoryPath: "/tmp/run_10",
            artifactPaths: ["artifact-a.txt"],
            briefArtifactPath: "/tmp/run_10/published-result-v1.md",
            manifestArtifactPath: "/tmp/run_10/published-result-v1.json",
            lineageArtifactPath: "/tmp/run_10/published-result-lineage.json"
        )
        let latest = SBTaskResultRecord(
            runId: "run_10",
            resultId: "result_11",
            lineageId: "session_10",
            generation: 2,
            parentResultId: "result_10",
            sessionId: "session_10",
            title: "Second publish",
            summaryText: "Follow-up result export.",
            commitMessage: "Ship lineage export",
            commitSummary: nil,
            deliveredAt: Date(timeIntervalSince1970: 1_715_300_600),
            changedFileCount: 2,
            changedPaths: ["a.swift", "b.swift"],
            triggerLabel: "daemon",
            sourceEventID: "event_11",
            sourceEventKind: "tool_call",
            sourceEventSummary: "publish_result • follow-up",
            traceEventCount: 6,
            toolCallCount: 3,
            artifactDirectoryPath: "/tmp/run_10",
            artifactPaths: ["artifact-a.txt", "artifact-b.txt"],
            briefArtifactPath: "/tmp/run_10/published-result-v2.md",
            manifestArtifactPath: "/tmp/run_10/published-result-v2.json",
            lineageArtifactPath: "/tmp/run_10/published-result-lineage.json"
        )

        let manifest = SBTaskResultLineageArtifactManifest.derive(
            lineage: [older, latest],
            selectedResultId: latest.resultId
        )

        XCTAssertEqual(SBTaskResultLineageArtifactManifest.artifactFileName(), "published-result-lineage.json")
        XCTAssertEqual(manifest?.latestResultId, latest.resultId)
        XCTAssertEqual(manifest?.latestGeneration, 2)
        XCTAssertEqual(manifest?.historyLabel, "v2 of 2")
        XCTAssertEqual(manifest?.results.map(\.resultId), [latest.resultId, older.resultId])
        XCTAssertEqual(manifest?.lineageArtifactPath, "/tmp/run_10/published-result-lineage.json")
        XCTAssertTrue(manifest?.jsonText()?.contains("\"latestGeneration\" : 2") ?? false)
    }

    func testTaskResultPackageSummaryIncludesSharedAssetsAndLabels() {
        let record = SBTaskResultRecord(
            runId: "run_pkg",
            resultId: "result_pkg",
            lineageId: "session_pkg",
            generation: 2,
            parentResultId: "result_pkg_1",
            sessionId: "session_pkg",
            title: "Package a delivered task",
            summaryText: "Bundle artifact directory, brief, and manifest under one shared summary.",
            commitMessage: "Package delivered task",
            commitSummary: nil,
            deliveredAt: Date(timeIntervalSince1970: 1_715_200_000),
            changedFileCount: 3,
            changedPaths: ["a.swift", "b.swift", "docs/result.md"],
            triggerLabel: "chat",
            sourceEventID: "event_pkg",
            sourceEventKind: "tool_call",
            sourceEventSummary: "publish_result • completed",
            traceEventCount: 9,
            toolCallCount: 4,
            artifactDirectoryPath: "/tmp/run_pkg",
            artifactPaths: ["docs/result.md", "docs/result.json"],
            briefArtifactPath: "/tmp/run_pkg/published-result-v2.md",
            manifestArtifactPath: "/tmp/run_pkg/published-result-v2.json",
            lineageArtifactPath: "/tmp/run_pkg/published-result-lineage.json"
        )
        let lineageSummary = SBTaskResultLineageSummary.derive(from: [record], selectedResultId: record.resultId)
        let packageSummary = SBTaskResultPackageSummary.derive(
            record: record,
            lineageSummary: lineageSummary,
            brief: SBTaskResultBrief.derive(record: record, lineageSummary: lineageSummary),
            manifest: SBTaskResultArtifactManifest.derive(record: record, lineageSummary: lineageSummary),
            lineageManifest: SBTaskResultLineageArtifactManifest.derive(lineage: [record], selectedResultId: record.resultId)
        )

        XCTAssertEqual(packageSummary.versionLabel, "v2")
        XCTAssertEqual(packageSummary.traceLabel, "9 events • 4 tools")
        XCTAssertEqual(packageSummary.sourceKindLabel, "Tool Call")
        XCTAssertEqual(packageSummary.changedFileCount, 3)
        XCTAssertEqual(packageSummary.artifactCount, 2)
        XCTAssertEqual(packageSummary.assets.map(\.kind), [.artifactDirectory, .brief, .manifest, .lineageManifest])
        XCTAssertEqual(packageSummary.assets.first?.detailText, "2 paths")
        XCTAssertTrue(packageSummary.assets.contains(where: { $0.path == "/tmp/run_pkg/published-result-v2.md" }))
        XCTAssertTrue(packageSummary.assets.contains(where: { $0.path == "/tmp/run_pkg/published-result-v2.json" }))
        XCTAssertTrue(packageSummary.assets.contains(where: { $0.path == "/tmp/run_pkg/published-result-lineage.json" }))
    }

    func testTaskResultRecoveryActionsExposeRerunReplayAndTaskResumePaths() {
        let commands = [
            SBCommand(path: ["sb", "tasks", "run"], title: "Tasks Run", description: "", flags: [], riskLevel: .medium),
            SBCommand(path: ["sb", "tasks", "status"], title: "Tasks Status", description: "", flags: [], riskLevel: .readOnly),
            SBCommand(path: ["sb", "tasks", "resume"], title: "Tasks Resume", description: "", flags: [], riskLevel: .medium),
            SBCommand(path: ["sb", "traces", "replay"], title: "Traces Replay", description: "", flags: [], riskLevel: .medium),
        ]
        let record = SBTaskResultRecord(
            runId: "run_resume",
            resultId: "result_resume",
            lineageId: "session_resume",
            generation: 2,
            parentResultId: "result_resume_1",
            sessionId: "session_resume",
            title: "sb tasks run tg_100 --approve-plan",
            summaryText: "Resume-ready delivered result.",
            commitMessage: nil,
            commitSummary: nil,
            deliveredAt: Date(),
            changedFileCount: 1,
            changedPaths: ["mac/SecondBrainMac/SecondBrainMac/Core/Models/Models.swift"]
        )

        let actions = SBTaskResultRecoveryAction.derive(for: record, availableCommands: commands)

        XCTAssertEqual(actions.map(\.kind), [.rerun, .replayTrace, .taskStatus, .taskResume])
        XCTAssertEqual(actions.first?.expectedPath, "sb tasks run")
        XCTAssertEqual(actions[1].rawCommand, "sb traces replay run_resume")
        XCTAssertEqual(actions[2].rawCommand, "sb tasks status tg_100")
        XCTAssertEqual(actions[3].rawCommand, "sb tasks resume tg_100")
    }

    func testWorkspaceNoticeDerivesDaemonOutageAndHealthyLiveRefreshWarnings() {
        let degradedDiagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: false,
            serviceName: "secondbrain",
            localSchemaVersion: "1",
            daemonSchemaVersion: nil,
            localRootCommand: "sb",
            daemonRootCommand: nil,
            localCommandCount: 12,
            daemonCommandCount: nil,
            schemaSource: "local",
            fallbackReason: "Using fallback",
            warningMessage: nil,
            errorMessage: "Daemon unreachable"
        )

        let outageNotice = SBWorkspaceNotice.derive(
            mode: .live,
            diagnostics: degradedDiagnostics,
            liveErrorMessage: "Connection refused"
        )
        XCTAssertEqual(outageNotice?.level, .error)
        XCTAssertEqual(outageNotice?.title, "LIVE daemon is unavailable")
        XCTAssertEqual(outageNotice?.detail, "Connection refused")

        let healthyDiagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: true,
            serviceName: "secondbrain",
            localSchemaVersion: "1",
            daemonSchemaVersion: "1",
            localRootCommand: "sb",
            daemonRootCommand: "sb",
            localCommandCount: 12,
            daemonCommandCount: 12,
            schemaSource: "daemon",
            fallbackReason: nil,
            warningMessage: nil,
            errorMessage: nil
        )

        let warningNotice = SBWorkspaceNotice.derive(
            mode: .live,
            diagnostics: healthyDiagnostics,
            liveErrorMessage: "Timed out while fetching runs"
        )
        XCTAssertEqual(warningNotice?.level, .warning)
        XCTAssertEqual(warningNotice?.title, "Workspace refresh needs retry")
        XCTAssertEqual(warningNotice?.detail, "Timed out while fetching runs")
        XCTAssertNil(
            SBWorkspaceNotice.derive(
                mode: .mock,
                diagnostics: healthyDiagnostics,
                liveErrorMessage: "Ignored in mock mode"
            )
        )
    }

    func testPaletteIncludesQuickActionsAndDiagnosticsRecoveryEntries() {
        let entries = SBPaletteFilter.entries(
            query: "daemon",
            actions: SBCommandCenterCatalog.quickActions(lastCommand: "sb status", hasActiveRun: false),
            diagnosticsActions: [
                SBServiceDiagnosticsAction(
                    kind: .startDaemon,
                    title: "Start Daemon",
                    subtitle: "Launch the daemon",
                    rawCommand: "sb serve",
                    expectedPath: "sb serve"
                ),
            ],
            sections: SBSidebarSection.allCases,
            commands: [],
            workflows: [],
            sessions: [],
            automations: [],
            integrations: [],
            runs: [],
            packs: []
        )

        XCTAssertTrue(entries.contains(where: {
            if case .diagnosticsAction = $0.kind { return true }
            return false
        }))
        XCTAssertTrue(entries.contains(where: {
            if case .action(let action) = $0.kind { return action.kind == .refreshWorkspace }
            return false
        }))
    }

    func testPaletteIncludesPublishedTaskResults() {
        let entries = SBPaletteFilter.entries(
            query: "delivery loop",
            actions: [],
            diagnosticsActions: [],
            sections: SBSidebarSection.allCases,
            commands: [],
            workflows: [],
            sessions: [],
            automations: [],
            integrations: [],
            runs: [],
            results: [
                SBTaskResultRecord(
                    runId: "run_1",
                    sessionId: "session_1",
                    title: "Finalize delivery loop",
                    summaryText: "Published result for the desktop agent delivery loop.",
                    commitMessage: "Finalize delivery loop",
                    commitSummary: nil,
                    deliveredAt: Date(),
                    changedFileCount: 2,
                    changedPaths: ["ChatView.swift", "RunsView.swift"],
                    triggerLabel: "chat",
                    sourceEventSummary: "apply_patch • ok"
                ),
            ],
            packs: []
        )

        XCTAssertTrue(entries.contains(where: {
            if case .result(let result) = $0.kind {
                return result.runId == "run_1"
            }
            return false
        }))
    }

    func testPaletteIncludesAutomationAndIntegrationEntities() {
        let automationEntries = SBPaletteFilter.entries(
            query: "nightly sync",
            actions: [],
            diagnosticsActions: [],
            sections: SBSidebarSection.allCases,
            commands: [],
            workflows: [],
            sessions: [],
            automations: PreviewData.automations,
            integrations: PreviewData.integrations,
            runs: [],
            packs: []
        )

        XCTAssertTrue(automationEntries.contains(where: {
            if case .automation(let automation) = $0.kind {
                return automation.id == "auto_2"
            }
            return false
        }))

        let integrationEntries = SBPaletteFilter.entries(
            query: "owner/repo",
            actions: [],
            diagnosticsActions: [],
            sections: SBSidebarSection.allCases,
            commands: [],
            workflows: [],
            sessions: [],
            automations: PreviewData.automations,
            integrations: PreviewData.integrations,
            runs: [],
            packs: []
        )

        XCTAssertTrue(integrationEntries.contains(where: {
            if case .integration(let integration) = $0.kind {
                return integration.id == "int_2"
            }
            return false
        }))
    }

    func testDeepLinkRouterParsesEntityAndSectionRoutes() {
        XCTAssertEqual(
            DeepLinkRouter.parse(URL(string: "secondbrain://open?type=approval&id=approval-9")!),
            .approval("approval-9")
        )
        XCTAssertEqual(
            DeepLinkRouter.parse(URL(string: "secondbrain://runs/run-7")!),
            .run("run-7")
        )
        XCTAssertEqual(
            DeepLinkRouter.parse(URL(string: "secondbrain://memory/mem-4")!),
            .memoryEntry("mem-4")
        )
        XCTAssertEqual(
            DeepLinkRouter.parse(URL(string: "secondbrain://operations/sessionAutomations/auto-4")!),
            .operation(mode: .sessionAutomations, id: "auto-4")
        )
        XCTAssertEqual(
            DeepLinkRouter.parse(URL(string: "secondbrain://settings")!),
            .section(.settings)
        )
        XCTAssertEqual(
            DeepLinkRouter.parse(URL(string: "secondbrain://new-chat")!),
            .newChat
        )
    }

    func testDeepLinkRouterBuildsCanonicalLinksForRoutes() {
        XCTAssertEqual(
            DeepLinkRouter.string(for: .run("run 7")),
            "secondbrain://runs/run%207"
        )
        XCTAssertEqual(
            DeepLinkRouter.string(for: .memoryEntry("mem 4")),
            "secondbrain://memory/mem%204"
        )
        XCTAssertEqual(
            DeepLinkRouter.string(for: .contextPack("pack-3")),
            "secondbrain://context-packs/pack-3"
        )
        XCTAssertEqual(
            DeepLinkRouter.string(for: .operation(mode: .workflowAutomations, id: "auto 4")),
            "secondbrain://operations/workflowAutomations/auto%204"
        )
        XCTAssertEqual(
            DeepLinkRouter.string(for: .section(.settings)),
            "secondbrain://settings"
        )
        XCTAssertEqual(
            DeepLinkRouter.string(for: .newChat),
            "secondbrain://new-chat"
        )
        XCTAssertEqual(
            DeepLinkRouter.taskResultString(resultId: "result 7"),
            "secondbrain://results/result%207"
        )
    }

    func testDeepLinkRouterExtractsSearchQueryFromSearchLinks() {
        XCTAssertEqual(
            DeepLinkRouter.searchQuery(from: URL(string: "secondbrain://search?q=memory%20stats")!),
            "memory stats"
        )
        XCTAssertNil(
            DeepLinkRouter.searchQuery(from: URL(string: "secondbrain://runs/run-7?q=ignored")!)
        )
    }

    func testDeepLinkRouterParsesPublishedResultLinksAsTaskResults() {
        XCTAssertEqual(
            DeepLinkRouter.parse(URL(string: "secondbrain://results/result-7")!),
            .taskResult("result-7")
        )
    }

    @MainActor
    func testAppStateNavigationClearsCrossSurfaceSelectionForEntityRoutes() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            XCTFail("Expected isolated defaults suite")
            return
        }
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let appState = AppState(defaults: defaults)
        appState.selection = SBSelectionState(
            sessionId: "session-1",
            runId: "run-1",
            approvalId: "approval-1",
            operationMode: .integrations,
            operationId: "integration-1",
            packId: "pack-1",
            searchId: "search-1"
        )

        appState.navigate(to: .run("run-2"))

        XCTAssertEqual(appState.selectedSidebarSection, .runs)
        XCTAssertEqual(appState.selection, SBSelectionState(runId: "run-2"))

        appState.navigate(to: .section(.settings))

        XCTAssertEqual(appState.selectedSidebarSection, .settings)
        XCTAssertEqual(appState.selection, SBSelectionState(runId: "run-2"))

        appState.beginNewChat()

        XCTAssertEqual(appState.selectedSidebarSection, .chat)
        XCTAssertEqual(appState.selection, SBSelectionState())

        appState.navigate(to: .operation(mode: .backgroundSessions, id: "session-bg-1"))

        XCTAssertEqual(appState.selectedSidebarSection, .operations)
        XCTAssertEqual(
            appState.selection,
            SBSelectionState(operationMode: .backgroundSessions, operationId: "session-bg-1")
        )

        appState.navigate(to: .contextPack("pack-2"))

        XCTAssertEqual(appState.selectedSidebarSection, .contextPacks)
        XCTAssertEqual(appState.selection, SBSelectionState(packId: "pack-2"))
        XCTAssertEqual(appState.contextPackSurface, .sharedReadOnly)

        appState.navigate(to: .section(.contextPacks))

        XCTAssertEqual(appState.selectedSidebarSection, .contextPacks)
        XCTAssertEqual(appState.selection, SBSelectionState(packId: "pack-2"))
        XCTAssertEqual(appState.contextPackSurface, .nativeEditor)

        appState.openContextPackEditor(packId: "pack-3")

        XCTAssertEqual(appState.selectedSidebarSection, .contextPacks)
        XCTAssertEqual(appState.selection.packId, "pack-3")
        XCTAssertEqual(appState.contextPackSurface, .nativeEditor)
    }

    @MainActor
    func testAppStateOpenSearchStoresQueryAndFocusRequest() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            XCTFail("Expected isolated defaults suite")
            return
        }
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let appState = AppState(defaults: defaults)

        appState.openSearch(query: "incident review", focusQuery: true)

        XCTAssertEqual(appState.selectedSidebarSection, .search)
        XCTAssertEqual(appState.searchPresentation.requestedQuery, "incident review")
        XCTAssertTrue(appState.searchPresentation.shouldFocusQuery)
        XCTAssertEqual(appState.searchPresentation.requestRevision, 1)

        appState.consumeSearchPresentationRequest(clearQuery: true)

        XCTAssertNil(appState.searchPresentation.requestedQuery)
        XCTAssertFalse(appState.searchPresentation.shouldFocusQuery)
    }

    @MainActor
    func testAppStatePersistsTaskDeliveryRecordsAcrossRelaunch() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            XCTFail("Expected isolated defaults suite")
            return
        }
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let appState = AppState(defaults: defaults)
        appState.markTaskReady(
            runId: "run_1",
            sessionId: "session_1",
            summaryText: "Task is ready for review.",
            commitMessage: "Finalize delivery loop"
        )
        appState.noteTaskCommit(
            runId: "run_1",
            sessionId: "session_1",
            summaryText: "Task is ready for review.",
            commitMessage: "Finalize delivery loop",
            commitSummary: "[main 1234567] Finalize delivery loop"
        )
        appState.markTaskDelivered(
            runId: "run_1",
            sessionId: "session_1",
            summaryText: "Task delivered to the operator."
        )

        let reloaded = AppState(defaults: defaults)
        let record = reloaded.taskDeliveryRecord(for: "run_1")

        XCTAssertEqual(record?.status, .delivered)
        XCTAssertEqual(record?.sessionId, "session_1")
        XCTAssertEqual(record?.summaryText, "Task delivered to the operator.")
        XCTAssertEqual(record?.commitMessage, "Finalize delivery loop")
        XCTAssertEqual(record?.commitSummary, "[main 1234567] Finalize delivery loop")
    }

    @MainActor
    func testAppStatePersistsTaskResultsAndReopensPublishedArtifacts() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            XCTFail("Expected isolated defaults suite")
            return
        }
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let workspaceURL = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try? FileManager.default.createDirectory(at: workspaceURL, withIntermediateDirectories: true, attributes: nil)
        defer { try? FileManager.default.removeItem(at: workspaceURL) }

        let appState = AppState(defaults: defaults)
        appState.workspacePath = workspaceURL.path
        let run = SBRun(
            id: "run_1",
            title: "sb tasks run tg_100",
            status: .completed,
            startedAt: Date(),
            durationMs: 1200,
            costUsd: 0.25,
            trigger: "chat"
        )
        let reviewSummary = SBRunCodeReviewSummary(
            files: [SBRunChangedFile(path: "mac/SecondBrainMac/SecondBrainMac/Features/Home/HomeView.swift", diffText: nil)],
            primaryDiffText: nil,
            sourceEventID: nil,
            sourceEventSummary: nil,
            diffCandidateCount: 0
        )

        appState.noteTaskCommit(
            runId: "run_1",
            sessionId: "session_1",
            summaryText: "Delivered task outcome.",
            commitMessage: "Finalize publish flow",
            commitSummary: "[main 1234567] Finalize publish flow"
        )
        appState.publishTaskResult(
            run: run,
            sessionId: "session_1",
            summaryText: "Delivered task outcome.",
            deliveryRecord: appState.taskDeliveryRecord(for: "run_1"),
            reviewSummary: reviewSummary,
            events: [],
            workspacePath: workspaceURL.path
        )

        let reloaded = AppState(defaults: defaults)
        let record = reloaded.taskResultRecord(for: "run_1")
        XCTAssertEqual(record?.title, "sb tasks run tg_100")
        XCTAssertEqual(record?.commitMessage, "Finalize publish flow")
        XCTAssertEqual(record?.changedFileCount, 1)
        XCTAssertTrue(record?.briefArtifactPath?.hasSuffix("published-result-v1.md") ?? false)
        XCTAssertTrue(record?.manifestArtifactPath?.hasSuffix("published-result-v1.json") ?? false)
        XCTAssertTrue(record?.lineageArtifactPath?.hasSuffix("published-result-lineage.json") ?? false)
        if let briefArtifactPath = record?.briefArtifactPath {
            let markdown = try? String(contentsOfFile: briefArtifactPath, encoding: .utf8)
            XCTAssertTrue(markdown?.contains("Delivered task outcome.") ?? false)
            XCTAssertTrue(markdown?.contains("Finalize publish flow") ?? false)
        } else {
            XCTFail("Expected exported result brief path")
        }
        if let manifestArtifactPath = record?.manifestArtifactPath {
            let manifest = try? String(contentsOfFile: manifestArtifactPath, encoding: .utf8)
            XCTAssertTrue(manifest?.contains("\"resultId\"") ?? false)
            XCTAssertTrue(manifest?.contains("\"briefArtifactPath\"") ?? false)
        } else {
            XCTFail("Expected exported result manifest path")
        }
        if let lineageArtifactPath = record?.lineageArtifactPath {
            let lineage = try? String(contentsOfFile: lineageArtifactPath, encoding: .utf8)
            XCTAssertTrue(lineage?.contains("\"latestGeneration\" : 1") ?? false)
            XCTAssertTrue(lineage?.contains("\"latestResultId\"") ?? false)
        } else {
            XCTFail("Expected exported result lineage path")
        }

        if let record {
            reloaded.openTaskResult(record)
            XCTAssertEqual(reloaded.selectedSidebarSection, .chat)
            XCTAssertEqual(reloaded.selection.sessionId, "session_1")
            XCTAssertEqual(reloaded.selection.runId, "run_1")
            XCTAssertEqual(reloaded.selection.taskResultId, record.resultId)
        } else {
            XCTFail("Expected persisted task result record")
        }
    }

    @MainActor
    func testAppStatePublishesMultipleTaskResultGenerationsWithoutOverwritingHistory() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            XCTFail("Expected isolated defaults suite")
            return
        }
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let workspaceURL = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try? FileManager.default.createDirectory(at: workspaceURL, withIntermediateDirectories: true, attributes: nil)
        defer { try? FileManager.default.removeItem(at: workspaceURL) }

        let appState = AppState(defaults: defaults)
        appState.workspacePath = workspaceURL.path
        let run = SBRun(
            id: "run_1",
            title: "sb tasks run tg_100",
            status: .completed,
            startedAt: Date(),
            durationMs: 2_400,
            costUsd: nil,
            trigger: "automation"
        )
        let reviewSummary = SBRunCodeReviewSummary(
            files: [SBRunChangedFile(path: "mac/SecondBrainMac/SecondBrainMac/Core/State/AppState.swift", diffText: "@@ -1 +1 @@")],
            primaryDiffText: "@@ -1 +1 @@",
            sourceEventID: "tool-1",
            sourceEventSummary: "apply_patch • completed",
            diffCandidateCount: 1
        )

        appState.markTaskDelivered(
            runId: "run_1",
            sessionId: "session_1",
            summaryText: "Delivered task outcome."
        )
        appState.publishTaskResult(
            run: run,
            sessionId: "session_1",
            summaryText: "Delivered task outcome.",
            deliveryRecord: appState.taskDeliveryRecord(for: "run_1"),
            reviewSummary: reviewSummary,
            events: [],
            workspacePath: workspaceURL.path
        )
        appState.publishTaskResult(
            run: run,
            sessionId: "session_1",
            summaryText: "Delivered task outcome with follow-up.",
            deliveryRecord: appState.taskDeliveryRecord(for: "run_1"),
            reviewSummary: reviewSummary,
            events: [],
            workspacePath: workspaceURL.path
        )

        let latest = appState.taskResultRecord(for: "run_1")
        let lineage = appState.taskResultLineage(for: latest)

        XCTAssertEqual(lineage.count, 2)
        XCTAssertEqual(latest?.generation, 2)
        XCTAssertEqual(latest?.parentResultId, lineage.dropFirst().first?.resultId)
        XCTAssertEqual(appState.recentTaskResults(headsOnly: true).count, 1)
        XCTAssertTrue(lineage.contains(where: { $0.briefArtifactPath?.hasSuffix("published-result-v1.md") ?? false }))
        XCTAssertTrue(lineage.contains(where: { $0.briefArtifactPath?.hasSuffix("published-result-v2.md") ?? false }))
        XCTAssertTrue(lineage.contains(where: { $0.manifestArtifactPath?.hasSuffix("published-result-v1.json") ?? false }))
        XCTAssertTrue(lineage.contains(where: { $0.manifestArtifactPath?.hasSuffix("published-result-v2.json") ?? false }))
        XCTAssertTrue(lineage.allSatisfy { $0.lineageArtifactPath?.hasSuffix("published-result-lineage.json") ?? false })
        if let lineageArtifactPath = latest?.lineageArtifactPath {
            let lineageManifest = try? String(contentsOfFile: lineageArtifactPath, encoding: .utf8)
            XCTAssertTrue(lineageManifest?.contains("\"latestGeneration\" : 2") ?? false)
            XCTAssertTrue(lineageManifest?.contains("\"historyLabel\" : \"v2 of 2\"") ?? false)
        } else {
            XCTFail("Expected lineage artifact path")
        }
    }

    func testChatWorkflowCatalogOnlyReturnsDiscoveredSlashShortcuts() {
        let commands = [
            SBChatSlashCommand(name: "brief", group: "Session", description: "", example: "/brief"),
            SBChatSlashCommand(name: "memory", group: "Knowledge", description: "", example: "/memory list"),
            SBChatSlashCommand(name: "meeting-flow", group: "Agents", description: "", example: "/meeting-flow"),
        ]

        let shortcuts = SBChatWorkflowCatalog.availableShortcuts(from: commands)

        XCTAssertEqual(shortcuts.map(\.title), ["Ask My Life Brief", "Memory List", "Meeting Flow"])
        XCTAssertFalse(shortcuts.contains(where: { $0.title == "Travel Plan" }))
    }

    func testSupervisionCatalogBuildsApprovalAndRunSummaries() {
        let approvalSummary = SBApprovalWorkspaceSummary.derive(from: PreviewData.approvals)
        XCTAssertEqual(approvalSummary.pendingCount, 2)
        XCTAssertEqual(approvalSummary.highRiskCount, 1)
        XCTAssertEqual(approvalSummary.commandBackedCount, 2)

        let runSummary = SBRunWorkspaceSummary.derive(from: PreviewData.runs)
        XCTAssertEqual(runSummary.runningCount, 1)
        XCTAssertEqual(runSummary.failedCount, 1)
        XCTAssertEqual(runSummary.automationTriggeredCount, 1)
    }

    func testApprovalDecisionDigestEmphasizesRiskWhyNowAndCommandContext() {
        let approval = PreviewData.approvals[0]
        let digest = SBApprovalDecisionDigest.derive(
            approval: approval,
            recoveryContext: SBApprovalRecoveryContext(
                requestId: approval.id,
                title: "Memory mutation paused",
                subtitle: "The runtime stopped before writing audit state so a person can confirm intent.",
                command: "sb memory stats"
            ),
            runnableCommand: SBSupervisionCatalog.runnableCommand(for: approval)
        )

        XCTAssertEqual(digest.urgencyTitle, "High-risk side effect")
        XCTAssertTrue(digest.whyNowText.contains("stopped"))
        XCTAssertTrue(digest.recommendationText.contains("exact command"))
        XCTAssertTrue(digest.clarificationItems.contains(where: { $0.id.hasSuffix(":command") }))
    }

    func testSupervisionCatalogNormalizesApprovalCommandsAndFiltersOperationalWorkflows() {
        let approval = PreviewData.approvals[0]
        XCTAssertEqual(SBSupervisionCatalog.runnableCommand(for: approval), "sb memory stats")

        let workflows = SBSupervisionCatalog.supervisionWorkflows(from: PreviewData.commands)
        XCTAssertTrue(workflows.contains(where: { $0.expectedCommandPath == "sb automations doctor" }))
        XCTAssertTrue(workflows.contains(where: { $0.expectedCommandPath == "sb integrations sync-all" }))
        XCTAssertFalse(workflows.contains(where: { $0.expectedCommandPath == "sb brief" }))
    }

    func testOperationsWorkspaceSummaryCapturesFleetHealth() {
        let summary = SBOperationsWorkspaceSummary.derive(
            automations: PreviewData.automations,
            integrations: PreviewData.integrations
        )

        XCTAssertEqual(summary.automationCount, 2)
        XCTAssertEqual(summary.enabledAutomationCount, 1)
        XCTAssertEqual(summary.unhealthyAutomationCount, 1)
        XCTAssertEqual(summary.integrationCount, 2)
        XCTAssertEqual(summary.dueIntegrationCount, 1)
        XCTAssertEqual(summary.failingIntegrationCount, 1)
    }

    func testMemoryWorkspaceSummaryAndCatalogCaptureAllTiers() {
        let summary = SBMemoryWorkspaceSummary.derive(from: PreviewData.memorySnapshot)

        XCTAssertEqual(summary.totalCount, 3)
        XCTAssertEqual(summary.workingCount, 1)
        XCTAssertEqual(summary.episodeCount, 1)
        XCTAssertEqual(summary.eventCount, 0)
        XCTAssertEqual(summary.longTermCount, 1)
        XCTAssertEqual(summary.governedActionCount, 2)

        let workflows = SBMemoryCatalog.memoryWorkflows(from: PreviewData.commands)
        XCTAssertEqual(workflows.map(\.expectedCommandPath), ["sb memory stats"])
    }

    func testLibraryWorkspaceSummariesAndCatalogCaptureSearchAndPackState() {
        let searchSummary = SBSearchWorkspaceSummary.derive(
            results: PreviewData.searchResults,
            selectedTypes: [.docs, .events]
        )
        XCTAssertEqual(searchSummary.totalCount, 3)
        XCTAssertEqual(searchSummary.filteredCount, 2)
        XCTAssertEqual(searchSummary.highConfidenceCount, 1)
        XCTAssertEqual(searchSummary.selectedTypeCount, 2)

        let packSummary = SBContextPackWorkspaceSummary.derive(from: PreviewData.contextPacks)
        XCTAssertEqual(packSummary.packCount, 1)
        XCTAssertEqual(packSummary.itemCount, 2)
        XCTAssertEqual(packSummary.tokenEstimateTotal, 1420)
        XCTAssertEqual(packSummary.packsWithNotesCount, 1)

        let workflows = SBLibraryCatalog.libraryWorkflows(from: PreviewData.commands)
        XCTAssertEqual(
            workflows.map(\.expectedCommandPath),
            ["sb brief", "sb brain research-queue list"]
        )
    }

    func testSettingsWorkspaceSummaryAndCatalogCaptureRecoverySurface() {
        let diagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: false,
            serviceName: "secondbrain",
            localSchemaVersion: "1",
            daemonSchemaVersion: nil,
            localRootCommand: "sb",
            daemonRootCommand: nil,
            localCommandCount: 12,
            daemonCommandCount: nil,
            schemaSource: "local",
            fallbackReason: "Using fallback",
            warningMessage: nil,
            errorMessage: "Daemon unreachable"
        )
        let modelCatalog = SBModelCatalog(provider: "openai", source: "env", models: ["gpt-4.1", "gpt-4.1-mini"], warning: nil)
        let overrides = ["OPENAI_API_KEY": "x", "SB_OPENAI_MODEL": "gpt-4.1"]
        let actions = [
            SBServiceDiagnosticsAction(
                kind: .startDaemon,
                title: "Start Daemon",
                subtitle: "Launch daemon",
                rawCommand: "sb serve",
                expectedPath: "sb serve"
            ),
        ]

        let summary = SBSettingsWorkspaceSummary.derive(
            mode: .live,
            diagnostics: diagnostics,
            modelCatalog: modelCatalog,
            overrides: overrides,
            recoveryActions: actions
        )
        XCTAssertEqual(summary.modeLabel, "LIVE")
        XCTAssertFalse(summary.daemonReachable)
        XCTAssertEqual(summary.discoveredModelCount, 2)
        XCTAssertEqual(summary.overrideCount, 2)
        XCTAssertEqual(summary.recoveryActionCount, 1)

        let workflows = SBSettingsCatalog.settingsWorkflows(
            from: [
                SBCommand(path: ["sb", "listen", "devices"], title: "Listen Devices", description: "", flags: [], riskLevel: .readOnly),
                SBCommand(path: ["sb", "foo"], title: "Foo", description: "", flags: [], riskLevel: .readOnly),
            ]
        )
        XCTAssertEqual(workflows.map(\.expectedCommandPath), ["sb listen devices"])
    }
}

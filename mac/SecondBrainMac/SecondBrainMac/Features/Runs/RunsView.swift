import SwiftUI
#if os(macOS)
import AppKit
#endif

struct RunsView: View {
    enum DetailTab: String, CaseIterable {
        case timeline = "Timeline"
        case toolCalls = "Tool Calls"
        case review = "Code Review"
        case artifacts = "Artifacts"
        case diff = "Diff"
    }

    let store: SBStore
    @EnvironmentObject var appState: AppState

    @State private var runs: [SBRun] = []
    @State private var selectedRun: SBRun?
    @State private var selectedRunId: String?
    @State private var events: [SBTraceEvent] = []
    @State private var selectedEventId: String?
    @State private var isLoading = false
    @State private var commands: [SBCommand] = []
    @State private var detailTab: DetailTab = .timeline
    @State private var selectedChangedFilePath: String?
    @State private var repoSnapshot: SBWorkspaceRepoSnapshot = .empty
    @State private var isLoadingRepoSnapshot = false
    @State private var repoActionMessage: String?
    @State private var commitMessage: String = "Review agent task edits"
    @State private var deliverySummaryDraft: String = ""
    @State private var deliveryDraftRunId: String?

    private var activeRun: SBRun? {
        selectedRun ?? runs.first(where: { $0.id == selectedRunId })
    }

    private var selectedEvent: SBTraceEvent? {
        events.first(where: { $0.id == selectedEventId })
    }

    private var summary: SBRunWorkspaceSummary {
        SBRunWorkspaceSummary.derive(from: runs)
    }

    private var supervisionWorkflows: [SBWorkflowShortcut] {
        SBSupervisionCatalog.supervisionWorkflows(from: commands)
    }

    private var contextualRecoveryActions: [SBRunRecoveryAction] {
        guard let run = activeRun else { return [] }
        return SBRunRecoveryAction.derive(for: run, availableCommands: commands)
    }

    private var codeReviewSummary: SBRunCodeReviewSummary {
        SBRunCodeReviewSummary.derive(from: events)
    }

    private var selectedChangedFile: SBRunChangedFile? {
        if let selectedChangedFilePath,
           let match = codeReviewSummary.file(path: selectedChangedFilePath)
        {
            return match
        }
        return codeReviewSummary.files.first
    }

    private var reviewActions: [SBWorkspaceReviewAction] {
        SBWorkspaceReviewActions.derive(summary: codeReviewSummary, selectedFile: selectedChangedFile)
    }

    private var selectedRepoFileState: SBWorkspaceRepoFileState? {
        repoSnapshot.file(path: selectedChangedFile?.path)
    }

    private var currentTaskDeliveryRecord: SBTaskDeliveryRecord? {
        appState.taskDeliveryRecord(for: activeRun?.id)
    }

    private var taskDeliverySummary: SBTaskDeliverySummary {
        SBTaskDeliverySummary.derive(
            run: activeRun,
            reviewSummary: codeReviewSummary,
            repoSnapshot: repoSnapshot,
            record: currentTaskDeliveryRecord,
            assistantSummary: codeReviewSummary.sourceEventSummary
        )
    }

    private var selectedTaskResultRecord: SBTaskResultRecord? {
        appState.taskResultRecord(id: appState.selection.taskResultId)
    }

    private var currentTaskResultRecord: SBTaskResultRecord? {
        guard let runId = activeRun?.id else { return nil }
        if let selectedTaskResultRecord, selectedTaskResultRecord.runId == runId {
            return selectedTaskResultRecord
        }
        return appState.taskResultRecord(for: runId)
    }

    private var currentTaskResultLineage: [SBTaskResultRecord] {
        appState.taskResultLineage(for: currentTaskResultRecord)
    }

    private var taskResultLineageSummary: SBTaskResultLineageSummary {
        appState.taskResultLineageSummary(for: currentTaskResultRecord)
    }

    private var currentTaskResultPackageSummary: SBTaskResultPackageSummary? {
        appState.taskResultPackageSummary(for: currentTaskResultRecord)
    }

    private var slowAIDigest: SBRunSlowAIDigest {
        SBRunSlowAIDigest.derive(
            run: activeRun,
            events: events,
            reviewSummary: codeReviewSummary,
            resultRecord: currentTaskResultRecord,
            recoveryActions: contextualRecoveryActions
        )
    }

    private var workspaceNotice: SBWorkspaceNotice? {
        SBWorkspaceNotice.derive(
            mode: appState.uiMode,
            diagnostics: appState.serviceDiagnostics,
            liveErrorMessage: store.latestLiveErrorMessage()
        )
    }

    var body: some View {
        HSplitView {
            runRail

            runWorkspace

            recoveryRail
        }
        .selectableTextContent()
        .task {
            await loadRuns()
            await loadRepoSnapshot()
            syncTaskDeliveryDraft(force: true)
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await loadRuns() }
        }
        .onChange(of: appState.dataRevision) { _ in
            Task { await loadRuns() }
            Task { await loadRepoSnapshot() }
            syncTaskDeliveryDraft(force: true)
        }
        .onChange(of: appState.workspacePath) { _ in
            Task { await loadRepoSnapshot() }
        }
        .onChange(of: selectedRunId) { newValue in
            guard let runId = newValue else { return }
            appState.selection.runId = runId
            Task { await loadEvents(runId: runId) }
        }
        .onChange(of: appState.selection.runId) { newValue in
            guard let newValue, selectedRunId != newValue else { return }
            selectedRunId = newValue
        }
        .onChange(of: activeRun?.id) { _ in
            syncTaskDeliveryDraft(force: true)
        }
    }

    private var runRail: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                SectionHeader(title: "Active Work", subtitle: "Runs, failures, and current execution focus")
                Spacer()
                Button(isLoading ? "Refreshing…" : "Refresh") {
                    Task { await loadRuns() }
                }
                .buttonStyle(.bordered)
                .disabled(isLoading)
            }

            panelCard {
                HStack(spacing: 10) {
                    metricCard(value: "\(summary.runningCount)", label: "Running")
                    metricCard(value: "\(summary.failedCount)", label: "Failed")
                    metricCard(value: "\(summary.automationTriggeredCount)", label: "Automation")
                }
                Text(String(format: "Observed cost in this window: $%.2f", summary.totalCostUsd))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Group {
                if runs.isEmpty {
                    EmptyStateView(
                        icon: "timeline.selection",
                        title: "No runs yet",
                        subtitle: "Execute a command from Terminal or Chat to populate the active-work rail."
                    )
                } else {
                    List(selection: $selectedRunId) {
                        ForEach(runs) { run in
                            runRow(run)
                                .tag(Optional(run.id))
                                .listRowInsets(EdgeInsets(top: 6, leading: 0, bottom: 6, trailing: 0))
                                .listRowBackground(Color.clear)
                        }
                    }
                    .listStyle(.plain)
                    .scrollContentBackground(.hidden)
                    .background(Color.clear)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .padding(16)
        .frame(minWidth: 300, maxWidth: 340, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var runWorkspace: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                if let workspaceNotice {
                    WorkspaceNoticeCard(
                        notice: workspaceNotice,
                        primaryActionTitle: isLoading ? "Refreshing…" : "Retry Refresh",
                        primaryAction: { Task { await loadRuns() } },
                        primaryActionDisabled: isLoading,
                        secondaryActionTitle: "Open Settings",
                        secondaryAction: { appState.navigate(to: .section(.settings)) }
                    )
                }

                if let run = activeRun {
                    runHeaderCard(run)
                    slowAIDigestCard
                }
            }
            .padding(16)

            Divider()

            Group {
                if let run = activeRun {
                    VStack(alignment: .leading, spacing: 16) {
                        Picker("Detail", selection: $detailTab) {
                            ForEach(DetailTab.allCases, id: \.self) { tab in
                                Text(tab.rawValue).tag(tab)
                            }
                        }
                        .pickerStyle(.segmented)
                        .padding([.horizontal, .top], 16)

                        runDetailContent(for: run)
                            .padding(.horizontal, 16)
                            .padding(.bottom, 16)
                    }
                } else {
                    EmptyStateView(
                        icon: "timeline.selection",
                        title: runs.isEmpty ? "No run detail available" : "Select a run",
                        subtitle: runs.isEmpty
                            ? "The supervision workspace will populate when execution starts."
                            : "Choose a run from the active-work rail to inspect traces, artifacts, and recovery."
                    )
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var recoveryRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionHeader(title: "Recovery Rail", subtitle: "Reboarding, replay paths, salvage value, and operational workflows")

                if let run = activeRun {
                    reboardingCard
                    metadataCard(for: run)

                    if codeReviewSummary.hasChanges {
                        codeReviewActionsCard
                    }

                    repoSnapshotCard
                    taskDeliveryCard

                    if !contextualRecoveryActions.isEmpty {
                        recoveryActionsCard
                    }

                    if let selectedEvent {
                        selectedEventCard(selectedEvent)
                    }

                    if !supervisionWorkflows.isEmpty {
                        workflowsCard
                    }
                } else {
                    panelCard {
                        Text("No run selected")
                            .font(.headline)
                        Text("Pick a run to inspect event payloads, reopen execution commands, or branch into operational workflows.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .padding(16)
        }
        .frame(minWidth: 340, maxWidth: 400, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func runHeaderCard(_ run: SBRun) -> some View {
        panelCard {
            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 10) {
                    Text(run.title)
                        .font(.title2.weight(.semibold))
                        .lineLimit(2)
                    Text("Run \(run.id) started \(run.startedAt.formatted(date: .abbreviated, time: .shortened)) via \(run.trigger).")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)

                    HStack(spacing: 8) {
                        StatusPill(status: run.status)
                        capsuleLabel(run.trigger.capitalized, color: .blue)
                        if let durationMs = run.durationMs {
                            capsuleLabel("\(durationMs) ms", color: .secondary)
                        }
                    }
                }

                Spacer(minLength: 0)

                VStack(alignment: .trailing, spacing: 10) {
                    HStack(spacing: 8) {
                        Button("Set Active") {
                            appState.activeRun = run
                        }
                        .buttonStyle(.bordered)

                        Button("Open Terminal") {
                            appState.openCommandRunner(rawCommand: run.title)
                        }
                        .buttonStyle(.bordered)
                        .disabled(!run.title.hasPrefix("sb "))
                    }

                    HStack(spacing: 10) {
                        metricCard(value: "\(events.count)", label: "Events")
                        metricCard(value: contextualRecoveryActions.isEmpty ? "0" : "\(contextualRecoveryActions.count)", label: "Recovery")
                        metricCard(value: run.costUsd.map { String(format: "$%.2f", $0) } ?? "n/a", label: "Cost")
                    }
                }
            }
        }
    }

    private var slowAIDigestCard: some View {
        panelCard {
            SectionHeader(title: "Run Contract", subtitle: "Slow-task contract, conceptual breadcrumbs, and evaluation guidance")

            VStack(alignment: .leading, spacing: 8) {
                Text(slowAIDigest.title)
                    .font(.headline)
                Text(slowAIDigest.subtitle)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }

            HStack(alignment: .top, spacing: 10) {
                digestColumn(title: "Contract", detail: slowAIDigest.contractText)
                digestColumn(title: "Estimate", detail: slowAIDigest.estimateText)
                digestColumn(title: "Boundaries", detail: slowAIDigest.boundaryText)
            }

            digestLine(label: "Definition of done", value: slowAIDigest.definitionOfDoneText)
            digestLine(label: "What to verify", value: slowAIDigest.verificationText)

            if !slowAIDigest.breadcrumbs.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Conceptual Breadcrumbs")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)

                    ForEach(slowAIDigest.breadcrumbs) { breadcrumb in
                        HStack(alignment: .top, spacing: 10) {
                            Image(systemName: "point.topleft.down.curvedto.point.bottomright.up")
                                .foregroundStyle(.blue)
                                .frame(width: 16, height: 16)
                            VStack(alignment: .leading, spacing: 4) {
                                Text(breadcrumb.title)
                                    .font(.subheadline.weight(.semibold))
                                Text(breadcrumb.detail)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                        }
                        .padding(10)
                        .background(Color.blue.opacity(0.08))
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func runDetailContent(for run: SBRun) -> some View {
        switch detailTab {
        case .timeline:
            detailPanel(
                title: "Trace Timeline",
                subtitle: "Chronological execution events for the selected run"
            ) {
                eventList(events)
            }
        case .toolCalls:
            let toolEvents = events.filter { $0.kind == "tool_call" }
            detailPanel(
                title: "Tool Calls",
                subtitle: "Only tool invocation steps from the trace"
            ) {
                eventList(toolEvents, emptyText: "No tool calls recorded for this run.")
            }
        case .review:
            detailPanel(
                title: "Code Review",
                subtitle: "Changed files, patch evidence, and repo review actions"
            ) {
                codeReviewContent
            }
        case .artifacts:
            detailPanel(
                title: "Artifacts",
                subtitle: "Open local outputs and derived run state"
            ) {
                VStack(alignment: .leading, spacing: 12) {
                    Text("\(appState.workspacePath)/brain/state/runs/\(run.id)")
                        .font(.system(.caption, design: .monospaced))
                        .textSelection(.enabled)
                    HStack(spacing: 8) {
                        Button("Open Artifacts") {
#if os(macOS)
                            let runsDir = URL(fileURLWithPath: appState.workspacePath)
                                .appendingPathComponent("brain/state/runs/\(run.id)")
                            NSWorkspace.shared.open(runsDir)
#endif
                        }
                        .buttonStyle(.bordered)

                        Button("Copy Path") {
                            SBClipboard.copy("\(appState.workspacePath)/brain/state/runs/\(run.id)")
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }
        case .diff:
            detailPanel(
                title: "Diff / Payload",
                subtitle: "Structured payload from the most relevant trace event"
            ) {
                if let payloadEvent = events.first(where: { ($0.payloadJson?.isEmpty == false) }) {
                    VStack(alignment: .leading, spacing: 10) {
                        eventRow(payloadEvent)
                        DiffViewer(text: payloadEvent.payloadJson ?? "{ }")
                    }
                } else {
                    Text("No structured payload available for diff inspection.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func detailPanel<Content: View>(
        title: String,
        subtitle: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        panelCard {
            SectionHeader(title: title, subtitle: subtitle)
            content()
        }
    }

    private func eventList(_ rows: [SBTraceEvent], emptyText: String = "No trace events recorded for this run.") -> some View {
        Group {
            if rows.isEmpty {
                Text(emptyText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        ForEach(rows) { event in
                            eventRow(event)
                        }
                    }
                }
                .frame(maxHeight: .infinity)
            }
        }
    }

    private func metadataCard(for run: SBRun) -> some View {
        panelCard {
            SectionHeader(title: "Run Metadata", subtitle: "Identifiers, status, and execution framing")
            metadataLine(label: "Run ID", value: run.id)
            metadataLine(label: "Status", value: run.status.rawValue.capitalized)
            metadataLine(label: "Started", value: run.startedAt.formatted(date: .abbreviated, time: .shortened))
            metadataLine(label: "Trigger", value: run.trigger)
            if let durationMs = run.durationMs {
                metadataLine(label: "Duration", value: "\(durationMs) ms")
            }
            if let costUsd = run.costUsd {
                metadataLine(label: "Cost", value: String(format: "$%.4f", costUsd))
            }

            HStack(spacing: 8) {
                Button("Copy Deep Link") {
                    DeepLinkRouter.copyLink(for: .run(run.id))
                }
                .buttonStyle(.bordered)

                Button("Copy Run ID") {
                    SBClipboard.copy(run.id)
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private var reboardingCard: some View {
        panelCard {
            SectionHeader(title: "Resumption Summary", subtitle: "Reboard quickly after context switching away from a long task")

            Text(slowAIDigest.resumptionText)
                .font(.caption)
                .foregroundStyle(.secondary)
                .textSelection(.enabled)

            digestLine(label: "Salvage value", value: slowAIDigest.salvageText)

            if !slowAIDigest.breadcrumbs.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Latest breadcrumb")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Text(slowAIDigest.breadcrumbs.last?.detail ?? "No breadcrumb yet.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
            }
        }
    }

    private var codeReviewContent: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !codeReviewSummary.hasChanges {
                Text("No changed files or patch evidence were found in the current trace payloads.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                HStack(spacing: 10) {
                    metricCard(value: "\(codeReviewSummary.files.count)", label: "Files")
                    metricCard(value: "\(codeReviewSummary.diffCandidateCount)", label: "Diffs")
                    metricCard(value: codeReviewSummary.primaryDiffText == nil ? "No" : "Yes", label: "Patch")
                }

                if let sourceEventSummary = codeReviewSummary.sourceEventSummary {
                    Text("Derived from \(sourceEventSummary)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                if !codeReviewSummary.files.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(codeReviewSummary.files) { file in
                            changedFileRow(file)
                        }
                    }
                }

                if let selectedChangedFile {
                    changedFileInspector(selectedChangedFile)
                } else if let diffText = codeReviewSummary.primaryDiffText {
                    DiffViewer(text: diffText)
                }
            }
        }
    }

    private func changedFileRow(_ file: SBRunChangedFile) -> some View {
        let isSelected = file.path == selectedChangedFile?.path

        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(file.displayName)
                        .font(.subheadline.weight(.semibold))
                    Text(file.path)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    if let directoryPath = file.directoryPath {
                        Text(directoryPath)
                            .font(.caption2)
                            .foregroundStyle(.tertiary)
                    }
                }
                Spacer()
                if file.diffText != nil {
                    capsuleLabel("Patch", color: .orange)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(isSelected ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .contentShape(Rectangle())
        .onTapGesture {
            selectedChangedFilePath = file.path
        }
    }

    private func changedFileInspector(_ file: SBRunChangedFile) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                VStack(alignment: .leading, spacing: 4) {
                    Text(file.displayName)
                        .font(.headline)
                    Text(file.absolutePath(workspacePath: appState.workspacePath))
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
                Spacer()
            }

            if let selectedRepoFileState {
                capsuleLabel(selectedRepoFileState.statusLabel, color: selectedRepoFileState.isConflicted ? .red : (selectedRepoFileState.isStaged ? .green : .orange))
            }

            HStack(spacing: 8) {
                Button("Open File") {
                    openChangedFile(file)
                }
                .buttonStyle(.bordered)
                .disabled(!changedFileExists(file))

                Button("Reveal") {
                    revealChangedFile(file)
                }
                .buttonStyle(.bordered)
                .disabled(!changedFileExists(file))

                Button("Copy Path") {
                    SBClipboard.copy(file.absolutePath(workspacePath: appState.workspacePath))
                }
                .buttonStyle(.bordered)

                Button("Diff In Terminal") {
                    appState.openCommandRunner(rawCommand: SBWorkspaceFileActions.gitDiffCommand(for: file.path))
                }
                .buttonStyle(.bordered)
            }

            if let diffText = codeReviewSummary.diffText(for: file.path) {
                DiffViewer(text: diffText)
            }
        }
    }

    private var codeReviewActionsCard: some View {
        panelCard {
            SectionHeader(title: "Code Review Loop", subtitle: "Accept, reject, and commit run edits without leaving the review surface")

            ForEach(reviewActions) { action in
                Button {
                    openReviewAction(action)
                } label: {
                    reviewActionLabel(
                        title: action.title,
                        subtitle: action.subtitle,
                        command: action.rawCommand
                    )
                }
                .buttonStyle(.plain)
            }

            if let selectedChangedFile {
                Button {
                    openChangedFile(selectedChangedFile)
                } label: {
                    reviewActionLabel(
                        title: "Open Selected File",
                        subtitle: "Jump directly into the changed file from this run",
                        command: selectedChangedFile.absolutePath(workspacePath: appState.workspacePath)
                    )
                }
                .buttonStyle(.plain)

                if let diffText = codeReviewSummary.diffText(for: selectedChangedFile.path) {
                    Button {
                        SBClipboard.copy(diffText)
                    } label: {
                        reviewActionLabel(
                            title: "Copy Selected Diff",
                            subtitle: "Share or inspect the current patch outside the app",
                            command: "copy diff"
                        )
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private var repoSnapshotCard: some View {
        panelCard {
            SectionHeader(title: "Repo State", subtitle: "In-app stage, unstage, discard, and commit controls for reviewed edits")

            if isLoadingRepoSnapshot {
                ProgressView("Refreshing repo state…")
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                HStack(spacing: 10) {
                    metricCard(value: "\(repoSnapshot.stagedCount)", label: "Staged")
                    metricCard(value: "\(repoSnapshot.unstagedCount)", label: "Unstaged")
                    metricCard(value: "\(repoSnapshot.untrackedCount)", label: "Untracked")
                }

                if let branchLabel = repoSnapshot.branchLabel, !branchLabel.isEmpty {
                    metadataLine(label: "Branch", value: branchLabel)
                }

                if let selectedChangedFile {
                    metadataLine(
                        label: "Selected file",
                        value: selectedRepoFileState?.statusLabel ?? "No live repo delta"
                    )

                    HStack(spacing: 8) {
                        Button("Stage") {
                            Task { await performRepoAction(SBWorkspaceFileActions.gitAddCommand(for: selectedChangedFile.path)) }
                        }
                        .buttonStyle(.bordered)
                        .disabled(isLoadingRepoSnapshot || selectedRepoFileState == nil)

                        Button("Unstage") {
                            Task { await performRepoAction(SBWorkspaceFileActions.gitUnstageCommand(for: selectedChangedFile.path)) }
                        }
                        .buttonStyle(.bordered)
                        .disabled(!(selectedRepoFileState?.isStaged ?? false) || isLoadingRepoSnapshot)

                        Button("Discard") {
                            Task { await performRepoAction(SBWorkspaceFileActions.gitRestoreWorkTreeCommand(for: selectedChangedFile.path)) }
                        }
                        .buttonStyle(.bordered)
                        .disabled(!(selectedRepoFileState?.hasWorkTreeChanges ?? false) || (selectedRepoFileState?.isUntracked ?? false) || isLoadingRepoSnapshot)
                    }
                }

                TextField("Commit message", text: $commitMessage)
                    .textFieldStyle(.roundedBorder)

                HStack(spacing: 8) {
                    Button("Commit Staged") {
                        Task { await performRepoAction(SBWorkspaceFileActions.gitCommitCommand(message: commitMessage)) }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(repoSnapshot.stagedCount == 0 || commitMessage.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isLoadingRepoSnapshot)

                    Button("Refresh") {
                        Task { await loadRepoSnapshot() }
                    }
                    .buttonStyle(.bordered)
                    .disabled(isLoadingRepoSnapshot)
                }

                if let errorMessage = repoSnapshot.errorMessage, !errorMessage.isEmpty {
                    Text(errorMessage)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }

                if let repoActionMessage, !repoActionMessage.isEmpty {
                    Text(repoActionMessage)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
            }
        }
    }

    private var taskDeliveryCard: some View {
        panelCard {
            SectionHeader(title: "Task Delivery", subtitle: "Capture ready, committed, and delivered state for this run")

            if let activeRun {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(taskDeliverySummary.title)
                            .font(.subheadline.weight(.semibold))
                        Text(taskDeliverySummary.subtitle)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    capsuleLabel(taskDeliverySummary.badgeText, color: taskDeliveryStatusColor(taskDeliverySummary.status))
                }

                ForEach(taskDeliverySummary.checkpoints) { checkpoint in
                    HStack(spacing: 8) {
                        Image(systemName: checkpoint.isComplete ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(checkpoint.isComplete ? Color.green : Color.secondary)
                        Text(checkpoint.label)
                            .font(.caption)
                    }
                }

                metadataLine(label: "Review", value: taskDeliverySummary.reviewStateText)
                metadataLine(label: "Workspace", value: taskDeliverySummary.repoStateText)

                if let commitMessage = taskDeliverySummary.commitMessage {
                    metadataLine(label: "Commit", value: commitMessage)
                }

                if let currentTaskResultRecord {
                    metadataLine(
                        label: "Published",
                        value: currentTaskResultPackageSummary?.deliveredLabel ?? currentTaskResultRecord.deliveredAt.formatted(date: .abbreviated, time: .shortened)
                    )
                    metadataLine(label: "Result", value: currentTaskResultPackageSummary?.versionLabel ?? taskResultLineageSummary.historyLabel)
                    metadataLine(
                        label: "Trace",
                        value: currentTaskResultPackageSummary?.traceLabel ?? "\(currentTaskResultRecord.traceEventCount) events • \(currentTaskResultRecord.toolCallCount) tools"
                    )
                    if let sourceKindLabel = currentTaskResultPackageSummary?.sourceKindLabel {
                        metadataLine(label: "Source Kind", value: sourceKindLabel)
                    }
                    if let sourceEventSummary = currentTaskResultPackageSummary?.sourceSummary {
                        Text(sourceEventSummary)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                    }
                }

                if let commitSummary = taskDeliverySummary.commitSummary {
                    Text(commitSummary)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }

                TextEditor(text: $deliverySummaryDraft)
                    .font(.body)
                    .scrollContentBackground(.hidden)
                    .frame(minHeight: 88, maxHeight: 120)
                    .padding(8)
                    .background(Color.secondary.opacity(0.08))
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

                HStack(spacing: 8) {
                    Button("Mark Ready") {
                        markTaskReady()
                    }
                    .buttonStyle(.bordered)
                    .disabled(deliverySummaryDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    Button("Record Commit") {
                        recordTaskCommit(summaryOverride: nil)
                    }
                    .buttonStyle(.bordered)
                    .disabled(commitMessage.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    Button("Mark Delivered") {
                        markTaskDelivered()
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(deliverySummaryDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                HStack(spacing: 8) {
                    Button(currentTaskResultRecord == nil ? "Publish Result" : "Republish Result") {
                        publishTaskResult()
                    }
                    .buttonStyle(.bordered)
                    .disabled(currentTaskDeliveryRecord?.status != .delivered || deliverySummaryDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if let currentTaskResultRecord {
                        Button("Open Published") {
                            appState.openTaskResult(currentTaskResultRecord)
                        }
                        .buttonStyle(.bordered)

                        Button("Copy Result Link") {
                            DeepLinkRouter.copyTaskResultLink(resultId: currentTaskResultRecord.resultId)
                        }
                        .buttonStyle(.bordered)

                        if let currentTaskResultPackageSummary {
                            ForEach(currentTaskResultPackageSummary.assets.filter { $0.kind != .artifactDirectory && $0.previewText != nil }) { asset in
                                Button(SBTaskResultPackageActions.quickCopyTitle(for: asset)) {
                                    SBTaskResultPackageActions.copyPreview(asset)
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                    }
                }

                if let currentTaskResultPackageSummary {
                    ForEach(currentTaskResultPackageSummary.assets) { asset in
                        VStack(alignment: .leading, spacing: 8) {
                            metadataLine(label: asset.title, value: asset.detailText ?? "Ready")
                            if let path = asset.path, !path.isEmpty {
                                Text(path)
                                    .font(.system(.caption, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                    .textSelection(.enabled)

                                HStack(spacing: 8) {
                                    Button(SBTaskResultPackageActions.openButtonTitle(for: asset)) {
                                        SBTaskResultPackageActions.open(asset)
                                    }
                                    .buttonStyle(.bordered)
                                    .disabled(!SBTaskResultPackageActions.exists(asset))

                                    Button(SBTaskResultPackageActions.copyButtonTitle(for: asset)) {
                                        SBTaskResultPackageActions.copyPath(asset)
                                    }
                                    .buttonStyle(.bordered)
                                }
                            }

                            if let previewText = asset.previewText, !previewText.isEmpty {
                                Text(previewText)
                                    .font(.system(.caption, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                    .textSelection(.enabled)
                                    .lineLimit(10)
                            }
                        }
                    }
                }

                if taskResultLineageSummary.hasMultipleGenerations {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Result History")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)

                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(currentTaskResultLineage.prefix(5)) { record in
                                    Button(record.resultId == currentTaskResultRecord?.resultId ? "v\(record.generation) Current" : "v\(record.generation)") {
                                        appState.openTaskResult(record)
                                    }
                                    .buttonStyle(.bordered)
                                }
                            }
                        }
                    }
                }

                Button("Copy Summary") {
                    SBClipboard.copy(deliverySummaryDraft.trimmingCharacters(in: .whitespacesAndNewlines))
                }
                .buttonStyle(.bordered)
                .disabled(deliverySummaryDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                Text("Run \(activeRun.id) shares this finalization record with the chat workspace.")
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            } else {
                Text("Select a run to capture the final delivery state and handoff summary.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func reviewActionLabel(title: String, subtitle: String, command: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.subheadline.weight(.semibold))
            Text(subtitle)
                .font(.caption)
                .foregroundStyle(.secondary)
            Text(command)
                .font(.system(.caption2, design: .monospaced))
                .foregroundStyle(.tertiary)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var recoveryActionsCard: some View {
        panelCard {
            SectionHeader(title: "Recovery Actions", subtitle: "Derived from the selected run and current CLI schema")
            ForEach(contextualRecoveryActions) { action in
                Button {
                    appState.openCommandRunner(path: action.expectedPath, rawCommand: action.rawCommand)
                } label: {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(action.title)
                            .font(.subheadline.weight(.semibold))
                        Text(action.subtitle)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Text(action.rawCommand)
                            .font(.system(.caption2, design: .monospaced))
                            .foregroundStyle(.tertiary)
                            .lineLimit(1)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func selectedEventCard(_ event: SBTraceEvent) -> some View {
        panelCard {
            SectionHeader(title: "Selected Event", subtitle: event.kind)
            Text(event.summary)
                .font(.caption)
                .foregroundStyle(.secondary)
            Text(event.ts.formatted(date: .abbreviated, time: .standard))
                .font(.caption2)
                .foregroundStyle(.tertiary)
            DiffViewer(text: event.payloadJson ?? "{ }")
        }
    }

    private var workflowsCard: some View {
        panelCard {
            SectionHeader(title: "Operational Workflows", subtitle: "Follow-up tooling for failed or stale work")
            ForEach(supervisionWorkflows) { workflow in
                Button {
                    appState.openCommandRunner(path: workflow.expectedCommandPath, rawCommand: workflow.command)
                } label: {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(workflow.title)
                            .font(.subheadline.weight(.semibold))
                        Text(workflow.subtitle)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Text(workflow.command)
                            .font(.system(.caption2, design: .monospaced))
                            .foregroundStyle(.tertiary)
                            .lineLimit(1)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func runRow(_ run: SBRun) -> some View {
        let isSelected = run.id == selectedRunId

        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(run.title)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(2)
                    Text(run.startedAt.formatted(date: .abbreviated, time: .shortened))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                StatusPill(status: run.status)
            }

            HStack {
                Text(run.trigger.capitalized)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                Spacer()
                if let costUsd = run.costUsd {
                    Text(String(format: "$%.2f", costUsd))
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                }
            }
        }
        .padding(12)
        .background(isSelected ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func eventRow(_ event: SBTraceEvent) -> some View {
        let isSelected = event.id == selectedEventId

        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(event.kind)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Spacer()
                Text(event.ts.formatted(date: .omitted, time: .standard))
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }
            Text(event.summary)
                .font(.subheadline)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(isSelected ? Color.accentColor.opacity(0.14) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .contentShape(Rectangle())
        .onTapGesture {
            selectedEventId = event.id
        }
    }

    private func panelCard<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12, content: content)
            .padding(14)
            .background(Color.secondary.opacity(0.07))
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .selectableTextContent()
    }

    private func digestColumn(title: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(detail)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.secondary.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func digestLine(label: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.caption)
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
        }
    }

    private func metricCard(value: String, label: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(value)
                .font(.headline)
            Text(label)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(Color.secondary.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private func capsuleLabel(_ value: String, color: Color) -> some View {
        Text(value)
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(color.opacity(0.14))
            .foregroundStyle(color)
            .clipShape(Capsule())
    }

    private func metadataLine(label: String, value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            Text(value)
                .font(.caption.weight(.medium))
                .multilineTextAlignment(.trailing)
                .textSelection(.enabled)
        }
    }

    private func loadRuns() async {
        isLoading = true
        defer { isLoading = false }
        runs = await store.fetchRuns()
        commands = await store.fetchCommands()
        if let preferred = appState.selection.runId, runs.contains(where: { $0.id == preferred }) {
            selectedRunId = preferred
        } else if let current = selectedRunId, runs.contains(where: { $0.id == current }) {
            selectedRunId = current
        } else {
            selectedRunId = runs.first?.id
        }
        if let run = runs.first(where: { $0.status == .running }) {
            appState.activeRun = run
        }
        if let selectedRunId {
            await loadEvents(runId: selectedRunId)
        }
    }

    private func loadEvents(runId: String) async {
        selectedRun = await store.fetchRunDetail(id: runId)
        events = await store.fetchTraceEvents(runId: runId)
        selectedEventId = events.first?.id
        selectedChangedFilePath = codeReviewSummary.files.first?.path
    }

    private func loadRepoSnapshot() async {
        isLoadingRepoSnapshot = true
        defer { isLoadingRepoSnapshot = false }
        repoSnapshot = await SBLocalCLIParity.loadRepoSnapshot(workspacePathOverride: appState.workspacePath)
    }

    private func performRepoAction(_ command: String) async {
        repoActionMessage = nil
        guard let result = await SBLocalCLIParity.runLocalCommand(
            command: command,
            workspacePathOverride: appState.workspacePath
        ) else {
            repoActionMessage = "Could not execute repo command."
            return
        }
        let summary = result.output.trimmingCharacters(in: .whitespacesAndNewlines)
        if result.exitCode == 0 {
            repoActionMessage = summary.isEmpty ? "Completed: \(result.command)" : summary
            if result.command.trimmingCharacters(in: .whitespacesAndNewlines).hasPrefix("git commit ") {
                recordTaskCommit(summaryOverride: summary)
            }
        } else {
            repoActionMessage = summary.isEmpty ? "Command failed: \(result.command)" : summary
        }
        await loadRepoSnapshot()
    }

    private func syncTaskDeliveryDraft(force: Bool = false) {
        let runId = activeRun?.id
        let suggested = currentTaskDeliveryRecord?.summaryText
            ?? codeReviewSummary.sourceEventSummary?.trimmingCharacters(in: .whitespacesAndNewlines)
            ?? taskDeliverySummary.summaryText
        guard force || deliveryDraftRunId != runId || deliverySummaryDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return
        }
        deliveryDraftRunId = runId
        deliverySummaryDraft = suggested
    }

    private func markTaskReady() {
        guard let runId = activeRun?.id else { return }
        appState.markTaskReady(
            runId: runId,
            sessionId: appState.selection.sessionId,
            summaryText: deliverySummaryDraft,
            commitMessage: commitMessage
        )
        syncTaskDeliveryDraft(force: true)
    }

    private func recordTaskCommit(summaryOverride: String?) {
        guard let runId = activeRun?.id else { return }
        let normalizedCommitMessage = commitMessage.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedCommitMessage.isEmpty else { return }
        let commitSummary = summaryOverride?.trimmingCharacters(in: .whitespacesAndNewlines)
        appState.noteTaskCommit(
            runId: runId,
            sessionId: appState.selection.sessionId,
            summaryText: deliverySummaryDraft,
            commitMessage: normalizedCommitMessage,
            commitSummary: commitSummary
        )
        syncTaskDeliveryDraft(force: true)
    }

    private func markTaskDelivered() {
        guard let runId = activeRun?.id else { return }
        appState.markTaskDelivered(
            runId: runId,
            sessionId: appState.selection.sessionId,
            summaryText: deliverySummaryDraft
        )
        syncTaskDeliveryDraft(force: true)
    }

    private func publishTaskResult() {
        guard let activeRun else { return }
        appState.publishTaskResult(
            run: activeRun,
            sessionId: appState.selection.sessionId,
            summaryText: deliverySummaryDraft,
            deliveryRecord: currentTaskDeliveryRecord,
            reviewSummary: codeReviewSummary,
            events: events,
            workspacePath: appState.workspacePath
        )
    }

    private func taskDeliveryStatusColor(_ status: SBTaskDeliveryStatus) -> Color {
        switch status {
        case .reviewPending:
            return .orange
        case .ready:
            return .blue
        case .committed:
            return .green
        case .delivered:
            return .accentColor
        }
    }

    private func changedFileExists(_ file: SBRunChangedFile) -> Bool {
        SBWorkspaceFileActions.exists(file, workspacePath: appState.workspacePath)
    }

    private func openChangedFile(_ file: SBRunChangedFile) {
        SBWorkspaceFileActions.open(file, workspacePath: appState.workspacePath)
    }

    private func revealChangedFile(_ file: SBRunChangedFile) {
        SBWorkspaceFileActions.reveal(file, workspacePath: appState.workspacePath)
    }

    private func openReviewAction(_ action: SBWorkspaceReviewAction) {
        appState.openCommandRunner(
            path: action.expectedPath,
            rawCommand: action.rawCommand,
            originTitle: "Code Review Loop",
            originSubtitle: action.subtitle
        )
    }

}

struct RunsView_Previews: PreviewProvider {
    static var previews: some View {
        RunsView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1280, height: 760)
    }
}

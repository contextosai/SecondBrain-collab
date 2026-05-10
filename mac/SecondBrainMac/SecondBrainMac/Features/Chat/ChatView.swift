import SwiftUI

private struct SBChatLiveTraceEvent: Identifiable, Equatable {
    enum Kind {
        case thinking
        case toolCall
        case toolResult
        case status
        case error
    }

    let id = UUID()
    let kind: Kind
    let title: String
    let detail: String
    let createdAt: Date
}

private struct SBPersistedChatRuntimeState: Codable {
    var sessionAgentProfileOverrides: [String: String]
    var draftAgentProfileOverride: String?
    var sessionProviderOverrides: [String: String]
    var draftProviderOverride: String?
    var sessionModelOverrides: [String: String]
    var draftModelOverride: String?
    var slashTranscriptByThread: [String: [SBChatMessage]]
}

private enum SBChatInspectorSection: String, CaseIterable, Identifiable {
    case guide = "Guide"
    case edits = "Edits"
    case delivery = "Delivery"
    case advanced = "Advanced"

    var id: String { rawValue }
}

struct ChatView: View {
    let store: SBStore
    let uiMode: SBUIMode
    @EnvironmentObject var appState: AppState

    @State private var sessions: [SBChatSession] = []
    @State private var selectedSessionId: String?
    @State private var messages: [SBChatMessage] = []
    @State private var inputText: String = ""
    @State private var isLoadingSessions = false
    @State private var isSending = false
    @State private var viewError: String?
    @FocusState private var isInputFocused: Bool
    @State private var liveTraceEvents: [SBChatLiveTraceEvent] = []
    @State private var collapsedTraceEventIDs: Set<SBChatLiveTraceEvent.ID> = []
    @State private var streamingAssistantMessageId: String?
    @State private var slashCommands: [SBChatSlashCommand] = []
    @State private var slashQuery: String = ""
    @State private var selectedSlashCommandId: String?
    @State private var slashCommandText: String = "/help"
    @State private var slashOutput: String = ""
    @State private var sessionAgentProfileOverrides: [String: String] = [:]
    @State private var draftAgentProfileOverride: String?
    @State private var sessionProviderOverrides: [String: String] = [:]
    @State private var draftProviderOverride: String?
    @State private var sessionModelOverrides: [String: String] = [:]
    @State private var draftModelOverride: String?
    @State private var isDraftingNewSession: Bool = false
    @State private var slashTranscriptByThread: [String: [SBChatMessage]] = [:]
    @State private var pendingApprovalRequestId: String?
    @State private var approvalActionInFlight = false
    @State private var lastSlashCommand: String?
    @State private var runReviewRun: SBRun?
    @State private var runReviewEvents: [SBTraceEvent] = []
    @State private var selectedRunReviewFilePath: String?
    @State private var isLoadingRunReview = false
    @State private var repoSnapshot: SBWorkspaceRepoSnapshot = .empty
    @State private var isLoadingRepoSnapshot = false
    @State private var repoActionMessage: String?
    @State private var commitMessage: String = "Review agent task edits"
    @State private var deliverySummaryDraft: String = ""
    @State private var deliveryDraftRunId: String?
    @State private var handledChatPresentationRevision: Int = 0
    @State private var inspectorSection: SBChatInspectorSection = .guide
    @State private var isInspectorVisible = false

    private var filteredSlashCommands: [SBChatSlashCommand] {
        let trimmed = slashQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return slashCommands }
        return slashCommands.filter { row in
            row.name.localizedCaseInsensitiveContains(trimmed)
                || row.group.localizedCaseInsensitiveContains(trimmed)
                || row.description.localizedCaseInsensitiveContains(trimmed)
                || row.example.localizedCaseInsensitiveContains(trimmed)
        }
    }

    private var selectedSlashCommand: SBChatSlashCommand? {
        filteredSlashCommands.first(where: { $0.id == selectedSlashCommandId })
            ?? slashCommands.first(where: { $0.id == selectedSlashCommandId })
            ?? filteredSlashCommands.first
    }

    private var currentSession: SBChatSession? {
        sessions.first(where: { $0.id == selectedSessionId })
    }

    private var availableSlashWorkflowShortcuts: [SBChatWorkflowShortcut] {
        SBChatWorkflowCatalog.availableShortcuts(from: slashCommands)
    }

    private var hasConversationContent: Bool {
        !messages.isEmpty || !liveTraceEvents.isEmpty || isSending
    }

    private var activeRunReviewId: String? {
        appState.selection.runId ?? appState.activeRun?.id
    }

    private var activeRunReview: SBRun? {
        guard let activeRunReviewId else { return nil }
        if let runReviewRun, runReviewRun.id == activeRunReviewId {
            return runReviewRun
        }
        if let activeRun = appState.activeRun, activeRun.id == activeRunReviewId {
            return activeRun
        }
        return nil
    }

    private var runCodeReviewSummary: SBRunCodeReviewSummary {
        SBRunCodeReviewSummary.derive(from: runReviewEvents)
    }

    private var selectedRunReviewFile: SBRunChangedFile? {
        if let selectedRunReviewFilePath,
           let matched = runCodeReviewSummary.file(path: selectedRunReviewFilePath)
        {
            return matched
        }
        return runCodeReviewSummary.files.first
    }

    private var runReviewActions: [SBWorkspaceReviewAction] {
        SBWorkspaceReviewActions.derive(summary: runCodeReviewSummary, selectedFile: selectedRunReviewFile)
    }

    private var selectedRepoFileState: SBWorkspaceRepoFileState? {
        repoSnapshot.file(path: selectedRunReviewFile?.path)
    }

    private var currentTaskDeliveryRecord: SBTaskDeliveryRecord? {
        appState.taskDeliveryRecord(for: activeRunReview?.id)
    }

    private var latestAssistantSummaryText: String? {
        messages.last(where: { $0.role == .assistant })?.text
    }

    private var taskDeliverySummary: SBTaskDeliverySummary {
        SBTaskDeliverySummary.derive(
            run: activeRunReview,
            reviewSummary: runCodeReviewSummary,
            repoSnapshot: repoSnapshot,
            record: currentTaskDeliveryRecord,
            assistantSummary: latestAssistantSummaryText
        )
    }

    private var selectedTaskResultRecord: SBTaskResultRecord? {
        appState.taskResultRecord(id: appState.selection.taskResultId)
    }

    private var currentTaskResultRecord: SBTaskResultRecord? {
        guard let runId = activeRunReview?.id else { return nil }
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

    private var chatSupervisionSummary: SBChatSupervisionSummary {
        SBChatSupervisionSummary.derive(
            sessionTitle: currentSession.map(sessionTitle(for:)) ?? messages.last(where: { $0.role == .user })?.text,
            run: activeRunReview,
            pendingApprovalRequestId: pendingApprovalRequestId,
            reviewSummary: runCodeReviewSummary,
            deliverySummary: taskDeliverySummary,
            resultRecord: currentTaskResultRecord
        )
    }

    private var chatWorkspaceGuide: SBChatWorkspaceGuide {
        SBChatWorkspaceGuide.derive(
            supervision: chatSupervisionSummary,
            pendingApprovalRequestId: pendingApprovalRequestId,
            run: activeRunReview,
            reviewSummary: runCodeReviewSummary,
            resultRecord: currentTaskResultRecord
        )
    }

    private var chatWorkspacePresentation: SBChatWorkspacePresentation {
        SBChatWorkspacePresentation.derive(
            pendingApprovalRequestId: pendingApprovalRequestId,
            run: activeRunReview,
            reviewSummary: runCodeReviewSummary,
            resultRecord: currentTaskResultRecord
        )
    }

    private var workspaceNotice: SBWorkspaceNotice? {
        SBWorkspaceNotice.derive(
            mode: uiMode,
            diagnostics: appState.serviceDiagnostics,
            liveErrorMessage: viewError
        )
    }

    private var inlineErrorMessage: String? {
        let trimmed = viewError?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !trimmed.isEmpty else { return nil }
        return workspaceNotice == nil ? trimmed : nil
    }

    private var conversationDisplayTitle: String {
        let rawTitle = currentSession.map(sessionTitle(for:)) ?? "New Conversation"
        let normalized = rawTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        guard normalized.count > 72 else { return normalized }
        let prefix = normalized.prefix(69).trimmingCharacters(in: .whitespacesAndNewlines)
        return "\(prefix)…"
    }

    var body: some View {
        HSplitView {
            sessionRail
                .frame(minWidth: 270, idealWidth: 290, maxWidth: 360)

            if isInspectorVisible {
                HSplitView {
                    conversationWorkspace

                    operationsRail
                        .frame(minWidth: 300, idealWidth: 324, maxWidth: 380)
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            } else {
                conversationWorkspace
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .animation(.easeInOut(duration: 0.18), value: isInspectorVisible)
        .task {
            loadPersistedRuntimeState()
            await loadSessions()
            loadSlashCommands()
            await loadActiveRunReview()
            await loadRepoSnapshot()
            syncTaskDeliveryDraft(force: true)
            applyChatPresentationRequestIfNeeded()
        }
        .onAppear {
            isInputFocused = true
            if chatWorkspacePresentation.shouldShowInspectorByDefault {
                isInspectorVisible = true
            }
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await loadSessions() }
        }
        .onChange(of: appState.dataRevision) { _ in
            Task { await loadSessions() }
            Task { await loadActiveRunReview() }
            Task { await loadRepoSnapshot() }
            syncTaskDeliveryDraft(force: true)
        }
        .onChange(of: appState.workspacePath) { _ in
            loadSlashCommands()
            Task { await loadRepoSnapshot() }
        }
        .onChange(of: appState.selection.runId) { _ in
            Task { await loadActiveRunReview() }
        }
        .onChange(of: appState.activeRun?.id) { _ in
            Task { await loadActiveRunReview() }
        }
        .onChange(of: activeRunReview?.id) { _ in
            syncTaskDeliveryDraft(force: true)
            if chatWorkspacePresentation.shouldShowInspectorByDefault {
                isInspectorVisible = true
            }
        }
        .onChange(of: pendingApprovalRequestId) { newValue in
            if newValue != nil && chatWorkspacePresentation.shouldShowInspectorByDefault {
                isInspectorVisible = true
            }
        }
        .onChange(of: selectedSessionId) { newValue in
            guard let sid = newValue else { return }
            isDraftingNewSession = false
            appState.selection.sessionId = sid
            Task { await loadMessages(sessionId: sid) }
            isInputFocused = true
        }
        .onChange(of: appState.selection.sessionId) { newValue in
            guard let newValue, selectedSessionId != newValue else { return }
            isDraftingNewSession = false
            selectedSessionId = newValue
        }
        .onChange(of: appState.chatPresentation.requestRevision) { _ in
            applyChatPresentationRequestIfNeeded()
        }
        .onChange(of: selectedSlashCommandId) { _ in
            guard let command = selectedSlashCommand else { return }
            slashCommandText = command.example.isEmpty ? command.usage : command.example
        }
        .selectableTextContent()
    }

    private var sessionRail: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                SectionHeader(title: "Conversations", subtitle: "Recent threads and draft context")
                Spacer()
                Button("New") { startDraftSession() }
                    .buttonStyle(.borderedProminent)
                Button("Refresh") { Task { await loadSessions() } }
                    .buttonStyle(.bordered)
            }

            panelCard {
                HStack(spacing: 8) {
                    TagChip(text: "\(sessions.count) Threads")
                    TagChip(text: isDraftingNewSession ? "Draft" : "Live")
                    TagChip(text: "\(slashCommands.count) Slash")
                }
                if isDraftingNewSession {
                    Text("Draft mode stays pinned until the next assistant response binds this thread to a persisted session.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else if let currentSession {
                    Text("Active thread uses \(currentSession.modelName) and keeps chat-specific runtime overrides in place.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    Text("Select a session or start a new thread to begin composing.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Group {
                if isLoadingSessions && sessions.isEmpty {
                    ProgressView("Loading sessions…")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if sessions.isEmpty {
                    EmptyStateView(
                        icon: "bubble.left.and.bubble.right",
                        title: "No conversations yet",
                        subtitle: "Start a new chat or launch a workflow from the operator rail."
                    )
                } else {
                    List(selection: $selectedSessionId) {
                        ForEach(sessions) { session in
                            sessionListRow(session)
                                .tag(Optional(session.id))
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
        .frame(minWidth: 270, maxWidth: 310, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var conversationWorkspace: some View {
        VStack(spacing: 0) {
            conversationHeaderBar

            if hasInlineStatusSurface {
                Divider()
                inlineStatusSurface
                    .padding(16)
            } else {
                Divider()
            }

            conversationTimeline
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 0) {
                Divider()
                composerPanel
            }
        }
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var operationsRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Tools")
                            .font(.headline)
                        Text("Open only the section you need, then get back to the thread.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button {
                        isInspectorVisible = false
                    } label: {
                        Image(systemName: "sidebar.right")
                    }
                    .buttonStyle(.bordered)
                }

                Picker("Rail Section", selection: $inspectorSection) {
                    ForEach(SBChatInspectorSection.allCases) { section in
                        Text(section.rawValue).tag(section)
                    }
                }
                .pickerStyle(.segmented)

                switch inspectorSection {
                case .guide:
                    guideOverviewCard
                    if !availableSlashWorkflowShortcuts.isEmpty {
                        workflowShortcutsCard
                    }
                case .edits:
                    runReviewCard
                    runReviewActionsCard
                    repoSnapshotCard
                case .delivery:
                    taskDeliveryCard
                case .advanced:
                    runtimeControlsCard
                    sessionMetadataCard
                    slashCommandStudioCard
                }
            }
            .padding(16)
        }
        .frame(minWidth: 300, maxWidth: 348, maxHeight: .infinity, alignment: .topLeading)
        .textSelection(.enabled)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    @ViewBuilder
    private var inlineStatusSurface: some View {
        if let pendingApprovalRequestId, !pendingApprovalRequestId.isEmpty {
            approvalBannerCard(requestId: pendingApprovalRequestId)
        } else if let workspaceNotice {
            WorkspaceNoticeCard(
                notice: workspaceNotice,
                primaryActionTitle: "Retry",
                primaryAction: { Task { await loadSessions() } },
                secondaryActionTitle: "Open Settings",
                secondaryAction: { appState.navigate(to: .section(.settings)) }
            )
        } else if let inlineErrorMessage {
            BannerView(
                banner: SBConnectivityBanner(level: .error, message: inlineErrorMessage),
                retryAction: { Task { await loadSessions() } }
            )
        }
    }

    private var hasInlineStatusSurface: Bool {
        pendingApprovalRequestId != nil || workspaceNotice != nil || inlineErrorMessage != nil
    }

    private var conversationHeaderBar: some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 8) {
                    Image(systemName: currentSession == nil ? "square.and.pencil" : "bubble.left.and.text.bubble.right.fill")
                        .foregroundStyle(Color.accentColor)
                    Text(conversationDisplayTitle)
                        .font(.title3.weight(.semibold))
                        .lineLimit(1)
                }

                HStack(spacing: 8) {
                    ContextChip(text: chatWorkspacePresentation.statusText)
                    if let activeRunReview {
                        ContextChip(text: "Run \(activeRunReview.status.rawValue.capitalized)")
                    }
                    if runCodeReviewSummary.hasChanges {
                        ContextChip(text: "\(runCodeReviewSummary.files.count) Edits")
                    }
                    if currentTaskResultRecord != nil {
                        ContextChip(text: taskResultLineageSummary.historyLabel)
                    }
                }

                Text(chatWorkspacePresentation.statusDetail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }

            Spacer(minLength: 0)

            HStack(spacing: 8) {
                ContextChip(text: isSending ? "Busy" : "Ready")

                Menu {
                    ForEach(SBChatInspectorSection.allCases) { section in
                        Button(section.rawValue) {
                            inspectorSection = section
                            isInspectorVisible = true
                        }
                    }
                } label: {
                    Label(isInspectorVisible ? inspectorSection.rawValue : "Tools", systemImage: "slider.horizontal.3")
                }
                .menuStyle(.borderlessButton)
                .fixedSize()

                Button(isInspectorVisible ? "Hide Tools" : "Show Tools") {
                    isInspectorVisible.toggle()
                }
                .buttonStyle(.bordered)
            }
        }
        .padding(16)
    }

    private var conversationTimeline: some View {
        Group {
            if hasConversationContent {
                ScrollViewReader { proxy in
                    ScrollView(.vertical) {
                        LazyVStack(alignment: .leading, spacing: 14) {
                            ForEach(Array(messages.enumerated()), id: \.element.id) { index, message in
                                messageBubble(
                                    message,
                                    showRoleBadge: shouldShowRoleBadge(at: index),
                                    showTimestamp: shouldShowTimestamp(at: index)
                                )
                                .id(message.id)
                            }

                            if !liveTraceEvents.isEmpty {
                                liveTraceDeck
                            }

                            if isSending {
                                HStack(spacing: 8) {
                                    ProgressView()
                                        .controlSize(.small)
                                    Text("Waiting for assistant…")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                .padding(12)
                                .background(Color.secondary.opacity(0.08))
                                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                            }

                            Color.clear
                                .frame(height: 8)
                                .id("chat-bottom-anchor")
                        }
                        .padding(20)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .scrollIndicators(.visible, axes: [.vertical])
                    .textSelection(.enabled)
                    .onChange(of: messages.count) { _ in
                        withAnimation { proxy.scrollTo("chat-bottom-anchor", anchor: .bottom) }
                    }
                }
            } else {
                conversationEmptyState
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var conversationEmptyState: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 8) {
                Text(chatWorkspaceGuide.emptyStateTitle)
                    .font(.title3.weight(.semibold))
                Text(chatWorkspaceGuide.emptyStateDetail)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: 480, alignment: .leading)
            }

            HStack(spacing: 8) {
                ForEach(Array(SBIntentPromptTemplate.desktopAgent.prefix(2))) { template in
                    Button(template.title) {
                        applyPromptTemplate(template)
                    }
                    .buttonStyle(.bordered)
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                Text("How to start")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Text("Use the composer below for the first concrete ask. The rail keeps prior threads, edits, and delivery state available when they become relevant.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            if !availableSlashWorkflowShortcuts.isEmpty {
                HStack(spacing: 10) {
                    ForEach(Array(availableSlashWorkflowShortcuts.prefix(3))) { shortcut in
                        Button(shortcut.title) {
                            runSlashShortcut(shortcut)
                        }
                        .buttonStyle(.bordered)
                        .disabled(isSending)
                        .help("\(shortcut.command)\n\(shortcut.subtitle)")
                    }
                }
            }
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var liveTraceDeck: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Live Trace")
                        .font(.headline)
                    Text("Thinking, tool calls, approvals, and completion events for the active turn.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                if hasCollapsedTraceCards {
                    Button("Expand All") { setAllTraceCards(expanded: true) }
                        .font(.caption)
                }
                if hasExpandedTraceCards {
                    Button("Collapse All") { setAllTraceCards(expanded: false) }
                        .font(.caption)
                }
            }

            ForEach(liveTraceEvents) { event in
                liveTraceCard(event)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background(Color.secondary.opacity(0.06))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private var composerPanel: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Text(inputText.trimmingCharacters(in: .whitespacesAndNewlines).hasPrefix("/") ? "Slash command" : chatWorkspaceGuide.composerHint)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                if isSending {
                    Text("Assistant Busy")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            ZStack(alignment: .topLeading) {
                if inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    Text(chatWorkspaceGuide.composerHint)
                        .font(.body)
                        .foregroundStyle(.tertiary)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 16)
                }

                TextEditor(text: $inputText)
                    .font(.body)
                    .scrollContentBackground(.hidden)
                    .focused($isInputFocused)
                    .disabled(isSending)
                    .padding(10)
                    .background(Color.clear)
            }
            .frame(minHeight: 90, maxHeight: 132)
            .background(Color.secondary.opacity(0.08))
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))

            HStack(spacing: 10) {
                Menu("Use a Scaffold") {
                    ForEach(SBIntentPromptTemplate.desktopAgent) { template in
                        Button(template.title) {
                            applyPromptTemplate(template)
                        }
                    }
                }
                .disabled(isSending)

                Spacer()

                if pendingApprovalRequestId != nil {
                    Button("Open Approval") {
                        inspectorSection = .guide
                        isInspectorVisible = true
                    }
                    .buttonStyle(.bordered)
                }

                Button("Send") { sendNow() }
                    .buttonStyle(.borderedProminent)
                    .disabled(isSending || inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(16)
        .background(.regularMaterial)
    }

    private var guideOverviewCard: some View {
        panelCard {
            SectionHeader(title: "What Matters Now", subtitle: "Use this when you need guidance, not as permanent chrome.")

            VStack(alignment: .leading, spacing: 10) {
                Text(chatWorkspaceGuide.focusTitle)
                    .font(.headline)
                Text(chatWorkspaceGuide.focusDetail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            metadataLine(label: "Now", value: chatWorkspaceGuide.focusTitle)
            metadataLine(label: "Next", value: chatWorkspaceGuide.nextTitle)
            metadataLine(label: "Verify", value: chatWorkspaceGuide.nextDetail)
            metadataLine(label: "If needed", value: chatWorkspaceGuide.recoveryDetail)

            if pendingApprovalRequestId != nil {
                Button("Open Approval Boundary") {
                    guard let pendingApprovalRequestId else { return }
                    appState.navigate(to: .approval(pendingApprovalRequestId))
                }
                .buttonStyle(.borderedProminent)
            }
        }
    }

    private var runtimeControlsCard: some View {
        panelCard {
            SectionHeader(title: "Runtime", subtitle: "Low-level execution controls for this thread")
            metadataLine(label: "Agent profile", value: effectiveAgentProfile(for: selectedSessionId) ?? "default")
            metadataLine(label: "Provider", value: effectiveProvider(for: selectedSessionId))
            metadataLine(label: "Model", value: effectiveModel(for: selectedSessionId) ?? "provider default")

            HStack(spacing: 8) {
                Button("Pin Latest") {
                    Task { await pinLatest() }
                }
                .buttonStyle(.bordered)

                Button("Reset Runtime") {
                    resetRuntimeOverridesForCurrentThread()
                }
                .buttonStyle(.bordered)

                if pendingApprovalRequestId != nil {
                    Button("Open Approvals") {
                        guard let pendingApprovalRequestId else { return }
                        appState.navigate(to: .approval(pendingApprovalRequestId))
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
    }

    private var sessionMetadataCard: some View {
        panelCard {
            SectionHeader(title: "Session Detail", subtitle: "Metadata, export, and utility actions")

            if let currentSession {
                metadataLine(label: "Session", value: currentSession.id)
                metadataLine(label: "Title", value: sessionTitle(for: currentSession))
                metadataLine(label: "Updated", value: currentSession.updatedAt.formatted(date: .abbreviated, time: .shortened))
                metadataLine(label: "Model", value: currentSession.modelName)
                metadataLine(label: "Messages", value: "\(messages.count)")

                if let latency = currentSession.latencyMs {
                    metadataLine(label: "Latency", value: "\(latency) ms")
                }
                if let cost = currentSession.costUsd {
                    metadataLine(label: "Cost", value: String(format: "$%.2f", cost))
                }

                HStack(spacing: 8) {
                    Button("Copy Thread") { copyConversationToClipboard() }
                        .buttonStyle(.bordered)
                        .disabled(messages.isEmpty && liveTraceEvents.isEmpty)

                    Button("Copy Link") {
                        guard let selectedSessionId else { return }
                        DeepLinkRouter.copyLink(for: .session(selectedSessionId))
                    }
                    .buttonStyle(.bordered)
                    .disabled(selectedSessionId == nil)
                }
            } else {
                Text("Draft thread")
                    .font(.headline)
                Text("The current conversation has not been persisted yet. Runtime overrides and slash output stay local until a response binds the draft to a session ID.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private var runReviewCard: some View {
        panelCard {
            SectionHeader(title: "Task Edits", subtitle: "Focused run review and repo handoff without leaving chat")

            if isLoadingRunReview {
                ProgressView("Loading task edits…")
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else if let activeRunReview {
                metadataLine(label: "Run", value: activeRunReview.id)
                metadataLine(label: "Status", value: activeRunReview.status.rawValue.capitalized)
                metadataLine(label: "Command", value: activeRunReview.title)

                HStack(spacing: 8) {
                    Button("Open Runs") {
                        appState.navigate(to: .run(activeRunReview.id))
                    }
                    .buttonStyle(.bordered)

                    Button("Git Status") {
                        appState.openCommandRunner(rawCommand: "git status --short")
                    }
                    .buttonStyle(.bordered)
                }

                if runCodeReviewSummary.hasChanges {
                    HStack(spacing: 10) {
                        summaryMetric(value: "\(runCodeReviewSummary.files.count)", label: "Files")
                        summaryMetric(value: "\(runCodeReviewSummary.diffCandidateCount)", label: "Diffs")
                        summaryMetric(value: runCodeReviewSummary.primaryDiffText == nil ? "No" : "Yes", label: "Patch")
                    }

                    ForEach(runCodeReviewSummary.files.prefix(4)) { file in
                        runReviewFileRow(file)
                    }

                    if let selectedRunReviewFile {
                        runReviewInspector(selectedRunReviewFile)
                    }
                } else {
                    Text("No changed files or patch evidence are available for the focused run yet.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } else {
                Text("No active run is linked to this chat yet. Start work in Terminal or select a run to review task edits here.")
                    .font(.caption)
                    .foregroundStyle(.secondary)

                Button("Open Runs") {
                    appState.navigate(to: .section(.runs))
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private var runReviewActionsCard: some View {
        panelCard {
            SectionHeader(title: "Review Decisions", subtitle: "Accept, reject, and draft commits for the focused task edits")

            if activeRunReview != nil {
                ForEach(runReviewActions) { action in
                    Button {
                        openRunReviewAction(action)
                    } label: {
                        runReviewActionLabel(action)
                    }
                    .buttonStyle(.plain)
                }
            } else {
                Text("Review actions appear here once a run is attached to the current chat.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private var repoSnapshotCard: some View {
        panelCard {
            SectionHeader(title: "Repo State", subtitle: "Stage, unstage, discard, and commit task edits inside the app")

            if isLoadingRepoSnapshot {
                ProgressView("Refreshing repo state…")
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                HStack(spacing: 10) {
                    summaryMetric(value: "\(repoSnapshot.stagedCount)", label: "Staged")
                    summaryMetric(value: "\(repoSnapshot.unstagedCount)", label: "Unstaged")
                    summaryMetric(value: "\(repoSnapshot.untrackedCount)", label: "Untracked")
                }

                if let branchLabel = repoSnapshot.branchLabel, !branchLabel.isEmpty {
                    metadataLine(label: "Branch", value: branchLabel)
                }

                if let selectedRunReviewFile {
                    metadataLine(
                        label: "Selected file",
                        value: selectedRepoFileState?.statusLabel ?? "No live repo delta"
                    )

                    HStack(spacing: 8) {
                        Button("Stage") {
                            Task { await performRepoAction(SBWorkspaceFileActions.gitAddCommand(for: selectedRunReviewFile.path)) }
                        }
                        .buttonStyle(.bordered)
                        .disabled(isLoadingRepoSnapshot || selectedRepoFileState == nil)

                        Button("Unstage") {
                            Task { await performRepoAction(SBWorkspaceFileActions.gitUnstageCommand(for: selectedRunReviewFile.path)) }
                        }
                        .buttonStyle(.bordered)
                        .disabled(!(selectedRepoFileState?.isStaged ?? false) || isLoadingRepoSnapshot)

                        Button("Discard") {
                            Task { await performRepoAction(SBWorkspaceFileActions.gitRestoreWorkTreeCommand(for: selectedRunReviewFile.path)) }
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
            SectionHeader(title: "Task Delivery", subtitle: "Finalize the task outcome, commit state, and handoff summary")

            if let activeRunReview {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(taskDeliverySummary.title)
                            .font(.subheadline.weight(.semibold))
                        Text(taskDeliverySummary.subtitle)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    ContextChip(text: taskDeliverySummary.badgeText)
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

                Text("Run \(activeRunReview.id) keeps the same delivery record across Chat and Runs.")
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            } else {
                Text("Attach a run to this conversation to record commit state and final delivery details for the task.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func runReviewFileRow(_ file: SBRunChangedFile) -> some View {
        let isSelected = file.path == selectedRunReviewFile?.path

        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(file.displayName)
                        .font(.subheadline.weight(.semibold))
                    Text(file.path)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
                Spacer()
                if file.diffText != nil {
                    ContextChip(text: "Patch")
                }
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(isSelected ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .contentShape(Rectangle())
        .onTapGesture {
            selectedRunReviewFilePath = file.path
        }
    }

    private func runReviewInspector(_ file: SBRunChangedFile) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(file.absolutePath(workspacePath: appState.workspacePath))
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(.secondary)
                .textSelection(.enabled)

            HStack(spacing: 8) {
                Button("Open File") {
                    SBWorkspaceFileActions.open(file, workspacePath: appState.workspacePath)
                }
                .buttonStyle(.bordered)
                .disabled(!SBWorkspaceFileActions.exists(file, workspacePath: appState.workspacePath))

                Button("Reveal") {
                    SBWorkspaceFileActions.reveal(file, workspacePath: appState.workspacePath)
                }
                .buttonStyle(.bordered)
                .disabled(!SBWorkspaceFileActions.exists(file, workspacePath: appState.workspacePath))

                Button("Copy Path") {
                    SBWorkspaceFileActions.copyPath(file, workspacePath: appState.workspacePath)
                }
                .buttonStyle(.bordered)

                Button("Diff In Terminal") {
                    appState.openCommandRunner(rawCommand: SBWorkspaceFileActions.gitDiffCommand(for: file.path))
                }
                .buttonStyle(.bordered)
            }

            if let diffText = runCodeReviewSummary.diffText(for: file.path) {
                DiffViewer(text: diffText)
                    .frame(minHeight: 120, maxHeight: 220)

                Button("Copy Diff") {
                    SBClipboard.copy(diffText)
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private func runReviewActionLabel(_ action: SBWorkspaceReviewAction) -> some View {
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

    private func openRunReviewAction(_ action: SBWorkspaceReviewAction) {
        appState.openCommandRunner(
            path: action.expectedPath,
            rawCommand: action.rawCommand,
            originTitle: "Task Edits",
            originSubtitle: action.subtitle
        )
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
        let runId = activeRunReview?.id
        let suggested = currentTaskDeliveryRecord?.summaryText
            ?? latestAssistantSummaryText?.trimmingCharacters(in: .whitespacesAndNewlines)
            ?? taskDeliverySummary.summaryText
        guard force || deliveryDraftRunId != runId || deliverySummaryDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return
        }
        deliveryDraftRunId = runId
        deliverySummaryDraft = suggested
    }

    private func markTaskReady() {
        guard let runId = activeRunReview?.id else { return }
        appState.markTaskReady(
            runId: runId,
            sessionId: selectedSessionId ?? currentSession?.id,
            summaryText: deliverySummaryDraft,
            commitMessage: commitMessage
        )
        syncTaskDeliveryDraft(force: true)
    }

    private func recordTaskCommit(summaryOverride: String?) {
        guard let runId = activeRunReview?.id else { return }
        let normalizedCommitMessage = commitMessage.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedCommitMessage.isEmpty else { return }
        let commitSummary = summaryOverride?.trimmingCharacters(in: .whitespacesAndNewlines)
        appState.noteTaskCommit(
            runId: runId,
            sessionId: selectedSessionId ?? currentSession?.id,
            summaryText: deliverySummaryDraft,
            commitMessage: normalizedCommitMessage,
            commitSummary: commitSummary
        )
        syncTaskDeliveryDraft(force: true)
    }

    private func markTaskDelivered() {
        guard let runId = activeRunReview?.id else { return }
        appState.markTaskDelivered(
            runId: runId,
            sessionId: selectedSessionId ?? currentSession?.id,
            summaryText: deliverySummaryDraft
        )
        syncTaskDeliveryDraft(force: true)
    }

    private func publishTaskResult() {
        guard let activeRunReview else { return }
        appState.publishTaskResult(
            run: activeRunReview,
            sessionId: selectedSessionId ?? currentSession?.id,
            summaryText: deliverySummaryDraft,
            deliveryRecord: currentTaskDeliveryRecord,
            reviewSummary: runCodeReviewSummary,
            events: runReviewEvents,
            workspacePath: appState.workspacePath
        )
    }

    private var workflowShortcutsCard: some View {
        panelCard {
            SectionHeader(title: "Recommended Workflows", subtitle: "High-value slash flows discovered from the active repo")

            VStack(alignment: .leading, spacing: 8) {
                ForEach(availableSlashWorkflowShortcuts.prefix(4)) { shortcut in
                    Button {
                        runSlashShortcut(shortcut)
                    } label: {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(shortcut.title)
                                .font(.subheadline.weight(.semibold))
                                .frame(maxWidth: .infinity, alignment: .leading)
                            Text(shortcut.subtitle)
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .lineLimit(2)
                        }
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.bordered)
                    .disabled(isSending)
                    .help(shortcut.command)
                }
            }

            Text("Each workflow keeps execution in the current conversation so approvals, model overrides, and slash transcript state remain visible.")
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
    }

    private var slashCommandStudioCard: some View {
        panelCard {
            SectionHeader(title: "Slash Studio", subtitle: "REPL parity bridge to `sb chat`")
            Text("Commands are discovered from `brain/chat/commands/registry.py` and can be run inline against the current session.")
                .font(.caption)
                .foregroundStyle(.secondary)

            TextField("Filter slash commands", text: $slashQuery)
                .textFieldStyle(.roundedBorder)

            List(selection: $selectedSlashCommandId) {
                ForEach(filteredSlashCommands) { command in
                    VStack(alignment: .leading, spacing: 4) {
                        Text(command.usage)
                            .font(.system(.caption, design: .monospaced))
                        Text("\(command.group) • \(command.description)")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                    .padding(.vertical, 2)
                    .tag(Optional(command.id))
                }
            }
            .frame(minHeight: 140, maxHeight: 210)
            .listStyle(.plain)

            if let selectedSlashCommand {
                VStack(alignment: .leading, spacing: 4) {
                    Text(selectedSlashCommand.description)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    if !selectedSlashCommand.example.isEmpty {
                        Text("Example: \(selectedSlashCommand.example)")
                            .font(.caption2)
                            .foregroundStyle(.tertiary)
                    }
                }
            }

            HStack(spacing: 8) {
                TextField("/help", text: $slashCommandText)
                    .textFieldStyle(.roundedBorder)
                Button(isSending ? "Running…" : "Run") {
                    runSlashFromInspector()
                }
                .buttonStyle(.borderedProminent)
                .disabled(isSending || slashCommandText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            if !slashOutput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                ScrollView([.vertical, .horizontal]) {
                    Text(slashOutput)
                        .font(.system(.caption, design: .monospaced))
                        .fixedSize(horizontal: true, vertical: false)
                        .frame(maxWidth: .infinity, alignment: .topLeading)
                        .textSelection(.enabled)
                }
                .scrollIndicators(.visible, axes: [.vertical, .horizontal])
                .frame(minHeight: 120, maxHeight: 180)
                .padding(10)
                .background(Color.secondary.opacity(0.08))
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
        }
    }

    private func approvalBannerCard(requestId: String) -> some View {
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: "checkmark.shield")
                .font(.title3)
            VStack(alignment: .leading, spacing: 4) {
                Text("Approval required")
                    .font(.headline)
                Text(requestId)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button("Approve") {
                Task { await approvePendingApprovalRequest(retryLastSlash: false) }
            }
            .buttonStyle(.borderedProminent)
            .disabled(approvalActionInFlight || isSending)

            if let lastSlashCommand, !lastSlashCommand.isEmpty {
                Button("Approve & Re-run Slash") {
                    Task { await approvePendingApprovalRequest(retryLastSlash: true) }
                }
                .buttonStyle(.bordered)
                .disabled(approvalActionInFlight || isSending)
            }

            Button("Open Approvals") {
                appState.navigate(to: .approval(requestId))
            }
            .buttonStyle(.bordered)
        }
        .padding(14)
        .background(Color.orange.opacity(0.14))
        .foregroundStyle(.orange)
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func sessionListRow(_ session: SBChatSession) -> some View {
        let isSelected = session.id == selectedSessionId

        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(sessionTitle(for: session))
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(2)
                    Text(session.id)
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                        .lineLimit(1)
                }
                Spacer()
                if isSelected {
                    Text("Live")
                        .font(.caption2.weight(.semibold))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(Color.accentColor.opacity(0.14))
                        .foregroundStyle(Color.accentColor)
                        .clipShape(Capsule())
                }
            }

            HStack {
                Label(session.updatedAt.formatted(date: .abbreviated, time: .shortened), systemImage: "clock")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Spacer()
                Text(session.modelName)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
            }
        }
        .padding(12)
        .background(isSelected ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func summaryMetric(value: String, label: String) -> some View {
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

    private func panelCard<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12, content: content)
            .padding(14)
            .background(Color.secondary.opacity(0.07))
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .selectableTextContent()
    }

    private func applyPromptTemplate(_ template: SBIntentPromptTemplate) {
        let trimmed = inputText.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            inputText = template.prompt
        } else if !trimmed.contains(template.prompt.trimmingCharacters(in: .whitespacesAndNewlines)) {
            inputText = "\(trimmed)\n\n\(template.prompt)"
        }
        isInputFocused = true
    }

    private func applyChatPresentationRequestIfNeeded() {
        guard handledChatPresentationRevision != appState.chatPresentation.requestRevision else { return }
        handledChatPresentationRevision = appState.chatPresentation.requestRevision
        startDraftSession()
        if let draft = appState.chatPresentation.requestedDraftText {
            inputText = draft
        }
        appState.consumeChatPresentationRequest(clearDraft: true)
        isInputFocused = true
    }

    private func startDraftSession() {
        isDraftingNewSession = true
        selectedSessionId = nil
        appState.selection.sessionId = nil
        messages = []
        inputText = ""
        liveTraceEvents = []
        collapsedTraceEventIDs.removeAll()
        pendingApprovalRequestId = nil
        resetRuntimeOverridesForCurrentThread()
    }

    private func messageBubble(_ message: SBChatMessage, showRoleBadge: Bool, showTimestamp: Bool) -> some View {
        VStack(alignment: message.role == .user ? .trailing : .leading, spacing: 4) {
            if showRoleBadge {
                Text(message.role.rawValue.capitalized)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            HStack(alignment: .bottom, spacing: 8) {
                if message.role == .assistant {
                    Image("BrandLogo")
                        .resizable()
                        .interpolation(.high)
                        .frame(width: 20, height: 20)
                        .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
                }
                Text(message.text)
                    .textSelection(.enabled)
                    .padding(10)
                    .background(message.role == .user ? Color.accentColor.opacity(0.15) : Color.secondary.opacity(0.12))
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .frame(maxWidth: 640, alignment: message.role == .user ? .trailing : .leading)
                    .contextMenu {
                        Button("Copy Message") { copyText(message.text) }
                    }
            }
            .frame(maxWidth: .infinity, alignment: message.role == .user ? .trailing : .leading)
            if showTimestamp {
                Text(message.createdAt, format: .dateTime.hour().minute())
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }
        }
        .frame(maxWidth: .infinity, alignment: message.role == .user ? .trailing : .leading)
        .padding(.vertical, showRoleBadge ? 2 : 0)
    }

    private func liveTraceCard(_ event: SBChatLiveTraceEvent) -> some View {
        let baseColor = traceColor(for: event.kind)
        let isCollapsed = collapsedTraceEventIDs.contains(event.id)

        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Button(action: { toggleTraceCard(event.id) }) {
                    HStack(spacing: 6) {
                        Image(systemName: isCollapsed ? "chevron.right" : "chevron.down")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(baseColor)
                        Text(event.title)
                            .font(.caption.weight(.semibold))
                    }
                }
                .buttonStyle(.plain)
                Spacer()
                Text(event.createdAt, format: .dateTime.hour().minute().second())
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            if isCollapsed {
                Text(tracePreview(for: event.detail))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .textSelection(.enabled)
            } else {
                Text(event.detail)
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
        .padding(10)
        .background(baseColor.opacity(0.12))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .stroke(baseColor.opacity(0.35), lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .contextMenu {
            Button("Copy Trace Detail") { copyText(event.detail) }
        }
    }

    private func traceColor(for kind: SBChatLiveTraceEvent.Kind) -> Color {
        switch kind {
        case .thinking:
            return .blue
        case .toolCall:
            return .orange
        case .toolResult:
            return .green
        case .status:
            return .secondary
        case .error:
            return .red
        }
    }

    private func sessionTitle(for session: SBChatSession) -> String {
        let trimmed = session.title.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty || trimmed == session.id {
            return "Untitled session"
        }
        return trimmed
    }

    private func loadSessions(preferredSessionId: String? = nil, loadThread: Bool = true) async {
        isLoadingSessions = true
        defer { isLoadingSessions = false }

        sessions = await store.fetchChatSessions()
        viewError = store.latestLiveErrorMessage()

        if isDraftingNewSession,
           preferredSessionId == nil,
           appState.selection.sessionId == nil,
           selectedSessionId == nil
        {
            // Keep draft transcript visible and avoid snapping to another session.
            return
        }

        let preferred = preferredSessionId ?? appState.selection.sessionId ?? selectedSessionId
        if let preferred, sessions.contains(where: { $0.id == preferred }) {
            selectedSessionId = preferred
        } else if let current = selectedSessionId, sessions.contains(where: { $0.id == current }) {
            selectedSessionId = current
        } else {
            selectedSessionId = sessions.first?.id
        }

        if loadThread, let sid = selectedSessionId {
            await loadMessages(sessionId: sid)
        } else if selectedSessionId == nil, !isDraftingNewSession {
            messages = []
        }
    }

    private func loadMessages(sessionId: String) async {
        let persisted = await store.fetchChatMessages(sessionId: sessionId)
        let overlay = slashTranscriptByThread[sessionId, default: []]
        messages = mergeMessages(persisted: persisted, overlay: overlay)
        viewError = store.latestLiveErrorMessage()
    }

    private func loadActiveRunReview() async {
        let targetRunId = activeRunReviewId?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let targetRunId, !targetRunId.isEmpty else {
            runReviewRun = nil
            runReviewEvents = []
            selectedRunReviewFilePath = nil
            isLoadingRunReview = false
            return
        }

        isLoadingRunReview = true
        defer { isLoadingRunReview = false }
        let detail = await store.fetchRunDetail(id: targetRunId)
        let events = await store.fetchTraceEvents(runId: targetRunId)
        guard activeRunReviewId?.trimmingCharacters(in: .whitespacesAndNewlines) == targetRunId else { return }

        runReviewRun = detail ?? (appState.activeRun?.id == targetRunId ? appState.activeRun : nil)
        runReviewEvents = events
        selectedRunReviewFilePath = SBRunCodeReviewSummary.derive(from: events).files.first?.path
    }

    private func loadRepoSnapshot() async {
        isLoadingRepoSnapshot = true
        defer { isLoadingRepoSnapshot = false }
        repoSnapshot = await SBLocalCLIParity.loadRepoSnapshot(workspacePathOverride: appState.workspacePath)
    }

    private func send() async {
        let text = inputText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !isSending else { return }
        if text.hasPrefix("/") {
            await runSlashCommand(text)
            return
        }
        viewError = nil
        pendingApprovalRequestId = nil
        inputText = ""
        isSending = true
        liveTraceEvents = []
        collapsedTraceEventIDs.removeAll()
        slashOutput = ""
        let localSessionId = selectedSessionId ?? "chat_local_draft"
        messages.append(
            SBChatMessage(
                id: "local_user_\(UUID().uuidString)",
                sessionId: localSessionId,
                role: .user,
                text: text,
                createdAt: Date()
            )
        )

        let startedFromDraft = selectedSessionId == nil
        if uiMode == .live, let liveStore = store as? LiveStore {
            let agentProfile = effectiveAgentProfile(for: selectedSessionId)
            let runtimeProvider = effectiveProvider(for: selectedSessionId)
            let runtimeModel = effectiveModel(for: selectedSessionId)
            let providerWasOverride = hasProviderOverride(for: selectedSessionId)
            let modelWasOverride = hasModelOverride(for: selectedSessionId)
            await sendLiveMessage(
                liveStore: liveStore,
                localSessionId: localSessionId,
                text: text,
                agentProfile: agentProfile,
                provider: runtimeProvider,
                model: runtimeModel,
                providerWasOverride: providerWasOverride,
                modelWasOverride: modelWasOverride,
                startedFromDraft: startedFromDraft
            )
        } else {
            let response = await store.sendChatMessage(sessionId: selectedSessionId, text: text)
            isSending = false
            viewError = store.latestLiveErrorMessage()
            selectedSessionId = response.sessionId
            if startedFromDraft {
                rebindDraftSlashTranscript(to: response.sessionId)
            }

            if uiMode == .live && response.text.lowercased().hasPrefix("[live error]") {
                messages.append(response)
                appState.selection.sessionId = response.sessionId
                isInputFocused = true
                return
            }

            await loadSessions(preferredSessionId: response.sessionId)
            if !messages.contains(where: { $0.id == response.id }) {
                messages.append(response)
            }
            appState.notifyDataChanged()
        }
        isInputFocused = true
    }

    private func sendNow() {
        guard !isSending else { return }
        Task { await send() }
    }

    private func runSlashFromInspector() {
        guard !isSending else { return }
        let trimmed = slashCommandText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        inputText = trimmed
        sendNow()
    }

    private func sendLiveMessage(
        liveStore: LiveStore,
        localSessionId: String,
        text: String,
        agentProfile: String?,
        provider: String?,
        model: String?,
        providerWasOverride: Bool,
        modelWasOverride: Bool,
        startedFromDraft: Bool
    ) async {
        let draftId = "local_assistant_stream_\(UUID().uuidString)"
        streamingAssistantMessageId = draftId
        messages.append(
            SBChatMessage(
                id: draftId,
                sessionId: localSessionId,
                role: .assistant,
                text: "",
                createdAt: Date()
            )
        )

        var finalSessionId: String? = selectedSessionId
        var completedText: String?
        var streamError: String?

        for await event in liveStore.sendChatMessageStream(
            sessionId: selectedSessionId,
            text: text,
            agentProfile: agentProfile,
            provider: provider,
            model: model
        ) {
            switch event {
            case .session(let sid):
                let trimmed = sid.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmed.isEmpty else { continue }
                appendLiveTrace(kind: .status, title: "Session", detail: trimmed)
                finalSessionId = trimmed
                selectedSessionId = trimmed
                appState.selection.sessionId = trimmed
            case .token(let token):
                appendToStreamingAssistant(token)
            case .thinking(let note):
                appendLiveTrace(kind: .thinking, title: "Thinking", detail: note)
            case .toolCall(let name, let arguments):
                if let arguments, !arguments.isEmpty {
                    appendLiveTrace(kind: .toolCall, title: "Tool Call: \(name)", detail: arguments)
                    if let approvalRequestId = Self.extractApprovalRequestId(from: arguments) {
                        pendingApprovalRequestId = approvalRequestId
                        appState.selection.approvalId = approvalRequestId
                    }
                } else {
                    appendLiveTrace(kind: .toolCall, title: "Tool Call: \(name)", detail: "(no arguments)")
                }
            case .toolResult(let name, let result):
                if let result, !result.isEmpty {
                    appendLiveTrace(kind: .toolResult, title: "Tool Result: \(name)", detail: result)
                } else {
                    appendLiveTrace(kind: .toolResult, title: "Tool Result: \(name)", detail: "(no payload)")
                }
            case .completed(let sid, let text):
                if let sid, !sid.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    finalSessionId = sid
                    selectedSessionId = sid
                    appState.selection.sessionId = sid
                }
                if let text, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    completedText = text
                }
            case .error(let message):
                streamError = message
                appendLiveTrace(kind: .error, title: "Error", detail: message)
                if let approvalRequestId = Self.extractApprovalRequestId(from: message) {
                    pendingApprovalRequestId = approvalRequestId
                    appState.selection.approvalId = approvalRequestId
                }
            }
        }

        isSending = false
        viewError = store.latestLiveErrorMessage() ?? streamError

        if let completedText, !completedText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            setStreamingAssistantText(completedText)
        }
        if currentStreamingAssistantText().trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
           let fallbackSessionId = finalSessionId
        {
            let persisted = await store.fetchChatMessages(sessionId: fallbackSessionId)
            if let persistedAssistant = persisted.last(where: {
                $0.role == .assistant && !$0.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            }) {
                setStreamingAssistantText(persistedAssistant.text)
            }
        }
        if let streamError, currentStreamingAssistantText().trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            setStreamingAssistantText("[live error] \(streamError)")
        }
        if streamError == nil, currentStreamingAssistantText().trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            setStreamingAssistantText("[live] Assistant returned no visible text.")
        }
        streamingAssistantMessageId = nil

        if let finalSessionId {
            if startedFromDraft {
                rebindInMemoryMessages(from: localSessionId, to: finalSessionId)
                rebindDraftSlashTranscript(to: finalSessionId)
            }
            if let agentProfile, !agentProfile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                sessionAgentProfileOverrides[finalSessionId] = agentProfile
                draftAgentProfileOverride = nil
            } else {
                sessionAgentProfileOverrides.removeValue(forKey: finalSessionId)
            }
            if providerWasOverride {
                let trimmed = provider?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if trimmed.isEmpty {
                    sessionProviderOverrides.removeValue(forKey: finalSessionId)
                } else {
                    sessionProviderOverrides[finalSessionId] = trimmed
                    draftProviderOverride = nil
                }
            }
            if modelWasOverride {
                let trimmed = model?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if trimmed.isEmpty {
                    sessionModelOverrides.removeValue(forKey: finalSessionId)
                } else {
                    sessionModelOverrides[finalSessionId] = trimmed
                    draftModelOverride = nil
                }
            }
            persistRuntimeState()
        }

        if let finalSessionId {
            await loadSessions(preferredSessionId: finalSessionId, loadThread: false)
        }
        appState.notifyDataChanged()
    }

    private func runSlashCommand(_ commandText: String) async {
        let normalized = normalizeSlash(commandText)
        guard !normalized.isEmpty else { return }
        lastSlashCommand = normalized

        viewError = nil
        pendingApprovalRequestId = nil
        inputText = ""
        isSending = true
        liveTraceEvents = []
        collapsedTraceEventIDs.removeAll()
        slashOutput = ""

        let localHandled = await handleLocalSlashConfigurationAsync(normalized) ?? handleLocalSlashConfiguration(normalized)

        var slashSessionId = selectedSessionId?.trimmingCharacters(in: .whitespacesAndNewlines)
        if slashSessionId?.isEmpty != false {
            // Keep slash-only conversations in a draft thread until we can bind to a real session id.
            isDraftingNewSession = true
            selectedSessionId = nil
            appState.selection.sessionId = nil
        }
        if localHandled == nil {
            if slashSessionId?.isEmpty == true {
                slashSessionId = nil
            }
        } else {
            if slashSessionId?.isEmpty == true {
                slashSessionId = nil
            }
        }

        let localSessionId = slashSessionId ?? Self.draftThreadKey
        let userMessage = SBChatMessage(
            id: "local_user_\(UUID().uuidString)",
            sessionId: localSessionId,
            role: .user,
            text: normalized,
            createdAt: Date()
        )
        messages.append(userMessage)
        cacheSlashTranscriptMessage(userMessage, threadKey: localSessionId)

        let assistantId = "local_assistant_slash_\(UUID().uuidString)"
        let assistantMessage = SBChatMessage(
            id: assistantId,
            sessionId: localSessionId,
            role: .assistant,
            text: "",
            createdAt: Date()
        )
        streamingAssistantMessageId = assistantId
        messages.append(assistantMessage)
        cacheSlashTranscriptMessage(assistantMessage, threadKey: localSessionId)

        if let localHandled {
            slashOutput = localHandled
            setStreamingAssistantText(localHandled)
            updateSlashTranscriptMessage(id: assistantId, text: localHandled)
            streamingAssistantMessageId = nil
            isSending = false
            viewError = nil
            isInputFocused = true
            return
        }

        let slashAgentProfile = effectiveAgentProfile(for: slashSessionId)
        let slashProvider = effectiveProvider(for: slashSessionId)
        let slashModel = effectiveModel(for: slashSessionId)
        let slashRuntimePrelude = slashRuntimePreludeCommands(sessionId: slashSessionId, command: normalized)
        let rawOutput = await executeSlashCommand(
            normalized,
            sessionId: slashSessionId,
            agentProfile: slashAgentProfile,
            provider: slashProvider,
            model: slashModel,
            preludeCommands: slashRuntimePrelude
        )
        let output = Self.sanitizeSlashOutput(rawOutput, command: normalized)
        let discoveredSessionId = Self.extractSessionId(from: output) ?? slashSessionId
        if let discoveredSessionId, selectedSessionId == nil || selectedSessionId != discoveredSessionId {
            rebindDraftSlashTranscript(to: discoveredSessionId)
            selectedSessionId = discoveredSessionId
            appState.selection.sessionId = discoveredSessionId
            isDraftingNewSession = false
        }
        applyRuntimeHintsFromSlashOutput(output, sessionId: discoveredSessionId ?? slashSessionId)
        if let approvalRequestId = Self.extractApprovalRequestId(from: output) {
            pendingApprovalRequestId = approvalRequestId
            appState.selection.approvalId = approvalRequestId
        }
        slashOutput = output
        setStreamingAssistantText(output)
        updateSlashTranscriptMessage(id: assistantId, text: output)
        streamingAssistantMessageId = nil
        isSending = false

        if pendingApprovalRequestId != nil {
            viewError = "Slash command requires approval. Open Approvals to continue."
        } else if Self.hasSlashFailure(output) {
            viewError = "Slash command failed. See output in Inspector."
        } else {
            viewError = nil
        }

        await refreshSessionsAfterSlash(preferredSessionId: discoveredSessionId)
        isInputFocused = true
    }

    private func approvePendingApprovalRequest(retryLastSlash: Bool) async {
        guard let requestId = pendingApprovalRequestId, !requestId.isEmpty else { return }
        approvalActionInFlight = true
        defer { approvalActionInFlight = false }

        await store.setApproval(id: requestId, status: .approved, scope: "agent", persistRule: false)
        if let message = store.latestLiveErrorMessage(),
           !message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        {
            viewError = "Approval update failed: \(message)"
            return
        }

        pendingApprovalRequestId = nil
        appState.selection.approvalId = nil
        viewError = nil
        appState.notifyDataChanged()

        guard retryLastSlash, !isSending, let lastSlashCommand, !lastSlashCommand.isEmpty else { return }
        await runSlashCommand(lastSlashCommand)
    }

    private func normalizeSlash(_ command: String) -> String {
        let trimmed = command.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        return trimmed.hasPrefix("/") ? trimmed : "/\(trimmed)"
    }

    private func parseSlashCommand(_ normalized: String) -> (command: String, rawArgs: String)? {
        guard normalized.hasPrefix("/") else { return nil }
        let body = String(normalized.dropFirst())
        let parts = body.split(maxSplits: 1, whereSeparator: \.isWhitespace)
        guard let command = parts.first?.lowercased() else { return nil }
        let rawArgs = parts.count > 1 ? String(parts[1]).trimmingCharacters(in: .whitespacesAndNewlines) : ""
        return (command, rawArgs)
    }

    private func handleLocalSlashConfigurationAsync(_ normalized: String) async -> String? {
        guard let parsed = parseSlashCommand(normalized) else { return nil }
        switch parsed.command {
        case "models":
            let args = parsed.rawArgs
                .split(whereSeparator: \.isWhitespace)
                .map(String.init)
            let allowedProviders: Set<String> = ["openai", "gemini", "anthropic", "local"]

            let provider: String
            if args.isEmpty {
                provider = effectiveProvider(for: selectedSessionId)
            } else if args.count == 1 {
                let requested = args[0].lowercased()
                guard allowedProviders.contains(requested) else {
                    return "[slash] \(normalized)\nUnknown provider: \(requested)\nUsage: /models [openai|gemini|anthropic|local]"
                }
                provider = requested
            } else {
                return "[slash] \(normalized)\nUsage: /models [openai|gemini|anthropic|local]"
            }

            let currentProvider = effectiveProvider(for: selectedSessionId)
            let currentModel = provider == currentProvider ? effectiveModel(for: selectedSessionId) : nil
            let catalog = await store.fetchProviderModels(provider: provider)
            return renderModelsSlashOutput(
                command: normalized,
                provider: provider,
                currentModel: currentModel,
                catalog: catalog
            )
        case "model":
            let provider = effectiveProvider(for: selectedSessionId)
            let catalog = await store.fetchProviderModels(provider: provider)
            return handleLocalModelSelectionAsync(
                command: normalized,
                rawArgs: parsed.rawArgs,
                provider: provider,
                catalog: catalog
            )
        default:
            return nil
        }
    }

    private func handleLocalModelSelectionAsync(
        command: String,
        rawArgs: String,
        provider: String,
        catalog: SBModelCatalog
    ) -> String {
        var modelArgs = rawArgs
        var forced = false
        if modelArgs.hasPrefix("--force ") {
            modelArgs = String(modelArgs.dropFirst("--force ".count))
            forced = true
        }
        let trimmedArgs = modelArgs.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmedArgs.isEmpty {
            let current = effectiveModel(for: selectedSessionId) ?? "(provider default)"
            return "[slash] \(command)\nCurrent model: \(current)"
        }

        let sortedModels = catalog.models
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
            .sorted()

        var resolvedModel = trimmedArgs
        if let index = Int(trimmedArgs), index > 0, index <= sortedModels.count {
            resolvedModel = sortedModels[index - 1]
        }

        setModelOverride(resolvedModel)

        if !forced && !sortedModels.isEmpty && !sortedModels.contains(resolvedModel) {
            return "[slash] \(command)\nModel set to \(resolvedModel) for provider \(provider).\nWarning: this model is not in discovered `/models` output for \(provider). Use `/model --force <name>` to suppress this warning."
        }
        return "[slash] \(command)\nModel set to \(resolvedModel)"
    }

    private func renderModelsSlashOutput(
        command: String,
        provider: String,
        currentModel: String?,
        catalog: SBModelCatalog
    ) -> String {
        let providerLabel = catalog.provider.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? provider
            : catalog.provider
        let normalizedCurrent = currentModel?.trimmingCharacters(in: .whitespacesAndNewlines)
        let sortedModels = catalog.models
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
            .sorted()
        let displayLimit = 120
        let displayedModels = Array(sortedModels.prefix(displayLimit))

        var lines: [String] = ["[slash] \(command)", "Provider: \(providerLabel)"]
        if let source = catalog.source, !source.isEmpty {
            lines.append("Source: \(source)")
        }

        if let normalizedCurrent, !normalizedCurrent.isEmpty {
            lines.append("Current model: \(normalizedCurrent)")
        } else {
            lines.append("Current model: provider default (\(defaultModel(for: providerLabel)))")
        }

        if displayedModels.isEmpty {
            lines.append("No models discovered.")
        } else {
            lines.append("Available Models (\(providerLabel)):")
            for (index, model) in displayedModels.enumerated() {
                let marker = (normalizedCurrent == model) ? " [current]" : ""
                lines.append("\(index + 1). \(model)\(marker)")
            }
            if sortedModels.count > displayedModels.count {
                lines.append("... \(sortedModels.count - displayedModels.count) more models omitted.")
            }
        }

        if let warning = catalog.warning?.trimmingCharacters(in: .whitespacesAndNewlines),
           !warning.isEmpty
        {
            lines.append("Warning: \(warning)")
        }
        return lines.joined(separator: "\n")
    }

    private func executeSlashCommand(
        _ slashCommand: String,
        sessionId: String?,
        agentProfile: String?,
        provider: String?,
        model: String?,
        preludeCommands: [String]
    ) async -> String {
        let workspacePath = appState.workspacePath.trimmingCharacters(in: .whitespacesAndNewlines)
        let configuredPythonPath = appState.daemonPythonPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let timeoutSeconds = Self.resolvedSlashTimeoutSeconds()
        let envOverrides = appState.runtimeEnvironmentOverrides()
        let invocation = Self.resolveChatInvocation(
            workspacePath: workspacePath,
            configuredPythonPath: configuredPythonPath
        )

        return await Task.detached(priority: .userInitiated) {
            guard !workspacePath.isEmpty else {
                return "[slash error] Workspace path is empty."
            }
            guard FileManager.default.fileExists(atPath: workspacePath) else {
                return "[slash error] Workspace path does not exist: \(workspacePath)"
            }

            let process = Process()
            process.executableURL = URL(fileURLWithPath: invocation.executable)
            var args = invocation.arguments
            if let provider, !provider.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                args += ["--provider", provider]
            }
            if let model, !model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                args += ["--model", model]
            }
            if let sessionId, !sessionId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                args += ["--session", sessionId]
            }
            if let agentProfile, !agentProfile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                args += ["--agent-profile", agentProfile]
            }
            process.arguments = args
            process.currentDirectoryURL = URL(fileURLWithPath: workspacePath, isDirectory: true)

            process.environment = SBWorkspaceEnv.mergedEnvironment(
                base: ProcessInfo.processInfo.environment,
                workspacePath: workspacePath,
                overrides: envOverrides
            )

            let stdinPipe = Pipe()
            let stdoutPipe = Pipe()
            let stderrPipe = Pipe()
            process.standardInput = stdinPipe
            process.standardOutput = stdoutPipe
            process.standardError = stderrPipe

            do {
                try process.run()
            } catch {
                return "[slash error] Failed to launch chat subprocess (\(invocation.source)): \(error.localizedDescription)"
            }

            let payloadLines = preludeCommands + [slashCommand, "/exit"]
            let payload = payloadLines.joined(separator: "\n") + "\n"
            if let data = payload.data(using: .utf8) {
                stdinPipe.fileHandleForWriting.write(data)
            }
            try? stdinPipe.fileHandleForWriting.close()

            let deadline = Date().addingTimeInterval(timeoutSeconds)
            var timedOut = false
            while process.isRunning && Date() < deadline {
                usleep(100_000)
            }
            if process.isRunning {
                timedOut = true
                process.terminate()
                usleep(150_000)
                if process.isRunning {
                    process.interrupt()
                    usleep(150_000)
                }
            }

            let stdout = String(decoding: stdoutPipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
            let stderr = String(decoding: stderrPipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
            let merged = [stdout, stderr]
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
                .joined(separator: "\n")

            if timedOut {
                let prefix = "[slash error] Command timed out after \(Int(timeoutSeconds))s: \(slashCommand)"
                if merged.isEmpty {
                    return prefix
                }
                return "\(prefix)\n\(merged)"
            }

            let exitCode = process.terminationStatus
            if merged.isEmpty {
                return "[slash] \(slashCommand)\n[slash] Completed via \(invocation.source) (exit \(exitCode))."
            }
            if exitCode != 0 {
                return "[slash] \(slashCommand)\n\(merged)\n[slash] Exit code: \(exitCode)"
            }
            return "[slash] \(slashCommand)\n\(merged)"
        }.value
    }

    private func refreshSessionsAfterSlash(preferredSessionId: String?) async {
        let fetched = await store.fetchChatSessions()
        let errorMessage = store.latestLiveErrorMessage()
        if fetched.isEmpty {
            if let errorMessage, !errorMessage.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                viewError = errorMessage
            }
            return
        }

        sessions = fetched
        if selectedSessionId == nil, isDraftingNewSession {
            // Keep current in-memory draft transcript visible; do not auto-snap to another session.
            if let errorMessage, !errorMessage.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                viewError = errorMessage
            }
            return
        }

        if let preferredSessionId,
           fetched.contains(where: { $0.id == preferredSessionId })
        {
            selectedSessionId = preferredSessionId
            appState.selection.sessionId = preferredSessionId
            isDraftingNewSession = false
            await loadMessages(sessionId: preferredSessionId)
            return
        }

        if let selectedSessionId,
           fetched.contains(where: { $0.id == selectedSessionId })
        {
            return
        }

        if selectedSessionId == nil, let first = fetched.first?.id {
            selectedSessionId = first
            appState.selection.sessionId = first
            isDraftingNewSession = false
        }

        if let errorMessage, !errorMessage.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            viewError = errorMessage
        }
    }

    private static func resolveChatInvocation(workspacePath: String, configuredPythonPath: String) -> (executable: String, arguments: [String], source: String) {
        let fileManager = FileManager.default
        let baseArgs = ["-m", "brain.cli", "chat"]
        let configured = configuredPythonPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if !configured.isEmpty, fileManager.isExecutableFile(atPath: configured) {
            return (configured, baseArgs, configured)
        }

        let venvPython = URL(fileURLWithPath: workspacePath)
            .appendingPathComponent(".venv/bin/python")
            .path
        if fileManager.isExecutableFile(atPath: venvPython) {
            return (venvPython, baseArgs, ".venv/bin/python")
        }

        return ("/usr/bin/env", ["python3"] + baseArgs, "python3")
    }

    private static let draftThreadKey = "chat_local_draft"
    private static let defaultSlashTimeoutSeconds: TimeInterval = 300

    private static func resolvedSlashTimeoutSeconds() -> TimeInterval {
        let raw = ProcessInfo.processInfo.environment["SB_UI_SLASH_TIMEOUT_SECONDS"]?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if let raw, let parsed = TimeInterval(raw), parsed >= 30 {
            return parsed
        }
        return defaultSlashTimeoutSeconds
    }

    private func cacheSlashTranscriptMessage(_ message: SBChatMessage, threadKey: String) {
        var rows = slashTranscriptByThread[threadKey, default: []]
        if !rows.contains(where: { $0.id == message.id }) {
            rows.append(message)
        }
        if rows.count > 300 {
            rows.removeFirst(rows.count - 300)
        }
        slashTranscriptByThread[threadKey] = rows.sorted { lhs, rhs in
            if lhs.createdAt == rhs.createdAt {
                return lhs.id < rhs.id
            }
            return lhs.createdAt < rhs.createdAt
        }
        persistRuntimeState()
    }

    private func updateSlashTranscriptMessage(id: String, text: String) {
        for key in Array(slashTranscriptByThread.keys) {
            guard var rows = slashTranscriptByThread[key] else { continue }
            guard let idx = rows.firstIndex(where: { $0.id == id }) else { continue }
            rows[idx].text = text
            slashTranscriptByThread[key] = rows
            persistRuntimeState()
            break
        }
    }

    private func rebindDraftSlashTranscript(to sessionId: String) {
        guard !sessionId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let draftRows = slashTranscriptByThread[Self.draftThreadKey, default: []]
        guard !draftRows.isEmpty else { return }

        var merged = slashTranscriptByThread[sessionId, default: []]
        let existingIds = Set(merged.map(\.id))
        for row in draftRows where !existingIds.contains(row.id) {
            merged.append(
                SBChatMessage(
                    id: row.id,
                    sessionId: sessionId,
                    role: row.role,
                    text: row.text,
                    createdAt: row.createdAt
                )
            )
        }
        merged.sort { lhs, rhs in
            if lhs.createdAt == rhs.createdAt {
                return lhs.id < rhs.id
            }
            return lhs.createdAt < rhs.createdAt
        }
        slashTranscriptByThread[sessionId] = merged
        slashTranscriptByThread.removeValue(forKey: Self.draftThreadKey)
        persistRuntimeState()
    }

    private func mergeMessages(persisted: [SBChatMessage], overlay: [SBChatMessage]) -> [SBChatMessage] {
        guard !overlay.isEmpty else {
            return persisted.sorted { $0.createdAt < $1.createdAt }
        }

        var mergedById: [String: SBChatMessage] = [:]
        for row in persisted {
            mergedById[row.id] = row
        }
        for row in overlay {
            if mergedById[row.id] == nil {
                mergedById[row.id] = row
            }
        }
        return mergedById.values.sorted { lhs, rhs in
            if lhs.createdAt == rhs.createdAt {
                return lhs.id < rhs.id
            }
            return lhs.createdAt < rhs.createdAt
        }
    }

    private func loadSlashCommands() {
        let commands = Self.discoverSlashCommands(workspacePath: appState.workspacePath)
        slashCommands = commands
        if selectedSlashCommandId == nil || !slashCommands.contains(where: { $0.id == selectedSlashCommandId }) {
            selectedSlashCommandId = slashCommands.first?.id
        }
        if slashCommandText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            if let selected = selectedSlashCommand {
                slashCommandText = selected.example.isEmpty ? selected.usage : selected.example
            } else {
                slashCommandText = "/help"
            }
        }
    }

    private static func discoverSlashCommands(workspacePath: String) -> [SBChatSlashCommand] {
        let registryPath = URL(fileURLWithPath: workspacePath)
            .appendingPathComponent("brain/chat/commands/registry.py")
        guard let text = try? String(contentsOf: registryPath, encoding: .utf8) else {
            return fallbackSlashCommands()
        }

        let pattern = #""([a-z0-9\-]+)"\s*:\s*\("([^"]*)",\s*"([^"]*)",\s*"([^"]*)"\)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else {
            return fallbackSlashCommands()
        }

        let nsText = text as NSString
        let matches = regex.matches(in: text, range: NSRange(location: 0, length: nsText.length))
        if matches.isEmpty {
            return fallbackSlashCommands()
        }

        var seen = Set<String>()
        var rows: [SBChatSlashCommand] = []
        for match in matches {
            guard match.numberOfRanges == 5 else { continue }
            let name = nsText.substring(with: match.range(at: 1))
            if seen.contains(name) { continue }
            seen.insert(name)
            rows.append(
                SBChatSlashCommand(
                    name: name,
                    group: nsText.substring(with: match.range(at: 2)),
                    description: nsText.substring(with: match.range(at: 3)),
                    example: nsText.substring(with: match.range(at: 4))
                )
            )
        }

        if rows.isEmpty {
            return fallbackSlashCommands()
        }
        return rows.sorted {
            if $0.group == $1.group {
                return $0.name < $1.name
            }
            return $0.group < $1.group
        }
    }

    private static func fallbackSlashCommands() -> [SBChatSlashCommand] {
        [
            SBChatSlashCommand(name: "help", group: "Session", description: "Show chat slash command help", example: "/help"),
            SBChatSlashCommand(name: "status", group: "Session", description: "Show current chat session status", example: "/status"),
            SBChatSlashCommand(name: "session", group: "Session", description: "List or switch chat sessions", example: "/session #1"),
            SBChatSlashCommand(name: "history", group: "Session", description: "Show session history", example: "/history 20"),
            SBChatSlashCommand(name: "tools", group: "Infra", description: "List available tools", example: "/tools"),
            SBChatSlashCommand(name: "tasks", group: "Agents", description: "Task planning and execution", example: "/tasks plan \"draft roadmap\""),
            SBChatSlashCommand(name: "decisions", group: "Infra", description: "Decision catalog operations", example: "/decisions stats"),
            SBChatSlashCommand(name: "traces", group: "Infra", description: "Trace inspection and replay", example: "/traces list"),
            SBChatSlashCommand(name: "memory", group: "Knowledge", description: "Governed memory operations", example: "/memory list --status active"),
            SBChatSlashCommand(name: "exit", group: "Session", description: "Exit chat session", example: "/exit"),
        ]
    }

    private func effectiveAgentProfile(for sessionId: String?) -> String? {
        if let sessionId,
           let profile = sessionAgentProfileOverrides[sessionId]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !profile.isEmpty
        {
            return profile
        }
        if let draft = draftAgentProfileOverride?.trimmingCharacters(in: .whitespacesAndNewlines),
           !draft.isEmpty
        {
            return draft
        }
        return nil
    }

    private func effectiveProvider(for sessionId: String?) -> String {
        if let sessionId,
           let provider = sessionProviderOverrides[sessionId]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !provider.isEmpty
        {
            return provider.lowercased()
        }
        if let draft = draftProviderOverride?.trimmingCharacters(in: .whitespacesAndNewlines),
           !draft.isEmpty
        {
            return draft.lowercased()
        }
        return appState.resolvedChatProvider()
    }

    private func effectiveModel(for sessionId: String?) -> String? {
        if let sessionId,
           let sessionModel = sessionModelOverrides[sessionId]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !sessionModel.isEmpty
        {
            return sessionModel
        }
        if let draft = draftModelOverride?.trimmingCharacters(in: .whitespacesAndNewlines),
           !draft.isEmpty
        {
            return draft
        }
        // If a custom provider override exists but no explicit model override, let provider defaults resolve.
        if hasProviderOverride(for: sessionId) {
            return nil
        }
        return appState.resolvedChatModel()
    }

    private func hasProviderOverride(for sessionId: String?) -> Bool {
        if let sessionId {
            return sessionProviderOverrides[sessionId]?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
        }
        return draftProviderOverride?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
    }

    private func hasModelOverride(for sessionId: String?) -> Bool {
        if let sessionId {
            return sessionModelOverrides[sessionId]?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
        }
        return draftModelOverride?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
    }

    private func defaultModel(for provider: String) -> String {
        let lowered = provider.lowercased()
        switch lowered {
        case "openai":
            let override = appState.overrideOpenAIModel.trimmingCharacters(in: .whitespacesAndNewlines)
            return override.isEmpty ? "gpt-5-mini" : override
        case "gemini":
            let override = appState.overrideGeminiModel.trimmingCharacters(in: .whitespacesAndNewlines)
            return override.isEmpty ? "gemini-2.0-flash" : override
        case "anthropic":
            let override = appState.overrideAnthropicModel.trimmingCharacters(in: .whitespacesAndNewlines)
            return override.isEmpty ? "claude-3-7-sonnet-latest" : override
        case "local":
            return "local-echo"
        default:
            return appState.resolvedChatModel() ?? ""
        }
    }

    private func setProviderOverride(provider: String, model: String?) {
        let normalizedProvider = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !normalizedProvider.isEmpty else { return }
        let normalizedModel = model?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let selectedSessionId {
            sessionProviderOverrides[selectedSessionId] = normalizedProvider
            if let normalizedModel, !normalizedModel.isEmpty {
                sessionModelOverrides[selectedSessionId] = normalizedModel
            } else {
                sessionModelOverrides.removeValue(forKey: selectedSessionId)
            }
        } else {
            draftProviderOverride = normalizedProvider
            if let normalizedModel, !normalizedModel.isEmpty {
                draftModelOverride = normalizedModel
            } else {
                draftModelOverride = nil
            }
        }
        persistRuntimeState()
    }

    private func setModelOverride(_ model: String) {
        let normalizedModel = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedModel.isEmpty else { return }
        if let selectedSessionId {
            sessionModelOverrides[selectedSessionId] = normalizedModel
        } else {
            draftModelOverride = normalizedModel
        }
        persistRuntimeState()
    }

    private func handleLocalSlashConfiguration(_ normalized: String) -> String? {
        guard let parsed = parseSlashCommand(normalized) else { return nil }
        let command = parsed.command
        let rawArgs = parsed.rawArgs

        switch command {
        case "agent", "profile":
            var targetProfile = rawArgs
            if command == "agent" {
                let lowered = rawArgs.lowercased()
                if lowered == "profile" {
                    targetProfile = ""
                } else if lowered.hasPrefix("profile ") {
                    targetProfile = String(rawArgs.dropFirst("profile ".count))
                }
            }
            targetProfile = targetProfile.trimmingCharacters(in: .whitespacesAndNewlines)

            if targetProfile.isEmpty {
                return "[slash] \(normalized)\nCurrent agent profile: \(effectiveAgentProfile(for: selectedSessionId) ?? "default")"
            }

            if targetProfile == "default" {
                if let selectedSessionId {
                    sessionAgentProfileOverrides.removeValue(forKey: selectedSessionId)
                } else {
                    draftAgentProfileOverride = nil
                }
                persistRuntimeState()
                return "[slash] \(normalized)\nAgent profile reset to default for this chat."
            }

            if let selectedSessionId {
                sessionAgentProfileOverrides[selectedSessionId] = targetProfile
            } else {
                draftAgentProfileOverride = targetProfile
            }
            persistRuntimeState()
            return "[slash] \(normalized)\nAgent profile set to \(targetProfile).\nSubsequent messages in this chat will use this profile."

        case "provider":
            if rawArgs.isEmpty {
                let provider = effectiveProvider(for: selectedSessionId)
                let model = effectiveModel(for: selectedSessionId) ?? defaultModel(for: provider)
                return "[slash] \(normalized)\nCurrent provider: \(provider) (\(model))"
            }

            let providerParts = rawArgs.split(separator: " ", omittingEmptySubsequences: true)
            guard let first = providerParts.first else {
                return "[slash] \(normalized)\nUsage: /provider <openai|gemini|anthropic|local> [model]"
            }
            let requestedProvider = String(first).lowercased()
            let allowedProviders: Set<String> = ["openai", "gemini", "anthropic", "local"]
            guard allowedProviders.contains(requestedProvider) else {
                return "[slash] \(normalized)\nUnknown provider: \(requestedProvider)\nAllowed: openai, gemini, anthropic, local"
            }

            let requestedModel: String?
            if providerParts.count > 1 {
                requestedModel = providerParts.dropFirst().joined(separator: " ")
            } else {
                requestedModel = nil
            }
            setProviderOverride(provider: requestedProvider, model: requestedModel)
            let trimmedRequestedModel = requestedModel?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let resolvedModel = trimmedRequestedModel.isEmpty
                ? defaultModel(for: requestedProvider)
                : trimmedRequestedModel
            return "[slash] \(normalized)\nProvider switched to \(requestedProvider) (\(resolvedModel))"

        case "model":
            var modelArgs = rawArgs
            if modelArgs.hasPrefix("--force ") {
                modelArgs = String(modelArgs.dropFirst("--force ".count))
            }
            let requestedModel = modelArgs.trimmingCharacters(in: .whitespacesAndNewlines)
            if requestedModel.isEmpty {
                let current = effectiveModel(for: selectedSessionId) ?? "(provider default)"
                return "[slash] \(normalized)\nCurrent model: \(current)"
            }
            setModelOverride(requestedModel)
            return "[slash] \(normalized)\nModel set to \(requestedModel)"

        default:
            return nil
        }
    }

    private static func hasSlashFailure(_ output: String) -> Bool {
        output.contains("[slash error]") || output.contains("[slash] Exit code:")
    }

    private static func extractSessionId(from output: String) -> String? {
        let pattern = #"Session:\s*([A-Za-z0-9_\-]+)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsText = output as NSString
        let matches = regex.matches(in: output, range: NSRange(location: 0, length: nsText.length))
        guard let last = matches.last, last.numberOfRanges > 1 else { return nil }
        let sessionId = nsText.substring(with: last.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
        return sessionId.isEmpty ? nil : sessionId
    }

    private static func extractApprovalRequestId(from output: String) -> String? {
        let pattern = #"req_[A-Za-z0-9]+"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsText = output as NSString
        let matches = regex.matches(in: output, range: NSRange(location: 0, length: nsText.length))
        guard let first = matches.first else { return nil }
        let approvalId = nsText.substring(with: first.range)
        return approvalId.isEmpty ? nil : approvalId
    }

    private static func extractAgentProfileSet(from output: String) -> String? {
        let pattern = #"Agent profile set to ([A-Za-z0-9_\-]+)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsText = output as NSString
        let matches = regex.matches(in: output, range: NSRange(location: 0, length: nsText.length))
        guard let last = matches.last, last.numberOfRanges > 1 else { return nil }
        let profile = nsText.substring(with: last.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
        return profile.isEmpty ? nil : profile
    }

    private static func extractProviderSwitch(from output: String) -> (provider: String, model: String?)? {
        let pattern = #"Provider switched to ([A-Za-z0-9_\-]+)\s*\(([^)]+)\)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsText = output as NSString
        let matches = regex.matches(in: output, range: NSRange(location: 0, length: nsText.length))
        guard let last = matches.last, last.numberOfRanges > 2 else { return nil }
        let provider = nsText.substring(with: last.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
        let model = nsText.substring(with: last.range(at: 2)).trimmingCharacters(in: .whitespacesAndNewlines)
        if provider.isEmpty { return nil }
        return (provider.lowercased(), model.isEmpty ? nil : model)
    }

    private static func extractStatusProfile(from output: String) -> String? {
        let pattern = #"(?m)^Profile:\s*([A-Za-z0-9_\-]+)\s*$"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsText = output as NSString
        let matches = regex.matches(in: output, range: NSRange(location: 0, length: nsText.length))
        guard let last = matches.last, last.numberOfRanges > 1 else { return nil }
        let profile = nsText.substring(with: last.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
        return profile.isEmpty ? nil : profile
    }

    private static func extractStatusProviderModel(from output: String) -> (provider: String, model: String?)? {
        let pattern = #"(?m)^Provider:\s*([A-Za-z0-9_\-]+)\s*\(([^)]+)\)\s*$"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsText = output as NSString
        let matches = regex.matches(in: output, range: NSRange(location: 0, length: nsText.length))
        guard let last = matches.last, last.numberOfRanges > 2 else { return nil }
        let provider = nsText.substring(with: last.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let model = nsText.substring(with: last.range(at: 2)).trimmingCharacters(in: .whitespacesAndNewlines)
        if provider.isEmpty { return nil }
        return (provider, model.isEmpty ? nil : model)
    }

    private static func extractModelSet(from output: String) -> String? {
        let pattern = #"Model set to ([^\n\r]+)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsText = output as NSString
        let matches = regex.matches(in: output, range: NSRange(location: 0, length: nsText.length))
        guard let last = matches.last, last.numberOfRanges > 1 else { return nil }
        let model = nsText.substring(with: last.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
        return model.isEmpty ? nil : model
    }

    private func applyRuntimeHintsFromSlashOutput(_ output: String, sessionId: String?) {
        let targetSessionId = sessionId?.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedSessionId = (targetSessionId?.isEmpty == false) ? targetSessionId : nil

        let profileHint = Self.extractAgentProfileSet(from: output) ?? Self.extractStatusProfile(from: output)
        if let profileHint {
            if let resolvedSessionId {
                sessionAgentProfileOverrides[resolvedSessionId] = profileHint
            } else {
                draftAgentProfileOverride = profileHint
            }
        }

        let providerHint = Self.extractProviderSwitch(from: output) ?? Self.extractStatusProviderModel(from: output)
        if let providerHint {
            if let resolvedSessionId {
                sessionProviderOverrides[resolvedSessionId] = providerHint.provider
                if let model = providerHint.model, !model.isEmpty {
                    sessionModelOverrides[resolvedSessionId] = model
                } else {
                    sessionModelOverrides.removeValue(forKey: resolvedSessionId)
                }
            } else {
                draftProviderOverride = providerHint.provider
                draftModelOverride = providerHint.model
            }
        }

        if let model = Self.extractModelSet(from: output) {
            if let resolvedSessionId {
                sessionModelOverrides[resolvedSessionId] = model
            } else {
                draftModelOverride = model
            }
        }
        persistRuntimeState()
    }

    private func slashRuntimePreludeCommands(sessionId: String?, command: String) -> [String] {
        guard let parsed = parseSlashCommand(command) else { return [] }
        let commandName = parsed.command
        var prelude: [String] = []
        if commandName != "agent", commandName != "profile",
           let profile = effectiveAgentProfile(for: sessionId),
           !profile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        {
            prelude.append("/agent \(profile)")
        }
        if commandName != "provider", hasProviderOverride(for: sessionId) {
            prelude.append("/provider \(effectiveProvider(for: sessionId))")
        }
        if commandName != "model", hasModelOverride(for: sessionId),
           let model = effectiveModel(for: sessionId),
           !model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        {
            prelude.append("/model \(model)")
        }
        return prelude
    }

    private func resetRuntimeOverridesForCurrentThread() {
        if let selectedSessionId {
            sessionAgentProfileOverrides.removeValue(forKey: selectedSessionId)
            sessionProviderOverrides.removeValue(forKey: selectedSessionId)
            sessionModelOverrides.removeValue(forKey: selectedSessionId)
        } else {
            draftAgentProfileOverride = nil
            draftProviderOverride = nil
            draftModelOverride = nil
        }
        pendingApprovalRequestId = nil
        persistRuntimeState()
    }

    private func runtimeStateFileURL() -> URL {
        FileManager.default
            .secondBrainAppSupportDirectory()
            .appendingPathComponent("chat_runtime_state.json")
    }

    private func loadPersistedRuntimeState() {
        let url = runtimeStateFileURL()
        guard let data = try? Data(contentsOf: url) else { return }
        guard let state = try? JSONDecoder.secondBrainDecoder().decode(SBPersistedChatRuntimeState.self, from: data) else {
            return
        }
        sessionAgentProfileOverrides = state.sessionAgentProfileOverrides
        draftAgentProfileOverride = state.draftAgentProfileOverride
        sessionProviderOverrides = state.sessionProviderOverrides
        draftProviderOverride = state.draftProviderOverride
        sessionModelOverrides = state.sessionModelOverrides
        draftModelOverride = state.draftModelOverride
        slashTranscriptByThread = state.slashTranscriptByThread
    }

    private func persistRuntimeState() {
        let state = SBPersistedChatRuntimeState(
            sessionAgentProfileOverrides: sessionAgentProfileOverrides,
            draftAgentProfileOverride: draftAgentProfileOverride,
            sessionProviderOverrides: sessionProviderOverrides,
            draftProviderOverride: draftProviderOverride,
            sessionModelOverrides: sessionModelOverrides,
            draftModelOverride: draftModelOverride,
            slashTranscriptByThread: slashTranscriptByThread
        )
        guard let data = try? JSONEncoder.secondBrainEncoder().encode(state) else { return }
        try? data.write(to: runtimeStateFileURL(), options: [.atomic])
    }

    private static func sanitizeSlashOutput(_ output: String, command: String) -> String {
        let withoutAnsi = stripAnsiSequences(from: output)
        let normalized = withoutAnsi
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")

        let cleanedScalars = normalized.unicodeScalars.filter { scalar in
            switch scalar.value {
            case 0x09, 0x0A:
                return true
            case 0x20...0x10FFFF:
                return true
            default:
                return false
            }
        }
        var cleaned = String(String.UnicodeScalarView(cleanedScalars))
            .trimmingCharacters(in: .whitespacesAndNewlines)

        if cleaned.count > 24_000 {
            cleaned = String(cleaned.prefix(24_000)) + "\n[slash] Output truncated (24,000 chars)."
        }

        if cleaned.isEmpty {
            return "[slash] \(command)\n[slash] Completed with no visible output."
        }
        return cleaned
    }

    private static func stripAnsiSequences(from text: String) -> String {
        let pattern = "\u{001B}\\[[0-9;?]*[ -/]*[@-~]"
        guard let regex = try? NSRegularExpression(pattern: pattern, options: []) else {
            return text.replacingOccurrences(of: "\u{001B}", with: "")
        }
        let range = NSRange(text.startIndex..., in: text)
        return regex.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: "")
    }

    private func appendLiveTrace(kind: SBChatLiveTraceEvent.Kind, title: String, detail: String) {
        let trimmed = detail.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if let last = liveTraceEvents.last,
           last.kind == kind,
           last.title == title,
           last.detail == trimmed
        {
            return
        }
        let event = SBChatLiveTraceEvent(
            kind: kind,
            title: title,
            detail: trimmed,
            createdAt: Date()
        )
        liveTraceEvents.append(event)
        if shouldAutoCollapseTrace(kind: kind) {
            collapsedTraceEventIDs.insert(event.id)
        }
        if liveTraceEvents.count > 120 {
            let overflow = liveTraceEvents.count - 120
            let removed = liveTraceEvents.prefix(overflow)
            for event in removed {
                collapsedTraceEventIDs.remove(event.id)
            }
            liveTraceEvents.removeFirst(overflow)
        }
    }

    private func appendToStreamingAssistant(_ chunk: String) {
        guard let streamingAssistantMessageId else { return }
        guard let index = messages.firstIndex(where: { $0.id == streamingAssistantMessageId }) else { return }
        messages[index].text += chunk
    }

    private func setStreamingAssistantText(_ text: String) {
        guard let streamingAssistantMessageId else { return }
        guard let index = messages.firstIndex(where: { $0.id == streamingAssistantMessageId }) else { return }
        messages[index].text = text
    }

    private func currentStreamingAssistantText() -> String {
        guard let streamingAssistantMessageId else { return "" }
        return messages.first(where: { $0.id == streamingAssistantMessageId })?.text ?? ""
    }

    private func rebindInMemoryMessages(from sourceSessionId: String, to targetSessionId: String) {
        let source = sourceSessionId.trimmingCharacters(in: .whitespacesAndNewlines)
        let target = targetSessionId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !source.isEmpty, !target.isEmpty, source != target else { return }

        for index in messages.indices {
            guard messages[index].sessionId == source else { continue }
            let row = messages[index]
            messages[index] = SBChatMessage(
                id: row.id,
                sessionId: target,
                role: row.role,
                text: row.text,
                createdAt: row.createdAt
            )
        }
    }

    private func pinLatest() async {
        guard let message = messages.last(where: { $0.role == .assistant }) else {
            viewError = "No assistant message available to pin."
            return
        }
        await store.pinMessageToPack(messageId: message.id, packId: nil)
        appState.notifyDataChanged()
    }

    private func copyConversationToClipboard() {
#if os(macOS)
        var chunks: [String] = []
        if let selectedSessionId,
           let deepLink = DeepLinkRouter.string(for: .session(selectedSessionId)) {
            chunks.append("Deep Link: \(deepLink)")
        }
        if let sessionId = selectedSessionId {
            chunks.append("Session: \(sessionId)")
            chunks.append("Agent profile: \(effectiveAgentProfile(for: sessionId) ?? "default")")
            chunks.append("Provider: \(effectiveProvider(for: sessionId))")
            if let model = effectiveModel(for: sessionId), !model.isEmpty {
                chunks.append("Model: \(model)")
            }
        }
        for message in messages {
            chunks.append("\(message.role.rawValue.capitalized): \(message.text)")
        }
        if !liveTraceEvents.isEmpty {
            chunks.append("----- Live Trace -----")
            for trace in liveTraceEvents {
                chunks.append("[\(trace.title)] \(trace.detail)")
            }
        }
        SBClipboard.copy(chunks.joined(separator: "\n"))
#endif
    }

    private var hasCollapsedTraceCards: Bool {
        liveTraceEvents.contains { collapsedTraceEventIDs.contains($0.id) }
    }

    private var hasExpandedTraceCards: Bool {
        liveTraceEvents.contains { !collapsedTraceEventIDs.contains($0.id) }
    }

    private func runSlashShortcut(_ shortcut: SBChatWorkflowShortcut) {
        guard !isSending else { return }
        slashCommandText = shortcut.command
        runSlashFromInspector()
    }

    private func setAllTraceCards(expanded: Bool) {
        if expanded {
            collapsedTraceEventIDs.removeAll()
        } else {
            collapsedTraceEventIDs = Set(liveTraceEvents.map(\.id))
        }
    }

    private func toggleTraceCard(_ id: SBChatLiveTraceEvent.ID) {
        if collapsedTraceEventIDs.contains(id) {
            collapsedTraceEventIDs.remove(id)
        } else {
            collapsedTraceEventIDs.insert(id)
        }
    }

    private func tracePreview(for detail: String) -> String {
        let firstLine = detail
            .components(separatedBy: .newlines)
            .first?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if firstLine.count > 140 {
            return String(firstLine.prefix(140)) + "…"
        }
        return firstLine.isEmpty ? "(empty)" : firstLine
    }

    private func shouldAutoCollapseTrace(kind: SBChatLiveTraceEvent.Kind) -> Bool {
        switch kind {
        case .thinking, .toolResult:
            return true
        case .toolCall, .status, .error:
            return false
        }
    }

    private func shouldShowRoleBadge(at index: Int) -> Bool {
        guard messages.indices.contains(index) else { return true }
        if index == 0 { return true }
        return messages[index - 1].role != messages[index].role
    }

    private func shouldShowTimestamp(at index: Int) -> Bool {
        guard messages.indices.contains(index) else { return true }
        if index == messages.count - 1 { return true }
        return messages[index + 1].role != messages[index].role
    }

    private func copyText(_ text: String) {
        SBClipboard.copy(text)
    }
}

struct ChatView_Previews: PreviewProvider {
    static var previews: some View {
        ChatView(store: MockStore(), uiMode: .mock)
            .environmentObject(AppState())
            .frame(width: 1200, height: 760)
    }
}

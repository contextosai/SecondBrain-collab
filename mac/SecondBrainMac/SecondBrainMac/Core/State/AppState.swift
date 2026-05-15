import Foundation
import SwiftUI
#if os(macOS)
import AppKit
#endif

@MainActor
final class AppState: ObservableObject {
    static let defaultDaemonURL = "http://127.0.0.1:8765"

    @Published var selectedSidebarSection: SBSidebarSection = .home
    @Published var banner: SBConnectivityBanner?
    @Published var activeRun: SBRun? {
        didSet {
            if activeRun == nil {
                activeRunCancelHandler = nil
            }
        }
    }
    @Published var selection = SBSelectionState()
    @Published var contextPackSurface: SBContextPackSurface = .nativeEditor
    @Published var commandRunnerPreselectedPath: String?
    @Published var commandRunnerPrefilledRawCommand: String?
    @Published var showCommandPalette: Bool = false
    @Published var uiMode: SBUIMode {
        didSet { persist() }
    }
    @Published var daemonURL: String {
        didSet {
            let normalized = Self.normalizeDaemonURL(daemonURL)
            if daemonURL != normalized {
                daemonURL = normalized
                return
            }
            persist()
            rebuildLiveStore()
        }
    }
    @Published var daemonToken: String {
        didSet {
            persist()
            rebuildLiveStore()
        }
    }
    @Published var daemonPythonPath: String {
        didSet { persist() }
    }
    @Published var chatProvider: String {
        didSet { persist() }
    }
    @Published var chatModel: String {
        didSet { persist() }
    }
    @Published var overrideOpenAIKey: String
    @Published var overrideGoogleAPIKey: String
    @Published var overrideAnthropicAPIKey: String
    @Published var overrideHFToken: String
    @Published var overrideTelegramBotToken: String
    @Published var overrideOpenAIModel: String {
        didSet { persist() }
    }
    @Published var overrideOpenAIAPIRegion: String {
        didSet { persist() }
    }
    @Published var overrideOpenAIAPIBase: String {
        didSet { persist() }
    }
    @Published var overrideGeminiModel: String {
        didSet { persist() }
    }
    @Published var overrideGeminiSearchModel: String {
        didSet { persist() }
    }
    @Published var overrideAnthropicModel: String {
        didSet { persist() }
    }
    @Published var daemonTokenSourcePath: String?
    @Published var workspacePath: String {
        didSet {
            persist()
            let tokenRefresh = refreshDaemonTokenFromDisk(announce: false)
            if tokenRefresh.changed {
                rebuildLiveStore()
            }
        }
    }
    @Published var daemonControlMessage: String?
    @Published var storeRevision: Int = 0
    @Published var dataRevision: Int = 0
    @Published var lastCommand: String?
    @Published var commandRunnerOriginTitle: String?
    @Published var commandRunnerOriginSubtitle: String?
    @Published var approvalRecoveryContext: SBApprovalRecoveryContext?
    @Published var searchPresentation = SBSearchPresentationState()
    @Published var chatPresentation = SBChatDraftPresentationState()
    @Published var taskDeliveryRecords: [String: SBTaskDeliveryRecord] = [:]
    @Published var taskResultRecords: [String: SBTaskResultRecord] = [:]

    private let defaults: UserDefaults
    private let daemonController: any DaemonControlling
    let mockStore: SBStore
    private(set) var liveStore: SBStore
    private var activeRunCancelHandler: (() -> Void)?

    private struct SBTaskResultExportArtifacts {
        let briefPath: String?
        let manifestPath: String?
        let lineagePath: String?
    }

    init(
        defaults: UserDefaults = .standard,
        mockStore: SBStore = MockStore(),
        liveStore: SBStore? = nil,
        daemonController: any DaemonControlling = DaemonController()
    ) {
        self.defaults = defaults
        self.daemonController = daemonController
        self.mockStore = mockStore

        let env = ProcessInfo.processInfo.environment
        let envMode = (env["SB_UI_MODE"] ?? "").lowercased() == "live" ? SBUIMode.live : SBUIMode.mock
        let storedMode = defaults.string(forKey: "SB_UI_MODE_STORED").flatMap(SBUIMode.init(rawValue:))
        let storedDaemonURL = defaults.string(forKey: "SB_DAEMON_URL_STORED")
        let migratedStoredDaemonURL = storedDaemonURL.map(Self.normalizeDaemonURL)
        let migratedEnvDaemonURL = env["SB_DAEMON_URL"].map(Self.normalizeDaemonURL)
        let resolvedDaemonURL = migratedStoredDaemonURL
            ?? migratedEnvDaemonURL
            ?? Self.defaultDaemonURL
        let resolvedWorkspace = defaults.string(forKey: "SB_WORKSPACE_PATH") ?? "/opt/SecondBrain"
        let storedToken = defaults.string(forKey: "SB_DAEMON_TOKEN_STORED")
        let envToken = env["SB_DAEMON_TOKEN"]
        let storedPythonPath = defaults.string(forKey: "SB_DAEMON_PYTHON_PATH_STORED")
        let envPythonPath = env["SB_DAEMON_PYTHON_PATH"]
        let storedChatProvider = defaults.string(forKey: "SB_CHAT_PROVIDER_STORED")
        let envChatProvider = env["SB_CHAT_PROVIDER"]
        let storedChatModel = defaults.string(forKey: "SB_CHAT_MODEL_STORED")
        let envChatModel = env["SB_CHAT_MODEL"]
        let storedOpenAIModelOverride = defaults.string(forKey: "SB_OPENAI_MODEL_OVERRIDE_STORED")
        let storedOpenAIAPIRegionOverride = defaults.string(forKey: "SB_OPENAI_API_REGION_OVERRIDE_STORED")
        let storedOpenAIAPIBaseOverride = defaults.string(forKey: "SB_OPENAI_API_BASE_OVERRIDE_STORED")
        let storedGeminiModelOverride = defaults.string(forKey: "SB_GEMINI_MODEL_OVERRIDE_STORED")
        let storedGeminiSearchModelOverride = defaults.string(forKey: "SB_GEMINI_SEARCH_MODEL_OVERRIDE_STORED")
        let storedAnthropicModelOverride = defaults.string(forKey: "SB_ANTHROPIC_MODEL_OVERRIDE_STORED")
        let autoDetected = Self.discoverDaemonToken(workspacePath: resolvedWorkspace)
        let workspaceEnv = SBWorkspaceEnv.workspaceDotEnvValues(workspacePath: resolvedWorkspace)
        let resolvedToken = SBAuthToken.normalize(storedToken ?? envToken ?? autoDetected.token)
        let resolvedPythonPath = (storedPythonPath ?? envPythonPath ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedChatProvider = (storedChatProvider ?? envChatProvider ?? "openai")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedChatModel = (storedChatModel ?? envChatModel ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedOpenAIKey = (env["OPENAI_API_KEY"] ?? workspaceEnv["OPENAI_API_KEY"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedGoogleKey = (env["GOOGLE_API_KEY"] ?? workspaceEnv["GOOGLE_API_KEY"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedAnthropicKey = (env["ANTHROPIC_API_KEY"] ?? workspaceEnv["ANTHROPIC_API_KEY"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedHFToken = (env["HF_TOKEN"] ?? workspaceEnv["HF_TOKEN"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedTelegramBotToken = (env["SB_TELEGRAM_BOT_TOKEN"] ?? workspaceEnv["SB_TELEGRAM_BOT_TOKEN"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedOpenAIModelOverride = (
            storedOpenAIModelOverride
                ?? env["SB_OPENAI_MODEL"]
                ?? workspaceEnv["SB_OPENAI_MODEL"]
                ?? ""
        ).trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedOpenAIAPIRegionOverride = (
            storedOpenAIAPIRegionOverride
                ?? env["SB_OPENAI_API_REGION"]
                ?? workspaceEnv["SB_OPENAI_API_REGION"]
                ?? ""
        ).trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedOpenAIAPIBaseOverride = (
            storedOpenAIAPIBaseOverride
                ?? env["SB_OPENAI_API_BASE"]
                ?? workspaceEnv["SB_OPENAI_API_BASE"]
                ?? ""
        ).trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedGeminiModelOverride = (
            storedGeminiModelOverride
                ?? env["SB_GEMINI_MODEL"]
                ?? workspaceEnv["SB_GEMINI_MODEL"]
                ?? ""
        ).trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedGeminiSearchModelOverride = (
            storedGeminiSearchModelOverride
                ?? env["SB_GEMINI_SEARCH_MODEL"]
                ?? workspaceEnv["SB_GEMINI_SEARCH_MODEL"]
                ?? ""
        ).trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedAnthropicModelOverride = (
            storedAnthropicModelOverride
                ?? env["SB_ANTHROPIC_MODEL"]
                ?? workspaceEnv["SB_ANTHROPIC_MODEL"]
                ?? ""
        ).trimmingCharacters(in: .whitespacesAndNewlines)

        self.uiMode = storedMode ?? envMode
        self.daemonURL = resolvedDaemonURL
        self.workspacePath = resolvedWorkspace
        self.daemonToken = resolvedToken
        self.daemonPythonPath = resolvedPythonPath
        self.chatProvider = resolvedChatProvider.isEmpty ? "openai" : resolvedChatProvider
        self.chatModel = resolvedChatModel
        self.overrideOpenAIKey = resolvedOpenAIKey
        self.overrideGoogleAPIKey = resolvedGoogleKey
        self.overrideAnthropicAPIKey = resolvedAnthropicKey
        self.overrideHFToken = resolvedHFToken
        self.overrideTelegramBotToken = resolvedTelegramBotToken
        self.overrideOpenAIModel = resolvedOpenAIModelOverride
        self.overrideOpenAIAPIRegion = resolvedOpenAIAPIRegionOverride
        self.overrideOpenAIAPIBase = resolvedOpenAIAPIBaseOverride
        self.overrideGeminiModel = resolvedGeminiModelOverride
        self.overrideGeminiSearchModel = resolvedGeminiSearchModelOverride
        self.overrideAnthropicModel = resolvedAnthropicModelOverride
        self.daemonTokenSourcePath = autoDetected.path
        self.lastCommand = defaults.string(forKey: "SB_LAST_COMMAND")
        if let data = defaults.data(forKey: "SB_TASK_DELIVERY_RECORDS"),
           let decoded = try? JSONDecoder.secondBrainDecoder().decode([String: SBTaskDeliveryRecord].self, from: data)
        {
            self.taskDeliveryRecords = decoded
        }
        if let data = defaults.data(forKey: "SB_TASK_RESULT_RECORDS"),
           let decoded = try? JSONDecoder.secondBrainDecoder().decode([String: SBTaskResultRecord].self, from: data)
        {
            self.taskResultRecords = Self.normalizedTaskResultRecords(decoded)
        }

        if let storedDaemonURL, let migratedStoredDaemonURL, storedDaemonURL != migratedStoredDaemonURL {
            defaults.set(migratedStoredDaemonURL, forKey: "SB_DAEMON_URL_STORED")
        }

        if let liveStore {
            self.liveStore = liveStore
        } else {
            self.liveStore = LiveStore(
                client: AppState.makeClient(urlString: resolvedDaemonURL, token: resolvedToken),
                fallback: mockStore
            )
        }
    }

    var currentStore: SBStore {
        switch uiMode {
        case .mock:
            return mockStore
        case .live:
            return liveStore
        }
    }

    var serviceDiagnostics: SBServiceDiagnostics {
        switch uiMode {
        case .mock:
            return .mock(local: SBLocalCLIParity.localSchemaMetadata())
        case .live:
            if let liveStore = liveStore as? LiveStore {
                return liveStore.diagnosticsSnapshot(modeLabel: "LIVE")
            }
            var diagnostics = SBServiceDiagnostics.mock(local: SBLocalCLIParity.localSchemaMetadata())
            diagnostics.modeLabel = "LIVE"
            diagnostics.fallbackReason = "Injected live store does not expose diagnostics snapshot support."
            return diagnostics
        }
    }

    var serviceDiagnosticsActions: [SBServiceDiagnosticsAction] {
        SBServiceDiagnosticsAction.derive(
            from: serviceDiagnostics,
            availableCommands: SBLocalCLIParity.loadCommands() ?? []
        )
    }

    func rebuildLiveStore() {
        liveStore = LiveStore(client: Self.makeClient(urlString: daemonURL, token: daemonToken), fallback: mockStore)
        storeRevision += 1
    }

    func notifyDataChanged() {
        dataRevision += 1
    }

    func rememberLastCommand(_ command: String) {
        let trimmed = command.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        lastCommand = trimmed
        defaults.set(trimmed, forKey: "SB_LAST_COMMAND")
    }

    func taskDeliveryRecord(for runId: String?) -> SBTaskDeliveryRecord? {
        guard let runId = normalized(runId) else { return nil }
        return taskDeliveryRecords[runId]
    }

    func taskResultRecord(for runId: String?) -> SBTaskResultRecord? {
        guard let runId = normalized(runId) else { return nil }
        return taskResultRecords.values
            .filter { $0.runId == runId }
            .sorted(by: Self.compareTaskResultRecords)
            .first
    }

    func taskResultRecord(id: String?) -> SBTaskResultRecord? {
        guard let id = normalized(id) else { return nil }
        return taskResultRecords[id]
    }

    func taskResultLineage(for record: SBTaskResultRecord?) -> [SBTaskResultRecord] {
        guard let record else { return [] }
        return taskResultRecords.values
            .filter { $0.lineageId == record.lineageId }
            .sorted(by: Self.compareTaskResultRecords)
    }

    func taskResultLineageSummary(for record: SBTaskResultRecord?) -> SBTaskResultLineageSummary {
        SBTaskResultLineageSummary.derive(
            from: taskResultLineage(for: record),
            selectedResultId: record?.resultId
        )
    }

    func recentTaskResults(limit: Int? = nil, headsOnly: Bool = false) -> [SBTaskResultRecord] {
        let values = headsOnly ? latestTaskResultHeads() : Array(taskResultRecords.values)
        let ordered = values.sorted(by: Self.compareTaskResultRecords)
        guard let limit else { return ordered }
        return Array(ordered.prefix(limit))
    }

    func markTaskReady(
        runId: String,
        sessionId: String?,
        summaryText: String,
        commitMessage: String?
    ) {
        let normalizedRunId = normalized(runId) ?? runId
        let existing = taskDeliveryRecords[normalizedRunId]
        let record = SBTaskDeliveryRecord(
            runId: normalizedRunId,
            sessionId: normalized(sessionId) ?? existing?.sessionId,
            status: .ready,
            summaryText: normalized(summaryText) ?? existing?.summaryText ?? "Task ready for final delivery.",
            commitMessage: normalized(commitMessage) ?? existing?.commitMessage,
            commitSummary: existing?.commitSummary,
            updatedAt: Date()
        )
        upsertTaskDeliveryRecord(record)
    }

    func noteTaskCommit(
        runId: String,
        sessionId: String?,
        summaryText: String,
        commitMessage: String,
        commitSummary: String?
    ) {
        let normalizedRunId = normalized(runId) ?? runId
        let existing = taskDeliveryRecords[normalizedRunId]
        let record = SBTaskDeliveryRecord(
            runId: normalizedRunId,
            sessionId: normalized(sessionId) ?? existing?.sessionId,
            status: .committed,
            summaryText: normalized(summaryText) ?? existing?.summaryText ?? "Task committed and ready to deliver.",
            commitMessage: normalized(commitMessage) ?? existing?.commitMessage,
            commitSummary: normalized(commitSummary) ?? existing?.commitSummary,
            updatedAt: Date()
        )
        upsertTaskDeliveryRecord(record)
    }

    func markTaskDelivered(
        runId: String,
        sessionId: String?,
        summaryText: String
    ) {
        let normalizedRunId = normalized(runId) ?? runId
        let existing = taskDeliveryRecords[normalizedRunId]
        let record = SBTaskDeliveryRecord(
            runId: normalizedRunId,
            sessionId: normalized(sessionId) ?? existing?.sessionId,
            status: .delivered,
            summaryText: normalized(summaryText) ?? existing?.summaryText ?? "Task delivered.",
            commitMessage: existing?.commitMessage,
            commitSummary: existing?.commitSummary,
            updatedAt: Date()
        )
        upsertTaskDeliveryRecord(record)
    }

    func publishTaskResult(
        run: SBRun,
        sessionId: String?,
        summaryText: String,
        deliveryRecord: SBTaskDeliveryRecord?,
        reviewSummary: SBRunCodeReviewSummary,
        events: [SBTraceEvent],
        workspacePath: String
    ) {
        let normalizedSummary = normalized(summaryText) ?? deliveryRecord?.summaryText ?? run.title
        let normalizedSessionId = normalized(sessionId) ?? deliveryRecord?.sessionId
        let lineageId = normalizedSessionId ?? run.id
        let existingLineage = taskResultRecords.values
            .filter { $0.lineageId == lineageId }
            .sorted(by: Self.compareTaskResultRecords)
        let parentRecord = existingLineage.first
        let provenance = SBTaskResultProvenanceSnapshot.derive(
            run: run,
            events: events,
            reviewSummary: reviewSummary,
            workspacePath: workspacePath
        )
        var record = SBTaskResultRecord(
            runId: run.id,
            lineageId: lineageId,
            generation: (parentRecord?.generation ?? 0) + 1,
            parentResultId: parentRecord?.resultId,
            sessionId: normalizedSessionId,
            title: run.title,
            summaryText: normalizedSummary,
            commitMessage: deliveryRecord?.commitMessage,
            commitSummary: deliveryRecord?.commitSummary,
            deliveredAt: Date(),
            changedFileCount: reviewSummary.files.count,
            changedPaths: reviewSummary.files.map(\.path),
            triggerLabel: run.trigger,
            sourceEventID: provenance.sourceEventID,
            sourceEventKind: provenance.sourceEventKind,
            sourceEventSummary: provenance.sourceEventSummary,
            traceEventCount: provenance.traceEventCount,
            toolCallCount: provenance.toolCallCount,
            artifactDirectoryPath: provenance.artifactDirectoryPath,
            artifactPaths: provenance.artifactPaths
        )
        let exportArtifacts = exportTaskResultArtifacts(record: record, workspacePath: workspacePath)
        record.briefArtifactPath = exportArtifacts.briefPath
        record.manifestArtifactPath = exportArtifacts.manifestPath
        record.lineageArtifactPath = exportArtifacts.lineagePath
        upsertTaskResultRecord(record)
    }

    func taskResultBrief(for record: SBTaskResultRecord?) -> SBTaskResultBrief? {
        guard let record else { return nil }
        return SBTaskResultBrief.derive(
            record: record,
            lineageSummary: taskResultLineageSummary(for: record)
        )
    }

    func taskResultArtifactManifest(for record: SBTaskResultRecord?) -> SBTaskResultArtifactManifest? {
        guard let record else { return nil }
        return SBTaskResultArtifactManifest.derive(
            record: record,
            lineageSummary: taskResultLineageSummary(for: record)
        )
    }

    func taskResultLineageArtifactManifest(for record: SBTaskResultRecord?) -> SBTaskResultLineageArtifactManifest? {
        guard let record else { return nil }
        return SBTaskResultLineageArtifactManifest.derive(
            lineage: taskResultLineage(for: record),
            selectedResultId: record.resultId
        )
    }

    func taskResultPackageSummary(for record: SBTaskResultRecord?) -> SBTaskResultPackageSummary? {
        guard let record else { return nil }
        return SBTaskResultPackageSummary.derive(
            record: record,
            lineageSummary: taskResultLineageSummary(for: record),
            brief: taskResultBrief(for: record),
            manifest: taskResultArtifactManifest(for: record),
            lineageManifest: taskResultLineageArtifactManifest(for: record)
        )
    }

    func openTaskResult(_ record: SBTaskResultRecord) {
        if let sessionId = normalized(record.sessionId) {
            selectedSidebarSection = .chat
            selection = SBSelectionState(sessionId: sessionId, runId: record.runId, taskResultId: record.resultId)
            return
        }
        selectedSidebarSection = .runs
        selection = SBSelectionState(runId: record.runId, taskResultId: record.resultId)
    }

    func openTaskResultRecoveryAction(
        _ action: SBTaskResultRecoveryAction,
        resultTitle: String,
        resultVersion: String? = nil
    ) {
        let originSubtitle: String
        if let resultVersion = normalized(resultVersion) {
            originSubtitle = "\(action.subtitle) • \(resultVersion)"
        } else {
            originSubtitle = action.subtitle
        }
        openCommandRunner(
            path: action.expectedPath,
            rawCommand: action.rawCommand,
            originTitle: resultTitle,
            originSubtitle: originSubtitle
        )
    }

    private func upsertTaskDeliveryRecord(_ record: SBTaskDeliveryRecord) {
        taskDeliveryRecords[record.runId] = record
        persist()
        notifyDataChanged()
    }

    private func upsertTaskResultRecord(_ record: SBTaskResultRecord) {
        taskResultRecords[record.resultId] = record
        persist()
        notifyDataChanged()
    }

    private func exportTaskResultArtifacts(record: SBTaskResultRecord, workspacePath: String) -> SBTaskResultExportArtifacts {
        let baseDirectory = normalized(record.artifactDirectoryPath)
            ?? normalized(workspacePath)
            ?? FileManager.default.currentDirectoryPath
        guard !baseDirectory.isEmpty else {
            return SBTaskResultExportArtifacts(briefPath: nil, manifestPath: nil, lineagePath: nil)
        }

        let directoryURL = URL(fileURLWithPath: baseDirectory, isDirectory: true)
        var exportedRecord = record
        let briefURL = directoryURL.appendingPathComponent(SBTaskResultBrief.artifactFileName(generation: record.generation))
        let manifestURL = directoryURL.appendingPathComponent(SBTaskResultArtifactManifest.artifactFileName(generation: record.generation))
        let lineageURL = directoryURL.appendingPathComponent(SBTaskResultLineageArtifactManifest.artifactFileName())
        exportedRecord.briefArtifactPath = briefURL.path
        exportedRecord.manifestArtifactPath = manifestURL.path
        exportedRecord.lineageArtifactPath = lineageURL.path
        let lineage = (taskResultLineage(for: record) + [exportedRecord]).sorted(by: Self.compareTaskResultRecords)
        let lineageSummary = SBTaskResultLineageSummary.derive(from: lineage, selectedResultId: exportedRecord.resultId)
        let brief = SBTaskResultBrief.derive(
            record: exportedRecord,
            lineageSummary: lineageSummary
        )
        let manifest = SBTaskResultArtifactManifest.derive(record: exportedRecord, lineageSummary: lineageSummary)
        let lineageManifest = SBTaskResultLineageArtifactManifest.derive(
            lineage: lineage,
            selectedResultId: exportedRecord.resultId
        )

        do {
            try FileManager.default.createDirectory(at: directoryURL, withIntermediateDirectories: true, attributes: nil)
            try brief.markdown.write(to: briefURL, atomically: true, encoding: .utf8)
            if let manifestText = manifest.jsonText() {
                try manifestText.write(to: manifestURL, atomically: true, encoding: .utf8)
            }
            if let lineageText = lineageManifest?.jsonText() {
                try lineageText.write(to: lineageURL, atomically: true, encoding: .utf8)
            }
            return SBTaskResultExportArtifacts(
                briefPath: briefURL.path,
                manifestPath: FileManager.default.fileExists(atPath: manifestURL.path) ? manifestURL.path : nil,
                lineagePath: FileManager.default.fileExists(atPath: lineageURL.path) ? lineageURL.path : nil
            )
        } catch {
            return SBTaskResultExportArtifacts(briefPath: nil, manifestPath: nil, lineagePath: nil)
        }
    }

    func navigate(to route: SBAppRoute) {
        switch route {
        case .contextPack:
            contextPackSurface = .sharedReadOnly
        case .section(.contextPacks):
            contextPackSurface = .nativeEditor
        default:
            contextPackSurface = .nativeEditor
        }
        selectedSidebarSection = route.sidebarSection
        selection.apply(route)
    }

    func beginNewChat(prefill: String? = nil) {
        navigate(to: .newChat)
        chatPresentation.requestedDraftText = Self.normalizedText(prefill)
        chatPresentation.requestRevision += 1
    }

    func openSearch(query: String? = nil, focusQuery: Bool = true) {
        navigate(to: .section(.search))
        let normalizedQuery = query?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let normalizedQuery, !normalizedQuery.isEmpty {
            searchPresentation.requestedQuery = normalizedQuery
        }
        searchPresentation.shouldFocusQuery = focusQuery
        searchPresentation.requestRevision += 1
    }

    func openContextPackEditor(packId: String? = nil) {
        contextPackSurface = .nativeEditor
        selectedSidebarSection = .contextPacks
        if let packId = packId?.trimmingCharacters(in: .whitespacesAndNewlines), !packId.isEmpty {
            selection.packId = packId
        }
    }

    func consumeSearchPresentationRequest(clearQuery: Bool = false) {
        if clearQuery {
            searchPresentation.requestedQuery = nil
        }
        searchPresentation.shouldFocusQuery = false
    }

    func consumeChatPresentationRequest(clearDraft: Bool = false) {
        if clearDraft {
            chatPresentation.requestedDraftText = nil
        }
    }

    func openCommandRunner(path: String? = nil, rawCommand: String? = nil, originTitle: String? = nil, originSubtitle: String? = nil) {
        selectedSidebarSection = .commandRunner
        commandRunnerOriginTitle = nil
        commandRunnerOriginSubtitle = nil
        if let originTitle = originTitle?.trimmingCharacters(in: .whitespacesAndNewlines), !originTitle.isEmpty {
            commandRunnerOriginTitle = originTitle
        }
        if let originSubtitle = originSubtitle?.trimmingCharacters(in: .whitespacesAndNewlines), !originSubtitle.isEmpty {
            commandRunnerOriginSubtitle = originSubtitle
        }
        if let path = path?.trimmingCharacters(in: .whitespacesAndNewlines), !path.isEmpty {
            commandRunnerPreselectedPath = path
        }
        if let rawCommand = rawCommand?.trimmingCharacters(in: .whitespacesAndNewlines), !rawCommand.isEmpty {
            commandRunnerPrefilledRawCommand = rawCommand
            rememberLastCommand(rawCommand)
        }
    }

    private static func normalizedText(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }

    func performDiagnosticsAction(_ action: SBServiceDiagnosticsAction) async {
        switch action.kind {
        case .openSettings:
            navigate(to: .section(.settings))
        case .checkDaemon:
            await checkDaemonNow()
        case .startDaemon:
            if let rawCommand = action.rawCommand {
                rememberLastCommand(rawCommand)
            }
            await startDaemon()
        case .openCommand:
            let summary = SBServiceDiagnosticsSummary.derive(mode: uiMode, diagnostics: serviceDiagnostics)
            openCommandRunner(
                path: action.expectedPath,
                rawCommand: action.rawCommand,
                originTitle: summary.title,
                originSubtitle: summary.subtitle
            )
        }
    }

    func registerActiveRunCancel(_ handler: (() -> Void)?) {
        activeRunCancelHandler = handler
    }

    func cancelActiveRun() {
        guard let active = activeRun else { return }
        activeRunCancelHandler?()
        activeRunCancelHandler = nil
        activeRun = SBRun(
            id: active.id,
            title: active.title,
            status: .canceled,
            startedAt: active.startedAt,
            durationMs: active.durationMs,
            costUsd: active.costUsd,
            trigger: active.trigger
        )
    }

    func refreshConnectivity() async {
        switch uiMode {
        case .mock:
            banner = nil
        case .live:
            let reachable = await liveStore.daemonReachable()
            if reachable {
                let detail = liveStore.latestLiveErrorMessage()?.trimmingCharacters(in: .whitespacesAndNewlines)
                if let detail, !detail.isEmpty {
                    banner = SBConnectivityBanner(
                        level: .warning,
                        message: "LIVE mode connected to daemon. \(detail)"
                    )
                } else {
                    banner = nil
                }
                return
            }

            // If a stale token is persisted, try refreshing from serve_auth.json once.
            let tokenRefresh = refreshDaemonTokenFromDisk(announce: false)
            if tokenRefresh.changed {
                let retried = await liveStore.daemonReachable()
                if retried {
                    let detail = liveStore.latestLiveErrorMessage()?.trimmingCharacters(in: .whitespacesAndNewlines)
                    if let detail, !detail.isEmpty {
                        banner = SBConnectivityBanner(
                            level: .warning,
                            message: "LIVE mode connected to daemon. \(detail)"
                        )
                    } else {
                        banner = nil
                    }
                    return
                }
            }

            let detail = liveStore.latestLiveErrorMessage()?.trimmingCharacters(in: .whitespacesAndNewlines)
            let baseMessage = "LIVE mode enabled but the shared serve-ui workspace cannot reach the daemon or token is invalid. Native recovery controls remain available; the app no longer substitutes mock workspace data."
            banner = SBConnectivityBanner(
                level: .warning,
                message: (detail?.isEmpty == false)
                    ? "\(baseMessage) Details: \(detail!)"
                    : baseMessage
            )
        }
    }

    func setMode(_ mode: SBUIMode) {
        uiMode = mode
        rebuildLiveStore()
        Task { await refreshConnectivity() }
    }

    func applyRoute(_ route: SBAppRoute) {
        if case .taskResult(let id) = route, let record = taskResultRecord(id: id) {
            openTaskResult(record)
            return
        }
        navigate(to: route)
    }

    private func latestTaskResultHeads() -> [SBTaskResultRecord] {
        Dictionary(grouping: taskResultRecords.values, by: \.lineageId)
            .compactMap { _, records in
                records.sorted(by: Self.compareTaskResultRecords).first
            }
    }

    private static func compareTaskResultRecords(_ lhs: SBTaskResultRecord, _ rhs: SBTaskResultRecord) -> Bool {
        if lhs.deliveredAt == rhs.deliveredAt {
            if lhs.generation == rhs.generation {
                return lhs.resultId > rhs.resultId
            }
            return lhs.generation > rhs.generation
        }
        return lhs.deliveredAt > rhs.deliveredAt
    }

    private static func normalizedTaskResultRecords(_ records: [String: SBTaskResultRecord]) -> [String: SBTaskResultRecord] {
        Dictionary(
            uniqueKeysWithValues: records.values.map { record in
                let normalized = SBTaskResultRecord(
                    runId: record.runId,
                    resultId: record.resultId,
                    lineageId: record.lineageId,
                    generation: record.generation,
                    parentResultId: record.parentResultId,
                    sessionId: record.sessionId,
                    title: record.title,
                    summaryText: record.summaryText,
                    commitMessage: record.commitMessage,
                    commitSummary: record.commitSummary,
                    deliveredAt: record.deliveredAt,
                    changedFileCount: record.changedFileCount,
                    changedPaths: record.changedPaths,
                    triggerLabel: record.triggerLabel,
                    sourceEventID: record.sourceEventID,
                    sourceEventKind: record.sourceEventKind,
                    sourceEventSummary: record.sourceEventSummary,
                    traceEventCount: record.traceEventCount,
                    toolCallCount: record.toolCallCount,
                    artifactDirectoryPath: record.artifactDirectoryPath,
                    artifactPaths: record.artifactPaths,
                    briefArtifactPath: record.briefArtifactPath,
                    manifestArtifactPath: record.manifestArtifactPath,
                    lineageArtifactPath: record.lineageArtifactPath
                )
                return (normalized.resultId, normalized)
            }
        )
    }

    func checkDaemonNow() async {
        await refreshConnectivity()
    }

    func daemonStartCommand() -> String? {
        daemonController.resolvedStartCommand(
            daemonURL: daemonURL,
            workspacePath: workspacePath,
            pythonPath: normalizedPythonPath()
        )
    }

    func startDaemon() async {
        let command = daemonController.resolvedStartCommand(
            daemonURL: daemonURL,
            workspacePath: workspacePath,
            pythonPath: normalizedPythonPath()
        )
        if daemonController.isRunning {
            daemonControlMessage = "Daemon is already running."
            await refreshConnectivity()
            return
        }

        _ = refreshDaemonTokenFromDisk(announce: false)
        if await liveStore.daemonReachable() {
            rebuildLiveStore()
            daemonControlMessage = "Daemon is already running at \(daemonURL)."
            await refreshConnectivity()
            return
        }

        if await daemonController.healthCheck(urlString: daemonURL) {
            let tokenRefresh = refreshDaemonTokenFromDisk(announce: false)
            if tokenRefresh.changed {
                rebuildLiveStore()
            }
            if await liveStore.daemonReachable() {
                daemonControlMessage = "Daemon is already running at \(daemonURL)."
            } else {
                daemonControlMessage = "A service is responding on \(daemonURL), but daemon auth failed. Reload token or verify daemon URL."
            }
            await refreshConnectivity()
            return
        }

        if daemonController.isPortListening(daemonURL: daemonURL) {
            if daemonController.stopByPort(daemonURL: daemonURL) {
                daemonControlMessage = "Reclaimed daemon port before start."
            } else {
                let port = daemonController.daemonPort(daemonURL: daemonURL)
                let detail = daemonController.lastErrorMessage?.trimmingCharacters(in: .whitespacesAndNewlines)
                if let detail, !detail.isEmpty {
                    daemonControlMessage = "Port \(port) is already in use. Could not reclaim it: \(detail)"
                } else {
                    daemonControlMessage = "Port \(port) is already in use. Stop the existing process or change daemon URL."
                }
                await refreshConnectivity()
                return
            }
        }

        do {
            try daemonController.start(
                command: command,
                workspacePath: workspacePath,
                envOverrides: runtimeEnvironmentOverrides()
            )
            daemonControlMessage = "Daemon start requested with: \(command)"
            rebuildLiveStore()
            for _ in 0..<8 {
                _ = refreshDaemonTokenFromDisk(announce: false)
                if let failure = daemonController.pollExitFailure() {
                    daemonControlMessage = "Daemon exited during startup: \(failure)"
                    await refreshConnectivity()
                    return
                }
                if await liveStore.daemonReachable() {
                    await refreshConnectivity()
                    return
                }
                try? await Task.sleep(nanoseconds: 500_000_000)
            }
            await refreshConnectivity()
            daemonControlMessage = "Daemon process started, but connectivity check failed. Verify token and URL."
        } catch {
            if await daemonController.healthCheck(urlString: daemonURL) {
                _ = refreshDaemonTokenFromDisk(announce: false)
                rebuildLiveStore()
                daemonControlMessage = "Daemon is already running at \(daemonURL)."
                await refreshConnectivity()
                return
            }
            let detail = daemonController.lastErrorMessage ?? error.localizedDescription
            daemonControlMessage = "Failed to start daemon: \(detail)"
        }
    }

    func stopDaemon() async {
        if daemonController.isRunning {
            daemonController.stopIfRunning()
            if daemonController.isPortListening(daemonURL: daemonURL) {
                let stopped = daemonController.stopByPort(daemonURL: daemonURL)
                if stopped {
                    daemonControlMessage = "Daemon stop requested."
                } else if let detail = daemonController.lastErrorMessage?.trimmingCharacters(in: .whitespacesAndNewlines), !detail.isEmpty {
                    daemonControlMessage = "Daemon stop requested, but cleanup failed: \(detail)"
                } else {
                    daemonControlMessage = "Daemon stop requested, but cleanup failed."
                }
            } else {
                daemonControlMessage = "Daemon stop requested."
            }
        } else {
            let reachable = await daemonController.healthCheck(urlString: daemonURL)
            let listening = daemonController.isPortListening(daemonURL: daemonURL)
            guard reachable || listening else {
                daemonControlMessage = "No daemon process is running on the configured URL/port."
                await refreshConnectivity()
                return
            }

            let stopped = daemonController.stopByPort(daemonURL: daemonURL)
            if stopped {
                let port = daemonController.daemonPort(daemonURL: daemonURL)
                daemonControlMessage = "Daemon stop requested for port \(port)."
            } else {
                let detail = daemonController.lastErrorMessage?.trimmingCharacters(in: .whitespacesAndNewlines)
                if let detail, !detail.isEmpty {
                    daemonControlMessage = "Could not stop daemon process on the configured port. \(detail)"
                } else {
                    daemonControlMessage = "Could not stop daemon process on the configured port."
                }
            }
        }

        for _ in 0..<8 {
            let reachable = await daemonController.healthCheck(urlString: daemonURL)
            let listening = daemonController.isPortListening(daemonURL: daemonURL)
            if !reachable && !listening {
                await refreshConnectivity()
                return
            }
            try? await Task.sleep(nanoseconds: 300_000_000)
        }
        daemonControlMessage = "Stop requested, but daemon still appears active. Check process permissions and retry."
        await refreshConnectivity()
    }

    func appSupportURL() -> URL {
        FileManager.default.secondBrainAppSupportDirectory()
    }

    func openLogsFolder() {
#if os(macOS)
        NSWorkspace.shared.open(appSupportURL())
#endif
    }

    @discardableResult
    func loadDaemonTokenFromDisk() -> Bool {
        let result = refreshDaemonTokenFromDisk(announce: true)
        return result.available
    }

    private func persist() {
        defaults.set(uiMode.rawValue, forKey: "SB_UI_MODE_STORED")
        defaults.set(daemonURL, forKey: "SB_DAEMON_URL_STORED")
        defaults.set(daemonToken, forKey: "SB_DAEMON_TOKEN_STORED")
        defaults.set(daemonPythonPath, forKey: "SB_DAEMON_PYTHON_PATH_STORED")
        defaults.set(chatProvider, forKey: "SB_CHAT_PROVIDER_STORED")
        defaults.set(chatModel, forKey: "SB_CHAT_MODEL_STORED")
        defaults.set(overrideOpenAIModel, forKey: "SB_OPENAI_MODEL_OVERRIDE_STORED")
        defaults.set(overrideOpenAIAPIRegion, forKey: "SB_OPENAI_API_REGION_OVERRIDE_STORED")
        defaults.set(overrideOpenAIAPIBase, forKey: "SB_OPENAI_API_BASE_OVERRIDE_STORED")
        defaults.set(overrideGeminiModel, forKey: "SB_GEMINI_MODEL_OVERRIDE_STORED")
        defaults.set(overrideGeminiSearchModel, forKey: "SB_GEMINI_SEARCH_MODEL_OVERRIDE_STORED")
        defaults.set(overrideAnthropicModel, forKey: "SB_ANTHROPIC_MODEL_OVERRIDE_STORED")
        defaults.set(workspacePath, forKey: "SB_WORKSPACE_PATH")
        defaults.set(lastCommand, forKey: "SB_LAST_COMMAND")
        let taskDeliveryData = try? JSONEncoder.secondBrainEncoder().encode(taskDeliveryRecords)
        defaults.set(taskDeliveryData, forKey: "SB_TASK_DELIVERY_RECORDS")
        let taskResultData = try? JSONEncoder.secondBrainEncoder().encode(taskResultRecords)
        defaults.set(taskResultData, forKey: "SB_TASK_RESULT_RECORDS")
    }

    static func makeClient(urlString: String, token: String? = nil) -> SBClient? {
        guard let url = URL(string: urlString) else { return nil }
        return SBClient(baseURL: url, authToken: token)
    }

    static func discoverDaemonToken(
        workspacePath: String,
        env: [String: String] = ProcessInfo.processInfo.environment,
        homeDirectory: URL = FileManager.default.homeDirectoryForCurrentUser
    ) -> (token: String?, path: String?) {
        var candidates: [URL] = []

        if let explicitAuthPath = env["SB_SERVE_AUTH_FILE"], !explicitAuthPath.isEmpty {
            candidates.append(URL(fileURLWithPath: explicitAuthPath))
        }
        if let stateDir = env["SB_STATE_DIR"], !stateDir.isEmpty {
            candidates.append(URL(fileURLWithPath: stateDir).appendingPathComponent("serve_auth.json"))
        }

        let workspaceURL = URL(fileURLWithPath: workspacePath)
        candidates.append(workspaceURL.appendingPathComponent("brain/state/serve_auth.json"))
        candidates.append(workspaceURL.appendingPathComponent(".secondbrain/state/serve_auth.json"))
        candidates.append(homeDirectory.appendingPathComponent(".secondbrain/state/serve_auth.json"))
        candidates.append(homeDirectory.appendingPathComponent(".secondbrain/serve_auth.json"))

        for url in candidates {
            guard let data = try? Data(contentsOf: url) else { continue }
            let token: String
            if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let value = obj["token"] {
                token = SBAuthToken.normalize(String(describing: value))
            } else if let raw = String(data: data, encoding: .utf8) {
                token = SBAuthToken.normalize(raw)
            } else {
                continue
            }
            guard !token.isEmpty else { continue }
            return (token, url.path)
        }
        return (nil, nil)
    }

    private static func normalizeDaemonURL(_ raw: String) -> String {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return defaultDaemonURL
        }
        if !trimmed.contains("://") {
            trimmed = "http://\(trimmed)"
        }
        guard var components = URLComponents(string: trimmed) else {
            return defaultDaemonURL
        }
        if components.scheme == nil || components.scheme?.isEmpty == true {
            components.scheme = "http"
        }
        if components.host == nil || components.host?.isEmpty == true {
            components.host = "127.0.0.1"
        }
        if components.path.isEmpty == false && components.path != "/" {
            components.path = ""
        }
        let host = components.host?.lowercased() ?? ""
        if (host == "127.0.0.1" || host == "localhost"), components.port == 8787 {
            components.port = 8765
        }
        if components.port == nil {
            components.port = 8765
        }
        return components.string ?? defaultDaemonURL
    }

    private func refreshDaemonTokenFromDisk(announce: Bool) -> (available: Bool, changed: Bool) {
        let detection = Self.discoverDaemonToken(workspacePath: workspacePath)
        let discovered = SBAuthToken.normalize(detection.token)
        guard !discovered.isEmpty else {
            if announce {
                daemonControlMessage = "No daemon token found. Start `sb serve` or set SB_DAEMON_TOKEN."
            }
            return (false, false)
        }

        let changed = daemonToken != discovered || daemonTokenSourcePath != detection.path
        if changed {
            daemonToken = discovered
            daemonTokenSourcePath = detection.path
        }

        if announce {
            if changed {
                daemonControlMessage = "Loaded daemon token from \(detection.path ?? "detected path")."
            } else {
                daemonControlMessage = "Daemon token is up to date."
            }
        }
        return (true, changed)
    }

    private func normalizedPythonPath() -> String? {
        let value = daemonPythonPath.trimmingCharacters(in: .whitespacesAndNewlines)
        return value.isEmpty ? nil : value
    }

    func resolvedChatProvider() -> String {
        let value = chatProvider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return value.isEmpty ? "openai" : value
    }

    func resolvedChatModel() -> String? {
        let value = chatModel.trimmingCharacters(in: .whitespacesAndNewlines)
        return value.isEmpty ? nil : value
    }

    func runtimeEnvironmentOverrides() -> [String: String] {
        var overrides: [String: String] = [:]
        let pairs: [(String, String)] = [
            ("OPENAI_API_KEY", overrideOpenAIKey),
            ("GOOGLE_API_KEY", overrideGoogleAPIKey),
            ("ANTHROPIC_API_KEY", overrideAnthropicAPIKey),
            ("HF_TOKEN", overrideHFToken),
            ("SB_TELEGRAM_BOT_TOKEN", overrideTelegramBotToken),
            ("SB_OPENAI_MODEL", overrideOpenAIModel),
            ("SB_OPENAI_API_REGION", overrideOpenAIAPIRegion),
            ("SB_OPENAI_API_BASE", overrideOpenAIAPIBase),
            ("SB_GEMINI_MODEL", overrideGeminiModel),
            ("SB_GEMINI_SEARCH_MODEL", overrideGeminiSearchModel),
            ("SB_ANTHROPIC_MODEL", overrideAnthropicModel),
        ]
        for (key, raw) in pairs {
            let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !value.isEmpty else { continue }
            overrides[key] = value
        }
        return overrides
    }

    private func normalized(_ value: String?) -> String? {
        let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

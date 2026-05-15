import Foundation

protocol SBStore: AnyObject {
    func daemonReachable() async -> Bool
    func latestLiveErrorMessage() -> String?
    func fetchProviderModels(provider: String) async -> SBModelCatalog

    func fetchCommands() async -> [SBCommand]
    func runCommand(command: String) async -> SBCommandRunResult
    func runCommandStream(command: String) -> AsyncStream<String>

    func fetchChatSessions() async -> [SBChatSession]
    func fetchChatMessages(sessionId: String) async -> [SBChatMessage]
    func sendChatMessage(sessionId: String?, text: String) async -> SBChatMessage
    func pinMessageToPack(messageId: String, packId: String?) async

    func search(query: String) async -> [SBSearchResult]
    func createPackFromSearchResults(resultIds: [String], name: String) async -> SBContextPack

    func fetchContextPacks() async -> [SBContextPack]
    func saveContextPack(_ pack: SBContextPack) async
    func removePackItem(packId: String, itemId: String) async
    func exportPack(packId: String) async -> URL?
    func importPack() async -> SBContextPack?

    func fetchRuns() async -> [SBRun]
    func fetchRunDetail(id: String) async -> SBRun?
    func fetchTraceEvents(runId: String) async -> [SBTraceEvent]

    func fetchApprovals() async -> [SBApproval]
    func setApproval(id: String, status: SBApprovalStatus, scope: String, persistRule: Bool) async

    func fetchAutomations() async -> [SBAutomation]
    func fetchAutomationDetail(id: String) async -> (SBAutomation, [SBAutomationRun])?
    func createAutomation(name: String, command: String, schedule: String) async
    func runAutomationNow(id: String) async
    func setAutomationEnabled(id: String, enabled: Bool) async
    func removeAutomation(id: String, deleteRuns: Bool) async
    func fetchIntegrations() async -> [SBIntegration]
    func fetchIntegrationDetail(id: String) async -> (SBIntegration, [SBIntegrationRun])?
    func syncIntegration(id: String) async -> SBCommandRunResult?
    func testIntegration(id: String) async -> SBCommandRunResult?
    func fetchMemorySnapshot() async -> SBMemorySnapshot
    func forgetMemory(memoryId: String?, sessionId: String?, memoryType: String?, key: String?) async
    func redactMemory(memoryId: String, replacement: String) async
}

final class MockStore: SBStore {
    private var chatSessions = PreviewData.chatSessions
    private var messagesBySession: [String: [SBChatMessage]] = [
        "chat_1": PreviewData.chatMessages,
    ]
    private var searchResults = PreviewData.searchResults
    private var packs = PreviewData.contextPacks
    private var runs = PreviewData.runs
    private var traceEvents = PreviewData.traceEvents
    private var approvals = PreviewData.approvals
    private var commands = PreviewData.commands
    private var automations = PreviewData.automations
    private var automationRuns = PreviewData.automationRuns
    private var integrations = PreviewData.integrations
    private var memorySnapshot = PreviewData.memorySnapshot

    func daemonReachable() async -> Bool { true }
    func latestLiveErrorMessage() -> String? { nil }
    func fetchProviderModels(provider: String) async -> SBModelCatalog {
        let normalized = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return SBModelCatalog(
            provider: normalized,
            source: "mock",
            models: Self.defaultModels(for: normalized),
            warning: nil
        )
    }

    func fetchCommands() async -> [SBCommand] {
        if let discovered = SBLocalCLIParity.loadCommands(), !discovered.isEmpty {
            commands = discovered
        }
        return commands
    }

    func runCommand(command: String) async -> SBCommandRunResult {
        let start = Date()
        try? await Task.sleep(nanoseconds: 350_000_000)
        let output = "[mock] Executed: \(command)\n[mock] Completed successfully"

        let run = SBRun(
            id: "run_\(UUID().uuidString.prefix(8))",
            title: command,
            status: .completed,
            startedAt: start,
            durationMs: 350,
            costUsd: 0.01,
            trigger: "command_runner"
        )
        runs.insert(run, at: 0)

        return SBCommandRunResult(command: command, output: output, exitCode: 0, startedAt: start, durationMs: 350)
    }

    func runCommandStream(command: String) -> AsyncStream<String> {
        let lines = [
            "[mock] starting \(command)",
            "[mock] resolving schema and arguments",
            "[mock] running...",
            "[mock] Executed: \(command)",
            "[mock] Completed successfully",
            "[mock] completed exit=0",
        ]
        return AsyncStream { continuation in
            Task {
                let start = Date()
                for line in lines {
                    continuation.yield(line)
                    try? await Task.sleep(nanoseconds: 350_000_000)
                }
                let run = SBRun(
                    id: "run_\(UUID().uuidString.prefix(8))",
                    title: command,
                    status: .completed,
                    startedAt: start,
                    durationMs: 350,
                    costUsd: 0.01,
                    trigger: "command_runner"
                )
                runs.insert(run, at: 0)
                continuation.finish()
            }
        }
    }

    func fetchChatSessions() async -> [SBChatSession] {
        chatSessions.sorted(by: { $0.updatedAt > $1.updatedAt })
    }

    func fetchChatMessages(sessionId: String) async -> [SBChatMessage] {
        messagesBySession[sessionId, default: []].sorted(by: { $0.createdAt < $1.createdAt })
    }

    func sendChatMessage(sessionId: String?, text: String) async -> SBChatMessage {
        let sid: String
        if let sessionId {
            sid = sessionId
        } else {
            sid = "chat_\(UUID().uuidString.prefix(6))"
            chatSessions.insert(
                SBChatSession(
                    id: sid,
                    title: String(text.prefix(28)) + "...",
                    updatedAt: Date(),
                    tags: ["new"],
                    modelName: "gpt-5-mini",
                    costUsd: nil,
                    latencyMs: nil
                ),
                at: 0
            )
        }

        let user = SBChatMessage(id: UUID().uuidString, sessionId: sid, role: .user, text: text, createdAt: Date())
        let assistant = SBChatMessage(
            id: UUID().uuidString,
            sessionId: sid,
            role: .assistant,
            text: "[mock stream] Working on: \(text)",
            createdAt: Date().addingTimeInterval(0.2)
        )
        messagesBySession[sid, default: []].append(user)
        messagesBySession[sid, default: []].append(assistant)

        if let index = chatSessions.firstIndex(where: { $0.id == sid }) {
            chatSessions[index].updatedAt = Date()
        }
        return assistant
    }

    func pinMessageToPack(messageId: String, packId: String?) async {
        let resolvedPackId: String
        if let packId {
            resolvedPackId = packId
        } else if let first = packs.first {
            resolvedPackId = first.id
        } else {
            let newPack = SBContextPack(id: "pack_\(UUID().uuidString.prefix(6))", name: "Pinned from Chat", items: [], updatedAt: Date(), tokenEstimate: 0)
            packs.append(newPack)
            resolvedPackId = newPack.id
        }

        guard let packIndex = packs.firstIndex(where: { $0.id == resolvedPackId }) else { return }
        packs[packIndex].items.append(
            SBPackItem(id: UUID().uuidString, type: .message, title: "Pinned message", note: nil, referencedId: messageId)
        )
        packs[packIndex].updatedAt = Date()
    }

    func search(query: String) async -> [SBSearchResult] {
        if query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return searchResults
        }
        return searchResults.filter {
            $0.title.localizedCaseInsensitiveContains(query)
                || $0.snippet.localizedCaseInsensitiveContains(query)
        }
    }

    func createPackFromSearchResults(resultIds: [String], name: String) async -> SBContextPack {
        let items: [SBPackItem] = resultIds.map {
            SBPackItem(id: UUID().uuidString, type: .searchResult, title: "Pinned result", note: nil, referencedId: $0)
        }
        let pack = SBContextPack(id: "pack_\(UUID().uuidString.prefix(6))", name: name, items: items, updatedAt: Date(), tokenEstimate: items.count * 180)
        packs.insert(pack, at: 0)
        return pack
    }

    func fetchContextPacks() async -> [SBContextPack] {
        packs.sorted(by: { $0.updatedAt > $1.updatedAt })
    }

    func saveContextPack(_ pack: SBContextPack) async {
        if let index = packs.firstIndex(where: { $0.id == pack.id }) {
            packs[index] = pack
        } else {
            packs.insert(pack, at: 0)
        }
    }

    func removePackItem(packId: String, itemId: String) async {
        guard let index = packs.firstIndex(where: { $0.id == packId }) else { return }
        packs[index].items.removeAll(where: { $0.id == itemId })
        packs[index].updatedAt = Date()
    }

    func exportPack(packId: String) async -> URL? {
        guard let pack = packs.first(where: { $0.id == packId }) else { return nil }
        let dir = FileManager.default.secondBrainAppSupportDirectory()
        let url = dir.appendingPathComponent("\(pack.name.replacingOccurrences(of: " ", with: "_"))_\(pack.id).json")
        do {
            let data = try JSONEncoder.secondBrainEncoder().encode(pack)
            try data.write(to: url)
            return url
        } catch {
            return nil
        }
    }

    func importPack() async -> SBContextPack? {
        let pack = SBContextPack(id: "pack_\(UUID().uuidString.prefix(6))", name: "Imported Pack", items: [], updatedAt: Date(), tokenEstimate: 0)
        packs.insert(pack, at: 0)
        return pack
    }

    func fetchRuns() async -> [SBRun] {
        runs.sorted(by: { $0.startedAt > $1.startedAt })
    }

    func fetchRunDetail(id: String) async -> SBRun? {
        runs.first(where: { $0.id == id })
    }

    func fetchTraceEvents(runId: String) async -> [SBTraceEvent] {
        traceEvents.filter { $0.runId == runId }.sorted(by: { $0.ts < $1.ts })
    }

    func fetchApprovals() async -> [SBApproval] {
        approvals.sorted(by: { $0.createdAt > $1.createdAt })
    }

    func setApproval(id: String, status: SBApprovalStatus, scope: String, persistRule: Bool) async {
        _ = (scope, persistRule)
        guard let index = approvals.firstIndex(where: { $0.id == id }) else { return }
        approvals[index].status = status
    }

    func fetchAutomations() async -> [SBAutomation] {
        automations
    }

    func fetchAutomationDetail(id: String) async -> (SBAutomation, [SBAutomationRun])? {
        guard let automation = automations.first(where: { $0.id == id }) else { return nil }
        return (automation, automationRuns.filter { $0.automationId == id })
    }

    func createAutomation(name: String, command: String, schedule: String) async {
        let record = SBAutomation(id: "auto_\(UUID().uuidString.prefix(6))", name: name, commandTitle: command, scheduleText: schedule, isEnabled: true, nextRunAt: Date().addingTimeInterval(3600))
        automations.insert(record, at: 0)
    }

    func runAutomationNow(id: String) async {
        guard let index = automations.firstIndex(where: { $0.id == id }) else { return }
        automations[index].nextRunAt = Date().addingTimeInterval(24 * 3600)
    }

    func setAutomationEnabled(id: String, enabled: Bool) async {
        guard let index = automations.firstIndex(where: { $0.id == id }) else { return }
        automations[index].isEnabled = enabled
    }

    func removeAutomation(id: String, deleteRuns: Bool) async {
        if deleteRuns {
            automationRuns.removeAll(where: { $0.automationId == id })
        }
        automations.removeAll(where: { $0.id == id })
    }

    func fetchIntegrations() async -> [SBIntegration] {
        integrations
    }

    func fetchIntegrationDetail(id: String) async -> (SBIntegration, [SBIntegrationRun])? {
        guard let integration = integrations.first(where: { $0.id == id }) else { return nil }
        return (integration, PreviewData.integrationRuns.filter { $0.integrationId == id })
    }

    func syncIntegration(id: String) async -> SBCommandRunResult? {
        let start = Date()
        return SBCommandRunResult(
            command: "sb integrations sync \(id)",
            output: "[mock] synced \(id)",
            exitCode: 0,
            startedAt: start,
            durationMs: 100
        )
    }

    func testIntegration(id: String) async -> SBCommandRunResult? {
        let start = Date()
        return SBCommandRunResult(
            command: "sb integrations test \(id)",
            output: "[mock] tested \(id)",
            exitCode: 0,
            startedAt: start,
            durationMs: 100
        )
    }

    func fetchMemorySnapshot() async -> SBMemorySnapshot {
        memorySnapshot
    }

    func forgetMemory(memoryId: String?, sessionId: String?, memoryType: String?, key: String?) async {
        if let memoryId {
            memorySnapshot.longTerm.removeAll(where: { $0.id == memoryId })
        } else if let sessionId, let key {
            memorySnapshot.workingMemory.removeAll(where: {
                $0.metadataSummary == sessionId && $0.title == key
            })
        } else if let memoryType, let key {
            memorySnapshot.workingMemory.removeAll(where: {
                $0.status == memoryType && $0.title == key
            })
        }
    }

    func redactMemory(memoryId: String, replacement: String) async {
        if let index = memorySnapshot.longTerm.firstIndex(where: { $0.id == memoryId }) {
            memorySnapshot.longTerm[index].detail = replacement
        }
    }
}

final class LiveStore: SBStore {
    private let client: SBClient?
    private let fallback: SBStore
    private var lastLiveErrorMessage: String?
    private var lastSchemaWarningMessage: String?
    private var lastVersionInfo: SBServiceVersionInfo?
    private var lastLocalSchemaMetadata: (schemaVersion: String?, rootCommand: String?, commandCount: Int?)?
    private var lastDaemonCommandCount: Int?
    private var lastKnownDaemonReachable = false
    private var lastSchemaSource = "unknown"
    private var lastFallbackReason: String?

    init(client: SBClient? = SBClient.fromEnvironment(), fallback: SBStore = MockStore()) {
        self.client = client
        self.fallback = fallback
    }

    func latestLiveErrorMessage() -> String? {
        let warning = lastSchemaWarningMessage?.trimmingCharacters(in: .whitespacesAndNewlines)
        let error = lastLiveErrorMessage?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let error, !error.isEmpty {
            if let warning, !warning.isEmpty {
                return "\(error) \(warning)"
            }
            return error
        }
        return warning
    }

    func diagnosticsSnapshot(modeLabel: String = "LIVE") -> SBServiceDiagnostics {
        let local = lastLocalSchemaMetadata ?? SBLocalCLIParity.localSchemaMetadata()
        return SBServiceDiagnostics(
            modeLabel: modeLabel,
            daemonReachable: lastKnownDaemonReachable,
            serviceName: lastVersionInfo?.service,
            localSchemaVersion: local?.schemaVersion,
            daemonSchemaVersion: lastVersionInfo?.schemaVersion,
            localRootCommand: local?.rootCommand,
            daemonRootCommand: lastVersionInfo?.rootCommand,
            localCommandCount: local?.commandCount,
            daemonCommandCount: lastDaemonCommandCount,
            schemaSource: lastSchemaSource,
            fallbackReason: lastFallbackReason,
            warningMessage: lastSchemaWarningMessage,
            errorMessage: lastLiveErrorMessage
        )
    }

    func fetchProviderModels(provider: String) async -> SBModelCatalog {
        let normalized = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard let client else {
            return await fallback.fetchProviderModels(provider: normalized)
        }
        do {
            let catalog = try await client.listModels(provider: normalized)
            clearLiveError()
            if !catalog.models.isEmpty {
                return catalog
            }

            let fallbackCatalog = await fallback.fetchProviderModels(provider: normalized)
            return SBModelCatalog(
                provider: normalized,
                source: catalog.source ?? fallbackCatalog.source,
                models: fallbackCatalog.models,
                warning: catalog.warning ?? "No models discovered from provider API."
            )
        } catch {
            recordLiveError("Could not load models for provider '\(normalized)': \(error.localizedDescription)")
            let fallbackCatalog = await fallback.fetchProviderModels(provider: normalized)
            if shouldUseMockFallback(for: error) {
                return SBModelCatalog(
                    provider: normalized,
                    source: fallbackCatalog.source,
                    models: fallbackCatalog.models,
                    warning: "Daemon/provider unavailable. Showing fallback model list."
                )
            }
            return SBModelCatalog(
                provider: normalized,
                source: nil,
                models: fallbackCatalog.models,
                warning: error.localizedDescription
            )
        }
    }

    func daemonReachable() async -> Bool {
        guard let client else {
            recordLiveError("Daemon client is not configured. Check daemon URL.")
            lastKnownDaemonReachable = false
            lastSchemaSource = "local"
            lastFallbackReason = "Daemon client is not configured. Local fallback remains available."
            return false
        }
        do {
            guard try await client.health() else {
                lastKnownDaemonReachable = false
                return false
            }
            let version = try await client.versionInfo()
            lastVersionInfo = version
            updateSchemaHealth(from: version)
            clearLiveError()
            lastKnownDaemonReachable = true
            return true
        } catch {
            recordLiveError(error.localizedDescription)
            lastKnownDaemonReachable = false
            return false
        }
    }

    func fetchCommands() async -> [SBCommand] {
        guard let client else { return await fallback.fetchCommands() }
        do {
            let commands = try await client.fetchCliSchema()
            lastDaemonCommandCount = commands.count
            lastSchemaSource = "daemon"
            lastFallbackReason = nil
            if let version = lastVersionInfo {
                updateSchemaHealth(from: version)
            } else if let local = SBLocalCLIParity.localSchemaMetadata(),
                      let localCount = local.commandCount,
                      localCount != commands.count
            {
                lastSchemaWarningMessage = "CLI schema drift detected: local commands=\(localCount), daemon commands=\(commands.count)."
            }
            clearLiveError()
            return commands
        } catch {
            recordLiveError("Could not load CLI schema from daemon: \(error.localizedDescription)")
            lastSchemaSource = "local-fallback"
            lastFallbackReason = "Using local CLI schema fallback because daemon schema could not be loaded."
            return await fallback.fetchCommands()
        }
    }

    func runCommand(command: String) async -> SBCommandRunResult {
        guard let client else {
            if let local = await SBLocalCLIParity.runLocalCommand(command: command) {
                recordLiveError("Daemon client is not configured. Ran command via local CLI fallback.")
                return local
            }
            return SBCommandRunResult(
                command: command,
                output: "LIVE mode error: daemon client is not configured. Check daemon URL.",
                exitCode: 1,
                startedAt: Date(),
                durationMs: 0
            )
        }
        do {
            let result = try await client.runCommand(command: command)
            clearLiveError()
            return result
        } catch {
            if shouldUseMockFallback(for: error),
               let local = await SBLocalCLIParity.runLocalCommand(command: command)
            {
                recordLiveError("Daemon unavailable. Ran command via local CLI fallback.")
                lastFallbackReason = "Commands are executing through local CLI fallback."
                return local
            }
            recordLiveError("Command run failed: \(error.localizedDescription)")
            return SBCommandRunResult(
                command: command,
                output: "LIVE mode command failed.\n\(error.localizedDescription)",
                exitCode: 1,
                startedAt: Date(),
                durationMs: 0
            )
        }
    }

    func runCommandStream(command: String) -> AsyncStream<String> {
        guard let client else {
            return SBLocalCLIParity.runLocalCommandStream(command: command)
        }

        return AsyncStream { continuation in
            let task = Task {
                let useDaemon: Bool
                do {
                    useDaemon = try await client.health()
                } catch {
                    useDaemon = false
                }

                if useDaemon {
                    clearLiveError()
                    for await line in client.runCommandStream(command: command) {
                        if Task.isCancelled { break }
                        continuation.yield(line)
                    }
                    continuation.finish()
                    return
                }

                recordLiveError("Daemon unavailable. Using local CLI fallback for command execution.")
                lastFallbackReason = "Streaming commands are executing through local CLI fallback."
                continuation.yield("[live] daemon unavailable; running local CLI fallback.")
                for await line in SBLocalCLIParity.runLocalCommandStream(command: command) {
                    if Task.isCancelled { break }
                    continuation.yield(line)
                }
                continuation.finish()
            }
            continuation.onTermination = { _ in
                task.cancel()
            }
        }
    }

    func fetchChatSessions() async -> [SBChatSession] {
        guard let client else { return await fallback.fetchChatSessions() }
        do {
            let sessions = try await client.listChatSessions()
            clearLiveError()
            return sessions
        } catch {
            recordLiveError("Could not load chat sessions: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchChatSessions()
            }
            return []
        }
    }

    func fetchChatMessages(sessionId: String) async -> [SBChatMessage] {
        guard let client else { return await fallback.fetchChatMessages(sessionId: sessionId) }
        do {
            let messages = try await client.listChatMessages(sessionId: sessionId)
            clearLiveError()
            return messages
        } catch {
            recordLiveError("Could not load chat messages: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchChatMessages(sessionId: sessionId)
            }
            return []
        }
    }

    func sendChatMessage(sessionId: String?, text: String) async -> SBChatMessage {
        guard let client else {
            return SBChatMessage(
                id: UUID().uuidString,
                sessionId: sessionId ?? "chat_live_error",
                role: .assistant,
                text: "[live error] Daemon client is not configured. Check daemon URL and token.",
                createdAt: Date()
            )
        }
        do {
            let message = try await client.sendChatMessage(sessionId: sessionId, text: text)
            clearLiveError()
            return message
        } catch {
            recordLiveError("Chat send failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.sendChatMessage(sessionId: sessionId, text: text)
            }
            let resolvedSessionId = sessionId ?? "chat_live_error_\(UUID().uuidString.prefix(8))"
            return SBChatMessage(
                id: UUID().uuidString,
                sessionId: resolvedSessionId,
                role: .assistant,
                text: "[live error] \(error.localizedDescription)",
                createdAt: Date()
            )
        }
    }

    func sendChatMessageStream(sessionId: String?, text: String) -> AsyncStream<SBChatStreamEvent> {
        sendChatMessageStream(sessionId: sessionId, text: text, agentProfile: nil, provider: nil, model: nil)
    }

    func sendChatMessageStream(sessionId: String?, text: String, agentProfile: String?) -> AsyncStream<SBChatStreamEvent> {
        sendChatMessageStream(sessionId: sessionId, text: text, agentProfile: agentProfile, provider: nil, model: nil)
    }

    func sendChatMessageStream(
        sessionId: String?,
        text: String,
        agentProfile: String?,
        provider: String?,
        model: String?
    ) -> AsyncStream<SBChatStreamEvent> {
        guard let client else {
            return AsyncStream { continuation in
                continuation.yield(.error("Daemon client is not configured. Check daemon URL and token."))
                continuation.finish()
            }
        }
        return client.sendChatMessageStream(
            sessionId: sessionId,
            text: text,
            agentProfile: agentProfile,
            provider: provider,
            model: model
        )
    }

    func pinMessageToPack(messageId: String, packId: String?) async {
        await fallback.pinMessageToPack(messageId: messageId, packId: packId)
    }

    func search(query: String) async -> [SBSearchResult] {
        guard let client else { return await fallback.search(query: query) }
        do {
            let results = try await client.search(query: query)
            clearLiveError()
            return results
        } catch {
            recordLiveError("Search failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.search(query: query)
            }
            return []
        }
    }

    func createPackFromSearchResults(resultIds: [String], name: String) async -> SBContextPack {
        await fallback.createPackFromSearchResults(resultIds: resultIds, name: name)
    }

    func fetchContextPacks() async -> [SBContextPack] {
        await fallback.fetchContextPacks()
    }

    func saveContextPack(_ pack: SBContextPack) async {
        await fallback.saveContextPack(pack)
    }

    func removePackItem(packId: String, itemId: String) async {
        await fallback.removePackItem(packId: packId, itemId: itemId)
    }

    func exportPack(packId: String) async -> URL? {
        await fallback.exportPack(packId: packId)
    }

    func importPack() async -> SBContextPack? {
        await fallback.importPack()
    }

    func fetchRuns() async -> [SBRun] {
        guard let client else { return await fallback.fetchRuns() }
        do {
            let runs = try await client.listRuns()
            clearLiveError()
            return runs
        } catch {
            recordLiveError("Could not load runs: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchRuns()
            }
            return []
        }
    }

    func fetchRunDetail(id: String) async -> SBRun? {
        guard let client else { return await fallback.fetchRunDetail(id: id) }
        do {
            let run = try await client.getRun(id: id)
            clearLiveError()
            return run
        } catch {
            recordLiveError("Could not load run detail: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchRunDetail(id: id)
            }
            return nil
        }
    }

    func fetchTraceEvents(runId: String) async -> [SBTraceEvent] {
        guard let client else { return await fallback.fetchTraceEvents(runId: runId) }
        do {
            let events = try await client.getTraceEvents(runId: runId)
            clearLiveError()
            return events
        } catch {
            recordLiveError("Could not load trace events: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchTraceEvents(runId: runId)
            }
            return []
        }
    }

    func fetchApprovals() async -> [SBApproval] {
        guard let client else { return await fallback.fetchApprovals() }
        do {
            let approvals = try await client.listApprovals()
            clearLiveError()
            return approvals
        } catch {
            recordLiveError("Could not load approvals: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchApprovals()
            }
            return []
        }
    }

    func setApproval(id: String, status: SBApprovalStatus, scope: String, persistRule: Bool) async {
        guard let client else {
            await fallback.setApproval(id: id, status: status, scope: scope, persistRule: persistRule)
            return
        }

        do {
            switch status {
            case .approved:
                try await client.approve(id: id, scope: scope, persistRule: persistRule)
            case .denied:
                try await client.deny(id: id, scope: scope, persistRule: persistRule)
            case .pending:
                break
            }
            clearLiveError()
        } catch {
            recordLiveError("Approval update failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                await fallback.setApproval(id: id, status: status, scope: scope, persistRule: persistRule)
            }
        }
    }

    func fetchAutomations() async -> [SBAutomation] {
        guard let client else { return await fallback.fetchAutomations() }
        do {
            let records = try await client.listAutomations()
            clearLiveError()
            return records
        } catch {
            recordLiveError("Could not load automations: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchAutomations()
            }
            return []
        }
    }

    func fetchAutomationDetail(id: String) async -> (SBAutomation, [SBAutomationRun])? {
        guard let client else { return await fallback.fetchAutomationDetail(id: id) }
        do {
            let detail = try await client.automationDetail(id: id)
            clearLiveError()
            return detail
        } catch {
            recordLiveError("Could not load automation detail: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchAutomationDetail(id: id)
            }
            return nil
        }
    }

    func createAutomation(name: String, command: String, schedule: String) async {
        recordLiveError("Automation creation is not wired into the mac control room yet. Use Terminal for create flows.")
        await fallback.createAutomation(name: name, command: command, schedule: schedule)
    }

    func runAutomationNow(id: String) async {
        guard let client else {
            await fallback.runAutomationNow(id: id)
            return
        }
        do {
            let result = try await client.runAutomationNow(id: id)
            if result.exitCode == 0 {
                clearLiveError()
            } else {
                recordLiveError("Automation run failed (\(id)): \(result.output)")
            }
        } catch {
            recordLiveError("Automation run failed (\(id)): \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                await fallback.runAutomationNow(id: id)
            }
        }
    }

    func setAutomationEnabled(id: String, enabled: Bool) async {
        guard let client else {
            await fallback.setAutomationEnabled(id: id, enabled: enabled)
            return
        }
        do {
            if enabled {
                _ = try await client.resumeAutomation(id: id)
            } else {
                _ = try await client.pauseAutomation(id: id)
            }
            clearLiveError()
        } catch {
            recordLiveError("Automation state update failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                await fallback.setAutomationEnabled(id: id, enabled: enabled)
            }
        }
    }

    func removeAutomation(id: String, deleteRuns: Bool) async {
        guard let client else {
            await fallback.removeAutomation(id: id, deleteRuns: deleteRuns)
            return
        }
        do {
            try await client.deleteAutomation(id: id, deleteRuns: deleteRuns)
            clearLiveError()
        } catch {
            recordLiveError("Automation delete failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                await fallback.removeAutomation(id: id, deleteRuns: deleteRuns)
            }
        }
    }

    func fetchIntegrations() async -> [SBIntegration] {
        guard let client else { return await fallback.fetchIntegrations() }
        do {
            let records = try await client.listIntegrations()
            clearLiveError()
            return records
        } catch {
            recordLiveError("Could not load integrations: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchIntegrations()
            }
            return []
        }
    }

    func fetchIntegrationDetail(id: String) async -> (SBIntegration, [SBIntegrationRun])? {
        guard let client else { return await fallback.fetchIntegrationDetail(id: id) }
        do {
            let detail = try await client.integrationDetail(id: id)
            clearLiveError()
            return detail
        } catch {
            recordLiveError("Could not load integration detail: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchIntegrationDetail(id: id)
            }
            return nil
        }
    }

    func syncIntegration(id: String) async -> SBCommandRunResult? {
        guard let client else { return await fallback.syncIntegration(id: id) }
        do {
            let result = try await client.syncIntegration(id: id)
            clearLiveError()
            return result
        } catch {
            recordLiveError("Integration sync failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.syncIntegration(id: id)
            }
            return nil
        }
    }

    func testIntegration(id: String) async -> SBCommandRunResult? {
        guard let client else { return await fallback.testIntegration(id: id) }
        do {
            let result = try await client.testIntegration(id: id)
            clearLiveError()
            return result
        } catch {
            recordLiveError("Integration test failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.testIntegration(id: id)
            }
            return nil
        }
    }

    func fetchMemorySnapshot() async -> SBMemorySnapshot {
        guard let client else { return await fallback.fetchMemorySnapshot() }
        do {
            let snapshot = try await client.memorySnapshot()
            clearLiveError()
            return snapshot
        } catch {
            recordLiveError("Could not load memory snapshot: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                return await fallback.fetchMemorySnapshot()
            }
            return .empty
        }
    }

    func forgetMemory(memoryId: String?, sessionId: String?, memoryType: String?, key: String?) async {
        guard let client else {
            await fallback.forgetMemory(memoryId: memoryId, sessionId: sessionId, memoryType: memoryType, key: key)
            return
        }
        do {
            try await client.forgetMemory(memoryId: memoryId, sessionId: sessionId, memoryType: memoryType, key: key)
            clearLiveError()
        } catch {
            recordLiveError("Memory forget failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                await fallback.forgetMemory(memoryId: memoryId, sessionId: sessionId, memoryType: memoryType, key: key)
            }
        }
    }

    func redactMemory(memoryId: String, replacement: String) async {
        guard let client else {
            await fallback.redactMemory(memoryId: memoryId, replacement: replacement)
            return
        }
        do {
            try await client.redactMemory(memoryId: memoryId, replacement: replacement)
            clearLiveError()
        } catch {
            recordLiveError("Memory redact failed: \(error.localizedDescription)")
            if shouldUseMockFallback(for: error) {
                await fallback.redactMemory(memoryId: memoryId, replacement: replacement)
            }
        }
    }

    private func recordLiveError(_ message: String) {
        let trimmed = message.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        lastLiveErrorMessage = trimmed
    }

    private func clearLiveError() {
        lastLiveErrorMessage = nil
    }

    private func updateSchemaHealth(from version: SBServiceVersionInfo) {
        guard let local = SBLocalCLIParity.localSchemaMetadata() else {
            lastSchemaWarningMessage = nil
            return
        }
        lastLocalSchemaMetadata = local

        var warnings: [String] = []
        if let remoteSchema = version.schemaVersion,
           let localSchema = local.schemaVersion,
           remoteSchema != localSchema
        {
            warnings.append("Schema version mismatch local=\(localSchema) daemon=\(remoteSchema).")
        }
        if let remoteRoot = version.rootCommand,
           let localRoot = local.rootCommand,
           remoteRoot != localRoot
        {
            warnings.append("Root command mismatch local=\(localRoot) daemon=\(remoteRoot).")
        }
        if let daemonCount = lastDaemonCommandCount,
           let localCount = local.commandCount,
           daemonCount != localCount
        {
            warnings.append("CLI schema drift detected: local commands=\(localCount), daemon commands=\(daemonCount).")
        }
        lastSchemaWarningMessage = warnings.isEmpty ? nil : warnings.joined(separator: " ")
    }

    private func shouldUseMockFallback(for error: Error) -> Bool {
        if let clientError = error as? SBClientError {
            switch clientError {
            case .transport, .invalidResponse, .invalidURL:
                return true
            case .statusCode(let code, _):
                return [502, 503, 504].contains(code)
            case .decoding:
                return false
            }
        }
        let nsError = error as NSError
        return nsError.domain == NSURLErrorDomain
    }
}

private extension MockStore {
    static func defaultModels(for provider: String) -> [String] {
        switch provider {
        case "openai":
            return ["gpt-5-mini", "gpt-5", "gpt-5-nano", "gpt-4.1-mini", "gpt-4o-mini"]
        case "gemini":
            return ["gemini-2.0-flash", "gemini-2.5-flash", "gemini-2.5-pro"]
        case "anthropic":
            return ["claude-3-7-sonnet-latest", "claude-3-5-sonnet-latest", "claude-3-5-haiku-latest"]
        case "local":
            return ["local-echo"]
        default:
            return []
        }
    }
}

extension FileManager {
    func secondBrainAppSupportDirectory() -> URL {
        let base = urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? URL(fileURLWithPath: NSTemporaryDirectory())
        let folder = base.appendingPathComponent("SecondBrainMac", isDirectory: true)
        try? createDirectory(at: folder, withIntermediateDirectories: true)
        return folder
    }
}

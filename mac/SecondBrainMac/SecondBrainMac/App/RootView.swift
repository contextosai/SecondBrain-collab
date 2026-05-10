import SwiftUI

struct RootView: View {
    @EnvironmentObject var appState: AppState

    @State private var cachedSessions: [SBChatSession] = []
    @State private var cachedAutomations: [SBAutomation] = []
    @State private var cachedIntegrations: [SBIntegration] = []
    @State private var cachedRuns: [SBRun] = []
    @State private var cachedPacks: [SBContextPack] = []
    @State private var cachedApprovals: [SBApproval] = []
    @State private var cachedCommands: [SBCommand] = []

    private var store: SBStore { appState.currentStore }
    private var diagnosticsActions: [SBServiceDiagnosticsAction] {
        SBServiceDiagnosticsAction.derive(from: appState.serviceDiagnostics, availableCommands: cachedCommands)
    }
    private var groupedSidebarSections: [(group: SBSidebarSection.SidebarGroup, sections: [SBSidebarSection])] {
        SBSidebarSection.SidebarGroup.allCases.map { group in
            (group, SBSidebarSection.allCases.filter { $0.group == group })
        }
    }
    private var pendingApprovalsCount: Int {
        cachedApprovals.filter { $0.status == .pending }.count
    }
    private var runningRunsCount: Int {
        cachedRuns.filter { $0.status == .running }.count
    }
    private var operatorPulse: SBOperatorPulseSummary {
        SBOperatorPulseSummary.derive(
            mode: appState.uiMode,
            diagnostics: appState.serviceDiagnostics,
            activeRun: appState.activeRun,
            pendingApprovalCount: pendingApprovalsCount,
            runningRunCount: runningRunsCount,
            daemonControlMessage: appState.daemonControlMessage
        )
    }
    private var hasActiveRun: Bool {
        guard let activeRun = appState.activeRun else { return false }
        return activeRun.status == .running || activeRun.status == .queued
    }
    private var quickActions: [SBCommandCenterAction] {
        SBCommandCenterCatalog.quickActions(lastCommand: appState.lastCommand, hasActiveRun: hasActiveRun)
    }
    private var paletteWorkflows: [SBWorkflowShortcut] {
        SBCommandCenterCatalog.paletteWorkflows(from: cachedCommands)
    }
    private var commandCenterTriage: SBCommandCenterTriageSummary {
        SBCommandCenterTriageSummary.derive(
            operatorPulse: operatorPulse,
            diagnosticsActions: diagnosticsActions,
            pendingApprovalCount: pendingApprovalsCount,
            runningRunCount: runningRunsCount
        )
    }
    private var embeddedServeUIURL: URL? {
        let requestedCommand = appState.commandRunnerPrefilledRawCommand ?? appState.commandRunnerPreselectedPath
        return SBServeUIWorkspace.liveWorkspaceURL(
            uiMode: appState.uiMode,
            baseURLString: appState.daemonURL,
            section: appState.selectedSidebarSection,
            selection: appState.selection,
            contextPackSurface: appState.contextPackSurface,
            command: requestedCommand,
            searchQuery: appState.searchPresentation.requestedQuery
        )
    }

    var body: some View {
        NavigationSplitView {
            List(selection: $appState.selectedSidebarSection) {
                Section {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack(spacing: 12) {
                            Image("BrandLogo")
                                .resizable()
                                .interpolation(.high)
                                .frame(width: 34, height: 34)
                                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                            VStack(alignment: .leading, spacing: 2) {
                                Text("SecondBrain")
                                    .font(.headline)
                                Text("Desktop agent workspace")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }

                        VStack(alignment: .leading, spacing: 8) {
                            Text(appState.workspacePath)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                            HStack(spacing: 6) {
                                badge(text: operatorPulse.modeBadgeText)
                                badge(text: operatorPulse.healthBadgeText)
                            }
                            HStack(spacing: 6) {
                                metricBadge(title: "Approvals", value: pendingApprovalsCount)
                                metricBadge(title: "Runs", value: runningRunsCount)
                            }
                        }
                    }
                    .padding(.vertical, 6)
                }
                .listRowInsets(EdgeInsets(top: 10, leading: 12, bottom: 12, trailing: 12))
                .listRowBackground(Color.accentColor.opacity(0.08))

                ForEach(groupedSidebarSections, id: \.group) { entry in
                    Section(entry.group.rawValue) {
                        ForEach(entry.sections) { section in
                            HStack {
                                Label(section.rawValue, systemImage: section.iconName)
                                Spacer()
                                if section == .approvals {
                                    badge(text: "\(cachedApprovals.filter { $0.status == .pending }.count)")
                                }
                                if section == .runs {
                                    badge(text: "\(cachedRuns.filter { $0.status == .running }.count)")
                                }
                            }
                            .tag(section)
                        }
                    }
                }
            }
            .listStyle(.sidebar)
            .navigationTitle("SecondBrain")
        } detail: {
            VStack(spacing: 14) {
                workspaceCommandStrip
                    .padding(.horizontal)

                if let banner = appState.banner {
                    BannerView(banner: banner) {
                        Task { await refreshWorkspace() }
                    }
                    .padding(.horizontal)
                }

                contentView
                    .id(appState.storeRevision)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            .selectableTextContent()
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) {
                    Button("Command Center") { appState.showCommandPalette = true }
                        .keyboardShortcut("k", modifiers: [.command])
                    Button("Refresh") {
                        Task { await refreshWorkspace() }
                    }
                }
            }
        }
        .background(WindowVisibilityConformer())
        .sheet(isPresented: $appState.showCommandPalette) {
            CommandPaletteSheet(
                actions: quickActions,
                diagnosticsActions: diagnosticsActions,
                commands: cachedCommands,
                workflows: paletteWorkflows,
                triageSummary: commandCenterTriage,
                sessions: cachedSessions,
                automations: cachedAutomations,
                integrations: cachedIntegrations,
                runs: cachedRuns,
                results: appState.recentTaskResults(limit: 12, headsOnly: true),
                packs: cachedPacks,
                onSelect: handlePaletteSelection,
                onOpenResultRecoveryAction: { action, result, version in
                    appState.openTaskResultRecoveryAction(action, resultTitle: result.title, resultVersion: version)
                }
            )
            .environmentObject(appState)
            .frame(minWidth: 760, minHeight: 520)
        }
        .onAppear {
            Task {
                await refreshWorkspace()
            }
        }
        .onChange(of: appState.storeRevision) { _ in
            Task {
                await refreshWorkspace()
            }
        }
        .onChange(of: appState.dataRevision) { _ in
            Task {
                await refreshWorkspace()
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if let activeRun = appState.activeRun, activeRun.status == .running || activeRun.status == .queued {
                RunDrawer(run: activeRun) {
                    appState.cancelActiveRun()
                }
            }
        }
    }

    private var workspaceCommandStrip: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 18) {
                VStack(alignment: .leading, spacing: 6) {
                    Label(appState.selectedSidebarSection.rawValue, systemImage: appState.selectedSidebarSection.iconName)
                        .font(.title3.weight(.semibold))
                    Text(appState.selectedSidebarSection.subtitle)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }

                Spacer(minLength: 12)

                HStack(spacing: 8) {
                    ForEach(Array(quickActions.prefix(3))) { action in
                        if action.kind == .cancelActiveRun {
                            Button(action.title) {
                                Task { await performCommandCenterAction(action) }
                            }
                            .buttonStyle(.borderedProminent)
                        } else {
                            Button(action.title) {
                                Task { await performCommandCenterAction(action) }
                            }
                            .buttonStyle(.bordered)
                        }
                    }

                    if appState.selectedSidebarSection == .contextPacks {
                        if appState.contextPackSurface == .sharedReadOnly {
                            Button("Open Editor") {
                                appState.openContextPackEditor(packId: appState.selection.packId)
                            }
                            .buttonStyle(.bordered)
                        } else if appState.uiMode == .live,
                                  let packID = appState.selection.packId?.trimmingCharacters(in: .whitespacesAndNewlines),
                                  !packID.isEmpty {
                            Button("Inspect in Shared UI") {
                                appState.navigate(to: .contextPack(packID))
                            }
                            .buttonStyle(.bordered)
                        }
                    }

                    Button("Command Center") {
                        appState.showCommandPalette = true
                    }
                    .buttonStyle(.borderedProminent)
                }
            }

            operatorPulsePanel

            HStack(spacing: 8) {
                badge(text: operatorPulse.modeBadgeText)
                badge(text: operatorPulse.healthBadgeText)
                badge(text: operatorPulse.approvalsBadgeText)
                badge(text: operatorPulse.runsBadgeText)
                if let focus = operatorPulse.focusBadgeText, !focus.isEmpty {
                    badge(text: "Focus: \(focus)")
                }
            }

            if operatorPulse.level != .info, !diagnosticsActions.isEmpty {
                HStack(spacing: 8) {
                    Text("Recovery")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ForEach(Array(diagnosticsActions.prefix(2))) { action in
                        Button(action.title) {
                            Task { await appState.performDiagnosticsAction(action) }
                        }
                        .buttonStyle(.bordered)
                    }
                    Button("Switch to MOCK") {
                        appState.setMode(.mock)
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
        .padding(16)
        .background(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .selectableTextContent()
    }

    private var operatorPulsePanel: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: operatorPulseIcon)
                .foregroundStyle(operatorPulseColor)
                .frame(width: 20, height: 20)

            VStack(alignment: .leading, spacing: 4) {
                Text(operatorPulse.title)
                    .font(.subheadline.weight(.semibold))
                Text(operatorPulse.subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if let detail = operatorPulse.detail, !detail.isEmpty {
                    Text(detail)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }
            }

            Spacer(minLength: 0)
        }
        .padding(14)
        .background(operatorPulseColor.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .selectableTextContent()
    }

    @ViewBuilder
    private var contentView: some View {
        if let embeddedServeUIURL {
            EmbeddedServeUIWorkspaceView(url: embeddedServeUIURL, authToken: appState.daemonToken)
        } else {
            nativeContentView
        }
    }

    @ViewBuilder
    private var nativeContentView: some View {
        switch appState.selectedSidebarSection {
        case .home:
            HomeView(store: store)
        case .chat:
            ChatView(store: store, uiMode: appState.uiMode)
        case .search:
            SearchView(store: store)
        case .contextPacks:
            ContextPacksView(store: store)
        case .runs:
            RunsView(store: store)
        case .approvals:
            ApprovalsView(store: store)
        case .operations:
            OperationsView(store: store)
        case .memory:
            MemoryView(store: store)
        case .settings:
            SettingsView()
        case .commandRunner:
            CommandRunnerView(store: store)
        }
    }

    private func badge(text: String) -> some View {
        Text(text)
            .font(.caption2)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Color.secondary.opacity(0.16))
            .clipShape(Capsule())
            .selectableTextContent()
    }

    private func metricBadge(title: String, value: Int) -> some View {
        HStack(spacing: 4) {
            Text(title)
            Text("\(value)")
                .fontWeight(.semibold)
        }
        .font(.caption2)
        .padding(.horizontal, 6)
        .padding(.vertical, 4)
        .background(Color.secondary.opacity(0.12))
        .clipShape(Capsule())
        .selectableTextContent()
    }

    private var operatorPulseColor: Color {
        switch operatorPulse.level {
        case .info:
            return .blue
        case .warning:
            return .orange
        case .error:
            return .red
        }
    }

    private var operatorPulseIcon: String {
        switch operatorPulse.level {
        case .info:
            return operatorPulse.healthBadgeText == "Daemon OK" ? "checkmark.circle" : "info.circle"
        case .warning:
            return "exclamationmark.triangle"
        case .error:
            return "xmark.octagon"
        }
    }

    private func refreshCaches() async {
        cachedSessions = await store.fetchChatSessions()
        cachedAutomations = await store.fetchAutomations()
        cachedIntegrations = await store.fetchIntegrations()
        cachedRuns = await store.fetchRuns()
        cachedPacks = await store.fetchContextPacks()
        cachedApprovals = await store.fetchApprovals()
        cachedCommands = await store.fetchCommands()
    }

    private func refreshWorkspace() async {
        await appState.refreshConnectivity()
        await refreshCaches()
    }

    private func performCommandCenterAction(_ action: SBCommandCenterAction) async {
        switch action.kind {
        case .newChat:
            appState.beginNewChat()
        case .openTerminal:
            appState.openCommandRunner()
        case .runLastCommand:
            guard let command = action.command else { return }
            appState.openCommandRunner(rawCommand: command)
        case .refreshWorkspace:
            await refreshWorkspace()
        case .cancelActiveRun:
            appState.cancelActiveRun()
        }
        appState.showCommandPalette = false
    }

    private func handlePaletteSelection(_ entry: SBPaletteEntry) {
        switch entry.kind {
        case .action(let action):
            Task { await performCommandCenterAction(action) }
        case .diagnosticsAction(let action):
            Task {
                await appState.performDiagnosticsAction(action)
                appState.showCommandPalette = false
            }
        case .section(let section):
            if section == .search {
                appState.openSearch()
            } else {
                appState.navigate(to: .section(section))
            }
        case .command(let command):
            appState.openCommandRunner(path: command.path.joined(separator: " "), rawCommand: nil)
        case .workflow(let workflow):
            appState.openCommandRunner(path: workflow.expectedCommandPath, rawCommand: workflow.command)
        case .session(let session):
            appState.navigate(to: .session(session.id))
        case .automation(let automation):
            appState.navigate(to: .operation(mode: .automations, id: automation.id))
        case .integration(let integration):
            appState.navigate(to: .operation(mode: .integrations, id: integration.id))
        case .run(let run):
            appState.navigate(to: .run(run.id))
        case .result(let result):
            appState.openTaskResult(result)
        case .pack(let pack):
            appState.openContextPackEditor(packId: pack.id)
        }
        appState.showCommandPalette = false
    }
}

private struct CommandPaletteSheet: View {
    let actions: [SBCommandCenterAction]
    let diagnosticsActions: [SBServiceDiagnosticsAction]
    let commands: [SBCommand]
    let workflows: [SBWorkflowShortcut]
    let triageSummary: SBCommandCenterTriageSummary
    let sessions: [SBChatSession]
    let automations: [SBAutomation]
    let integrations: [SBIntegration]
    let runs: [SBRun]
    let results: [SBTaskResultRecord]
    let packs: [SBContextPack]
    let onSelect: (SBPaletteEntry) -> Void
    let onOpenResultRecoveryAction: (SBTaskResultRecoveryAction, SBTaskResultRecord, String) -> Void

    @State private var query = ""
    @State private var selectedEntryId: String?

    private var entries: [SBPaletteEntry] {
        return SBPaletteFilter.entries(
            query: query,
            actions: actions,
            diagnosticsActions: diagnosticsActions,
            sections: SBSidebarSection.allCases,
            commands: commands,
            workflows: workflows,
            sessions: sessions,
            automations: automations,
            integrations: integrations,
            runs: runs,
            results: results,
            packs: packs
        )
    }

    private var selectedEntry: SBPaletteEntry? {
        entries.first(where: { $0.id == selectedEntryId }) ?? entries.first
    }

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Command Center")
                        .font(.title3.weight(.semibold))
                    Text("Triage what matters now, then search actions, recovery, workspaces, and results.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }

                triagePanel

                TextField("Search outcomes, commands, sections, runs, chats, or results", text: $query)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit {
                        openSelectedEntry()
                    }

                HStack(spacing: 8) {
                    paletteMetricBadge(title: "Actions", value: actions.count)
                    paletteMetricBadge(title: "Recovery", value: diagnosticsActions.count)
                    paletteMetricBadge(title: "Results", value: entries.count)
                }

                List(entries, selection: $selectedEntryId) { entry in
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: entry.symbolName)
                            .frame(width: 18, height: 18)
                            .foregroundStyle(.secondary)
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 8) {
                                Text(entry.title)
                                    .font(.body)
                                sectionChip(entry.section.title)
                            }
                            Text(entry.subtitle)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }
                        Spacer(minLength: 8)
                        if let accessoryText = entry.accessoryText, !accessoryText.isEmpty {
                            Text(accessoryText)
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 4)
                                .background(Color.secondary.opacity(0.12))
                                .clipShape(Capsule())
                        }
                    }
                    .padding(.vertical, 4)
                    .tag(Optional(entry.id))
                    .contentShape(Rectangle())
                    .onTapGesture {
                        selectedEntryId = entry.id
                    }
                    .onTapGesture(count: 2) {
                        selectedEntryId = entry.id
                        onSelect(entry)
                    }
                }
                .listStyle(.plain)

                HStack {
                    Text("Return opens the selected result.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("Open") {
                        openSelectedEntry()
                    }
                    .disabled(selectedEntry == nil)
                }
            }
            .padding(18)
            .frame(minWidth: 420, maxWidth: 460, maxHeight: .infinity, alignment: .topLeading)

            Divider()

            paletteInspector
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .selectableTextContent()
        .task {
            selectedEntryId = entries.first?.id
        }
        .onChange(of: query) { _ in
            selectedEntryId = entries.first?.id
        }
        .onChange(of: entries.map(\.id)) { ids in
            guard let current = selectedEntryId else {
                selectedEntryId = ids.first
                return
            }
            if !ids.contains(current) {
                selectedEntryId = ids.first
            }
        }
    }

    private func openSelectedEntry() {
        guard let entry = selectedEntry else { return }
        onSelect(entry)
    }

    private var triagePanel: some View {
        HStack(alignment: .top, spacing: 10) {
            triageColumn(title: "Do Now", headline: triageSummary.doNowTitle, detail: triageSummary.doNowDetail)
            triageColumn(title: "Clarify", headline: triageSummary.clarifyTitle, detail: triageSummary.clarifyDetail)
            triageColumn(title: "Can Wait", headline: triageSummary.canWaitTitle, detail: triageSummary.canWaitDetail)
        }
    }

    private var paletteInspector: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if let entry = selectedEntry {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 10) {
                            Image(systemName: entry.symbolName)
                                .font(.title3)
                                .foregroundStyle(.secondary)
                            VStack(alignment: .leading, spacing: 4) {
                                Text(entry.title)
                                    .font(.title3.weight(.semibold))
                                Text(entry.section.title)
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(.secondary)
                            }
                        }
                        Text(entry.subtitle)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }

                    palettePanel {
                        switch entry.kind {
                        case .action(let action):
                            detailLine(label: "Action", value: action.kind.rawValue)
                            if let hint = action.keyboardHint {
                                detailLine(label: "Shortcut", value: hint)
                            }
                            if let command = action.command {
                                detailCode(command)
                            }
                        case .diagnosticsAction(let action):
                            detailLine(label: "Recovery", value: diagnosticsKindLabel(action))
                            if let expectedPath = action.expectedPath {
                                detailLine(label: "Path", value: expectedPath)
                            }
                            if let rawCommand = action.rawCommand {
                                detailCode(rawCommand)
                            }
                        case .section(let section):
                            detailLine(label: "Group", value: section.group.rawValue)
                            detailLine(label: "Shortcut", value: section.shortcutHint)
                        case .workflow(let workflow):
                            detailLine(label: "Kind", value: workflow.kind.rawValue.capitalized)
                            detailLine(label: "Surface", value: workflow.preferredSection.rawValue)
                            detailLine(label: "Risk", value: workflow.approvalRisk.rawValue)
                            detailCode(workflow.command)
                        case .command(let command):
                            detailLine(label: "Risk", value: command.riskLevel.rawValue)
                            detailLine(label: "Flags", value: "\(command.flags.count)")
                            detailCode(command.path.joined(separator: " "))
                        case .session(let session):
                            detailLine(label: "Model", value: session.modelName)
                            detailLine(label: "Updated", value: session.updatedAt.formatted(date: .abbreviated, time: .shortened))
                            if !session.tags.isEmpty {
                                detailLine(label: "Tags", value: session.tags.joined(separator: ", "))
                            }
                        case .automation(let automation):
                            detailLine(label: "Status", value: automation.isEnabled ? "Active" : "Paused")
                            detailLine(label: "Schedule", value: automation.scheduleText)
                            if let source = automation.source, !source.isEmpty {
                                detailLine(label: "Source", value: source)
                            }
                            detailCode(automation.commandTitle)
                        case .integration(let integration):
                            detailLine(label: "Status", value: integration.status.capitalized)
                            detailLine(label: "Type", value: integration.integrationType)
                            detailLine(label: "Source", value: integration.source)
                            if let latestRunStatus = integration.latestRunStatus, !latestRunStatus.isEmpty {
                                detailLine(label: "Latest Run", value: latestRunStatus.capitalized)
                            }
                        case .run(let run):
                            detailLine(label: "Status", value: run.status.rawValue.capitalized)
                            detailLine(label: "Trigger", value: run.trigger.capitalized)
                            detailLine(label: "Started", value: run.startedAt.formatted(date: .abbreviated, time: .shortened))
                        case .result(let result):
                            let packageSummary = resultPackageSummary(for: result)
                            detailLine(label: "Delivered", value: result.deliveredAt.formatted(date: .abbreviated, time: .shortened))
                            detailLine(label: "Version", value: packageSummary.versionLabel)
                            detailLine(label: "Trace", value: packageSummary.traceLabel)
                            if let triggerLabel = result.triggerLabel, !triggerLabel.isEmpty {
                                detailLine(label: "Trigger", value: triggerLabel.capitalized)
                            }
                            if let sourceKindLabel = packageSummary.sourceKindLabel {
                                detailLine(label: "Source Kind", value: sourceKindLabel)
                            }
                            if let commitMessage = result.commitMessage, !commitMessage.isEmpty {
                                detailLine(label: "Commit", value: commitMessage)
                            }
                            detailLine(label: "Changed Files", value: "\(packageSummary.changedFileCount)")
                            detailLine(label: "Artifacts", value: "\(packageSummary.artifactCount)")
                            ForEach(packageSummary.assets) { asset in
                                if let path = asset.path, !path.isEmpty {
                                    detailLine(label: asset.title, value: path)
                                }
                            }
                        case .pack(let pack):
                            detailLine(label: "Items", value: "\(pack.items.count)")
                            detailLine(label: "Updated", value: pack.updatedAt.formatted(date: .abbreviated, time: .shortened))
                            if let tokenEstimate = pack.tokenEstimate {
                                detailLine(label: "Tokens", value: "\(tokenEstimate)")
                            }
                        }
                    }

                    HStack {
                        Button("Open") {
                            openSelectedEntry()
                        }
                        .buttonStyle(.borderedProminent)
                        if case .result(let result) = entry.kind {
                            let packageSummary = resultPackageSummary(for: result)
                            let recoveryActions = SBTaskResultRecoveryAction.derive(for: result, availableCommands: commands)
                            ForEach(packageSummary.assets.filter { $0.kind != .artifactDirectory }) { asset in
                                if asset.previewText != nil {
                                    Button(SBTaskResultPackageActions.quickCopyTitle(for: asset)) {
                                        SBTaskResultPackageActions.copyPreview(asset)
                                    }
                                    .buttonStyle(.bordered)
                                }

                                Button(SBTaskResultPackageActions.openButtonTitle(for: asset)) {
                                    SBTaskResultPackageActions.open(asset)
                                }
                                .buttonStyle(.bordered)
                                .disabled(!SBTaskResultPackageActions.exists(asset))
                            }

                            ForEach(recoveryActions) { action in
                                Button(action.title) {
                                    onOpenResultRecoveryAction(action, result, packageSummary.versionLabel)
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                        Spacer()
                    }
                } else {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("No Result Selected")
                            .font(.title3.weight(.semibold))
                        Text("Search the workspace command center to launch navigation, recovery, and execution flows.")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .padding(18)
        }
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private func paletteMetricBadge(title: String, value: Int) -> some View {
        HStack(spacing: 4) {
            Text(title)
            Text("\(value)")
                .fontWeight(.semibold)
        }
        .font(.caption)
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(Color.secondary.opacity(0.12))
        .clipShape(Capsule())
    }

    private func sectionChip(_ text: String) -> some View {
        Text(text)
            .font(.caption2.weight(.semibold))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 6)
            .padding(.vertical, 3)
            .background(Color.secondary.opacity(0.12))
            .clipShape(Capsule())
    }

    private func palettePanel<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
    }

    private func triageColumn(title: String, headline: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(headline)
                .font(.subheadline.weight(.semibold))
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
    }

    private func detailLine(label: String, value: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
                .frame(width: 64, alignment: .leading)
            Text(value)
                .font(.caption)
                .textSelection(.enabled)
        }
    }

    private func detailCode(_ command: String) -> some View {
        Text(command)
            .font(.system(.caption, design: .monospaced))
            .textSelection(.enabled)
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color(nsColor: .windowBackgroundColor))
            )
    }

    private func resultPackageSummary(for result: SBTaskResultRecord) -> SBTaskResultPackageSummary {
        let lineageSummary = SBTaskResultLineageSummary.derive(
            from: results.filter { $0.lineageId == result.lineageId },
            selectedResultId: result.resultId
        )
        return SBTaskResultPackageSummary.derive(
            record: result,
            lineageSummary: lineageSummary,
            brief: SBTaskResultBrief.derive(record: result, lineageSummary: lineageSummary),
            manifest: SBTaskResultArtifactManifest.derive(record: result, lineageSummary: lineageSummary),
            lineageManifest: SBTaskResultLineageArtifactManifest.derive(
                lineage: results.filter { $0.lineageId == result.lineageId },
                selectedResultId: result.resultId
            )
        )
    }

    private func diagnosticsKindLabel(_ action: SBServiceDiagnosticsAction) -> String {
        switch action.kind {
        case .openSettings:
            return "Open Settings"
        case .checkDaemon:
            return "Check Daemon"
        case .startDaemon:
            return "Start Daemon"
        case .openCommand:
            return "Open Command"
        }
    }
}

struct RootView_Previews: PreviewProvider {
    static var previews: some View {
        RootView()
            .environmentObject(AppState())
            .frame(width: 1280, height: 800)
    }
}

import SwiftUI
#if os(macOS)
import AppKit
#endif

private struct SBCommandPresetRecord: Codable, Identifiable, Hashable {
    let id: String
    var name: String
    var command: String
    var tags: [String]
    var createdAt: Date
}

struct CommandRunnerView: View {
    enum RunnerTab: String, CaseIterable {
        case structured = "Compose"
        case raw = "Shell"
    }

    enum RunnerRailSection: String, CaseIterable, Identifiable {
        case start = "Start"
        case library = "Library"
        case recovery = "Recovery"

        var id: String { rawValue }
    }

    let store: SBStore
    @EnvironmentObject var appState: AppState

    @State private var presets: [SBCommandPresetRecord] = []
    @State private var showingSavePresetSheet = false
    @State private var presetName = ""
    @State private var presetTagsText = ""
    @State private var commands: [SBCommand] = []
    @State private var query: String = ""
    @State private var selectedCommandId: String?
    @State private var tab: RunnerTab = .structured
    @State private var rawCommand: String = "sb doctor --help"
    @State private var output: String = ""
    @State private var running = false
    @State private var flagValues: [String: String] = [:]
    @State private var viewError: String?
    @State private var runTask: Task<Void, Never>?
    @State private var pendingApprovalRequestId: String?
    @State private var pendingApprovalCommand: String?
    @State private var pendingApprovalEffect: String?
    @State private var approvalActionInFlight = false
    @State private var availableWorkflows: [SBWorkflowShortcut] = []
    @State private var railSection: RunnerRailSection = .start

    private var capabilityFilters: [(title: String, query: String?)] {
        var filters: [(String, String?)] = [("All", nil)]
        for prefix in discoveredCapabilityPrefixes {
            filters.append((SBCommandCatalog.capabilityLabel(for: prefix), "sb \(prefix)"))
        }
        return filters
    }

    private var discoveredCapabilityPrefixes: [String] {
        SBCommandCatalog.discoverCapabilityPrefixes(from: commands, limit: 14)
    }

    private var filteredCommands: [SBCommand] {
        guard !query.isEmpty else { return commands }
        return commands.filter {
            $0.path.joined(separator: " ").localizedCaseInsensitiveContains(query)
                || $0.description.localizedCaseInsensitiveContains(query)
        }
    }

    private var selectedCommand: SBCommand? {
        filteredCommands.first(where: { $0.id == selectedCommandId }) ?? commands.first(where: { $0.id == selectedCommandId })
    }

    private var structuredValidationIssues: [String] {
        guard tab == .structured, let selectedCommand else { return [] }
        return validateStructuredInput(command: selectedCommand)
    }

    private var canRun: Bool {
        if running { return false }
        if tab == .structured { return structuredValidationIssues.isEmpty }
        return !rawCommand.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var diagnosticsSummary: SBServiceDiagnosticsSummary {
        SBServiceDiagnosticsSummary.derive(mode: appState.uiMode, diagnostics: appState.serviceDiagnostics)
    }

    private var executionContextTitle: String {
        appState.commandRunnerOriginTitle ?? diagnosticsSummary.title
    }

    private var executionContextSubtitle: String {
        appState.commandRunnerOriginSubtitle ?? diagnosticsSummary.subtitle
    }

    private var diagnosticsActions: [SBServiceDiagnosticsAction] {
        appState.serviceDiagnosticsActions.filter { action in
            action.rawCommand != rawCommand.trimmingCharacters(in: .whitespacesAndNewlines)
        }
    }

    private var diagnosticsColor: Color {
        switch diagnosticsSummary.tone {
        case .info:
            return .blue
        case .warning:
            return .orange
        case .success:
            return .green
        }
    }

    private var commandDraft: String {
        if tab == .structured, let selectedCommand {
            return buildStructuredCommand(selectedCommand)
        }
        return rawCommand.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var selectedCommandArgumentCount: Int {
        selectedCommand?.flags.filter(\.isPositional).count ?? 0
    }

    private var selectedCommandOptionCount: Int {
        selectedCommand?.flags.filter { !$0.isPositional }.count ?? 0
    }

    private var recentPresets: [SBCommandPresetRecord] {
        Array(presets.prefix(6))
    }

    private var workspaceGuide: SBTerminalWorkspaceGuide {
        SBTerminalWorkspaceGuide.derive(
            diagnosticsSummary: diagnosticsSummary,
            pendingApprovalRequestId: pendingApprovalRequestId,
            isRunning: running,
            workflowCount: availableWorkflows.count,
            presetCount: presets.count
        )
    }

    var body: some View {
        VStack(spacing: 0) {
            terminalHeader

            HSplitView {
                libraryPane
                    .frame(minWidth: 320, maxWidth: 360)

                composerPane
                    .frame(minWidth: 480, maxWidth: .infinity)

                consolePane
                    .frame(minWidth: 340, maxWidth: 420)
            }
        }
        .selectableTextContent()
        .task { await load() }
        .onChange(of: appState.commandRunnerPreselectedPath) { newValue in
            guard let newValue else { return }
            applyPreselectedPath(newValue)
        }
        .onChange(of: appState.commandRunnerPrefilledRawCommand) { newValue in
            guard let newValue else { return }
            applyPrefilledRawCommand(newValue)
            appState.commandRunnerPrefilledRawCommand = nil
        }
        .onChange(of: selectedCommandId) { _ in
            guard let selectedCommand else { return }
            flagValues = [:]
            seedDefaultFlags(for: selectedCommand)
            if tab == .structured {
                rawCommand = buildStructuredCommand(selectedCommand)
            }
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await load() }
        }
        .onDisappear {
            cancelRun()
        }
        .sheet(isPresented: $showingSavePresetSheet) {
            VStack(alignment: .leading, spacing: 12) {
                Text("Save Preset")
                    .font(.headline)
                TextField("Preset name", text: $presetName)
                TextField("Tags (comma-separated)", text: $presetTagsText)
                HStack {
                    Spacer()
                    Button("Cancel") { showingSavePresetSheet = false }
                    Button("Save") {
                        savePreset()
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(presetName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .padding()
            .frame(width: 480)
        }
    }

    private var terminalHeader: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 14) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Terminal Workspace")
                        .font(.system(size: 28, weight: .bold, design: .rounded))
                    Text(workspaceGuide.startTitle)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        TagChip(text: appState.uiMode == .live ? "LIVE" : "MOCK")
                        TagChip(text: "Commands: \(commands.count)")
                        TagChip(text: running ? "Running" : "Idle")
                        if let pendingApprovalRequestId, !pendingApprovalRequestId.isEmpty {
                            TagChip(text: "Approval Pending")
                        }
                    }
                }

                Spacer()

                VStack(alignment: .trailing, spacing: 8) {
                    HStack(spacing: 8) {
                        Button("Save Preset") {
                            presetName = selectedCommand?.title ?? "Command Preset"
                            presetTagsText = ""
                            showingSavePresetSheet = true
                        }
                        .disabled(commandDraft.isEmpty)

                        Button(running ? "Running…" : "Run") {
                            Task { await run() }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(!canRun)
                        .keyboardShortcut("r", modifiers: [.command])

                        Button("Cancel") {
                            cancelRun()
                        }
                        .buttonStyle(.bordered)
                        .disabled(!running)
                        .keyboardShortcut(".", modifiers: [.command])
                    }

                    if let lastCommand = appState.lastCommand, !lastCommand.isEmpty {
                        Text(lastCommand)
                            .font(.system(.caption, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }
            }

            HStack(spacing: 12) {
                Picker("Mode", selection: $tab) {
                    ForEach(RunnerTab.allCases, id: \.self) { mode in
                        Text(mode.rawValue).tag(mode)
                    }
                }
                .frame(width: 220)
                Text(workspaceGuide.startDetail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(18)
        .background(
            LinearGradient(
                colors: [
                    Color.accentColor.opacity(0.16),
                    Color.blue.opacity(0.10),
                    Color.secondary.opacity(0.06),
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
        )
    }

    private var libraryPane: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                SectionHeader(title: "Navigator", subtitle: railSectionSubtitle)
                Picker("Navigator", selection: $railSection) {
                    ForEach(RunnerRailSection.allCases) { section in
                        Text(section.rawValue).tag(section)
                    }
                }
                .pickerStyle(.segmented)
            }
            .padding(16)

            Divider()

            Group {
                switch railSection {
                case .start:
                    startRail
                case .library:
                    commandLibraryRail
                case .recovery:
                    recoveryRail
                }
            }
        }
        .background(Color.secondary.opacity(0.03))
    }

    private var composerPane: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if let selectedCommand {
                    commandMetadataCard(selectedCommand)

                    VStack(alignment: .leading, spacing: 12) {
                        if tab == .structured {
                            structuredForm(for: selectedCommand)
                        } else {
                            rawMode
                        }
                    }
                    .padding(16)
                    .background(Color.secondary.opacity(0.06))
                    .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))

                    if !structuredValidationIssues.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("Validation")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(.secondary)
                            ForEach(structuredValidationIssues, id: \.self) { issue in
                                Text(issue)
                                    .font(.caption)
                                    .foregroundStyle(.red)
                            }
                        }
                        .padding(12)
                        .background(Color.red.opacity(0.08))
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }

                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("Command Draft")
                                .font(.subheadline.weight(.semibold))
                            Spacer()
                            Button("Copy Draft") {
                                SBClipboard.copy(commandDraft.trimmingCharacters(in: .whitespacesAndNewlines))
                            }
                            .buttonStyle(.bordered)
                        }
                        ScrollView(.horizontal, showsIndicators: false) {
                            Text(commandDraft.isEmpty ? "Compose a command to preview it here." : "$ \(commandDraft)")
                                .font(.system(.body, design: .monospaced))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                        }
                    }
                    .padding(16)
                        .background(Color.secondary.opacity(0.06))
                        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
                } else {
                    commandStartCard
                        .frame(minHeight: 480)
                }
            }
            .padding(18)
        }
    }

    private var consolePane: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                SectionHeader(title: "Run Output", subtitle: running ? "Streaming output" : workspaceGuide.outputDetail)
                Spacer()
                Button("Copy Output") {
                    SBClipboard.copy(output.trimmingCharacters(in: .whitespacesAndNewlines))
                }
                .disabled(output.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                Button("Clear") {
                    output = ""
                }
                .disabled(output.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .padding([.horizontal, .top], 16)

            VStack(alignment: .leading, spacing: 10) {
                statusMetric(title: "Runtime", value: running ? "Running" : "Idle")
                statusMetric(title: "Draft", value: commandDraft.isEmpty ? "No command drafted" : commandDraft)
                if let requestId = pendingApprovalRequestId, !requestId.isEmpty {
                    statusMetric(title: "Approval Request", value: requestId)
                }
            }
            .padding(.horizontal, 16)

            if let viewError, !viewError.isEmpty {
                BannerView(
                    banner: SBConnectivityBanner(level: .error, message: viewError),
                    retryAction: nil
                )
                .padding(.horizontal, 16)
            }

            if let pendingApprovalRequestId {
                pendingApprovalCard(requestId: pendingApprovalRequestId)
                    .padding(.horizontal, 16)
            }

            Group {
                if output.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    EmptyStateView(
                        icon: "terminal",
                        title: "No command output yet",
                        subtitle: workspaceGuide.outputDetail
                    )
                } else {
                    ScrollView([.vertical, .horizontal]) {
                        Text(output)
                            .font(.system(.body, design: .monospaced))
                            .fixedSize(horizontal: true, vertical: false)
                            .frame(maxWidth: .infinity, alignment: .topLeading)
                            .textSelection(.enabled)
                            .padding(16)
                    }
                    .scrollIndicators(.visible, axes: [.vertical, .horizontal])
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.black.opacity(0.90))
            .foregroundStyle(Color.green.opacity(0.95))
            .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
            .padding(16)
        }
        .background(Color.secondary.opacity(0.02))
    }

    private var startRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                runnerGuideCard(title: "Start Here", detail: workspaceGuide.startDetail)

                if !recentPresets.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Recent Presets")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        ForEach(recentPresets) { preset in
                            presetRow(preset)
                        }
                    }
                }

                if capabilityFilters.count > 1 {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Capabilities")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(capabilityFilters, id: \.title) { filter in
                                    Button(filter.title) {
                                        query = filter.query ?? ""
                                        railSection = .library
                                    }
                                    .buttonStyle(.bordered)
                                }
                            }
                        }
                    }
                }

                if !availableWorkflows.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Suggested Workflows")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        ForEach(availableWorkflows.prefix(6)) { workflow in
                            workflowCard(workflow)
                        }
                    }
                }
            }
            .padding(16)
        }
    }

    private var commandLibraryRail: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                TextField("Search commands or descriptions", text: $query)
                    .textFieldStyle(.roundedBorder)
                Text(workspaceGuide.libraryDetail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            .padding(16)

            Divider()

            List(selection: $selectedCommandId) {
                ForEach(filteredCommands) { command in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text(command.path.joined(separator: " "))
                                .font(.system(.body, design: .monospaced))
                                .lineLimit(1)
                            Spacer()
                            if command.riskLevel != .readOnly {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .font(.caption2)
                                    .foregroundStyle(.orange)
                            }
                        }
                        Text(command.description)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                    .padding(.vertical, 4)
                    .tag(Optional(command.id))
                }
            }
            .listStyle(.plain)
        }
    }

    private var recoveryRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                runnerGuideCard(title: workspaceGuide.recoveryTitle, detail: workspaceGuide.recoveryDetail)
                executionContextCard
                if let pendingApprovalRequestId {
                    pendingApprovalCard(requestId: pendingApprovalRequestId)
                }
            }
            .padding(16)
        }
    }

    private var executionContextCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Execution Context")
                .font(.subheadline.weight(.semibold))
            Text(executionContextTitle)
                .font(.headline)
            Text(executionContextSubtitle)
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                TagChip(text: "Mode: \(appState.serviceDiagnostics.modeLabel)")
                TagChip(text: "Schema: \(appState.serviceDiagnostics.schemaSource)")
                TagChip(text: appState.serviceDiagnostics.daemonReachable ? "Daemon Reachable" : "Daemon Unreachable")
            }
            if let detail = diagnosticsSummary.detail, !detail.isEmpty {
                Text(detail)
                    .font(.caption)
                    .foregroundStyle(diagnosticsColor)
            }
            if !diagnosticsActions.isEmpty {
                HStack(spacing: 8) {
                    ForEach(Array(diagnosticsActions.prefix(2))) { action in
                        Button(action.title) {
                            Task { await appState.performDiagnosticsAction(action) }
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }
        }
        .padding(16)
        .background(diagnosticsColor.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
    }

    private func commandMetadataCard(_ command: SBCommand) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(command.path.joined(separator: " "))
                        .font(.title3.weight(.semibold))
                    Text(command.description)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                StatusBadge(
                    text: command.riskLevel == .readOnly ? "Read Only" : "Approval Aware",
                    tint: command.riskLevel == .readOnly ? .green : .orange
                )
            }

            HStack(spacing: 10) {
                statChip(title: "Args", value: selectedCommandArgumentCount)
                statChip(title: "Flags", value: selectedCommandOptionCount)
                statChip(title: "Presets", value: presets.count)
            }

            HStack(spacing: 8) {
                Button("Copy Path") {
                    SBClipboard.copy(command.path.joined(separator: " "))
                }
                .buttonStyle(.bordered)

                Button("Use In Shell") {
                    tab = .raw
                    rawCommand = command.path.joined(separator: " ")
                }
                .buttonStyle(.bordered)
            }
        }
        .padding(16)
        .background(Color.secondary.opacity(0.06))
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
    }

    private func pendingApprovalCard(requestId: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Execution Paused")
                .font(.subheadline.weight(.semibold))
            Text("Approval is required before the queued command can continue.")
                .font(.caption)
                .foregroundStyle(.secondary)
            Text(requestId)
                .font(.system(.caption, design: .monospaced))
            if let pendingApprovalCommand, !pendingApprovalCommand.isEmpty {
                Text(pendingApprovalCommand)
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            if let pendingApprovalEffect, !pendingApprovalEffect.isEmpty {
                Text("Effect: \(pendingApprovalEffect)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            HStack {
                Button("Open Approval") {
                    appState.navigate(to: .approval(requestId))
                }
                .buttonStyle(.borderedProminent)
                Button("Approve") {
                    Task { await approvePendingApproval(runAfterApprove: false) }
                }
                .buttonStyle(.bordered)
                .disabled(approvalActionInFlight || running)
                Button("Approve & Re-run") {
                    Task { await approvePendingApproval(runAfterApprove: true) }
                }
                .buttonStyle(.bordered)
                .disabled(approvalActionInFlight || running)
            }
        }
        .padding(12)
        .background(Color.orange.opacity(0.12))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    @ViewBuilder
    private func structuredForm(for command: SBCommand) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            let positionalArgs = command.flags.filter(\.isPositional)
            let optionFlags = command.flags.filter { !$0.isPositional }

            if positionalArgs.isEmpty && optionFlags.isEmpty {
                Text("No arguments or flags for this command.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            if !positionalArgs.isEmpty {
                Text("Arguments")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                ForEach(positionalArgs) { flag in
                    flagRow(for: flag)
                }
            }

            if !optionFlags.isEmpty {
                Text("Options")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                ForEach(optionFlags) { flag in
                    flagRow(for: flag)
                }
            }
        }
    }

    @ViewBuilder
    private func flagRow(for flag: SBFlag) -> some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 2) {
                Text(labelText(for: flag))
                    .font(.caption.weight(.semibold))
                Text(flag.help)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            .frame(width: 240, alignment: .leading)

            switch flag.type {
            case .bool:
                Toggle("", isOn: Binding(
                    get: { boolValue(for: flag) },
                    set: { flagValues[flagStorageKey(for: flag)] = $0 ? "true" : "false" }
                ))
                .labelsHidden()
            case .enumeration:
                Picker("", selection: Binding(
                    get: { flagValues[flagStorageKey(for: flag)] ?? flag.enumValues?.first ?? "" },
                    set: { flagValues[flagStorageKey(for: flag)] = $0 }
                )) {
                    ForEach(flag.enumValues ?? [], id: \.self) { choice in
                        Text(choice).tag(choice)
                    }
                }
                .pickerStyle(.menu)
                .frame(maxWidth: .infinity, alignment: .leading)
            default:
                TextField(flag.help, text: Binding(
                    get: { flagValues[flagStorageKey(for: flag)] ?? flag.defaultValue ?? "" },
                    set: { flagValues[flagStorageKey(for: flag)] = $0 }
                ), axis: .vertical)
                .textFieldStyle(.roundedBorder)
                .help(flag.allowsMultiple == true ? "Repeatable option. Separate values with commas or new lines." : flag.help)
            }
        }
    }

    private var rawMode: some View {
        TextEditor(text: $rawCommand)
            .font(.system(.body, design: .monospaced))
            .frame(minHeight: 180)
            .padding(8)
            .background(Color.secondary.opacity(0.06))
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func workflowCard(_ workflow: SBWorkflowShortcut) -> some View {
        Button {
            applyPrefilledRawCommand(workflow.command)
            if let command = commands.first(where: { $0.path.joined(separator: " ") == workflow.expectedCommandPath }) {
                selectedCommandId = command.id
            }
            appState.rememberLastCommand(workflow.command)
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(workflow.title)
                        .font(.caption.weight(.semibold))
                        .lineLimit(1)
                    Spacer()
                    StatusBadge(
                        text: workflow.approvalRisk == .readOnly ? "Safe" : "Review",
                        tint: workflow.approvalRisk == .readOnly ? .green : .orange
                    )
                }
                Text(workflow.subtitle)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                Text(workflow.command)
                    .font(.system(.caption2, design: .monospaced))
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.secondary.opacity(0.08))
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
        .buttonStyle(.plain)
        .help(workflow.command)
    }

    private var commandStartCard: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 8) {
                Text("Start from a workflow, preset, or command")
                    .font(.title3.weight(.semibold))
                Text("Use `Start` for suggested workflows and presets, `Library` for exact CLI control, and `Recovery` for diagnostics or approvals.")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: 560, alignment: .leading)
            }

            HStack(spacing: 8) {
                Button("Open Start") { railSection = .start }
                    .buttonStyle(.borderedProminent)
                Button("Browse Library") { railSection = .library }
                    .buttonStyle(.bordered)
                Button("Open Recovery") { railSection = .recovery }
                    .buttonStyle(.bordered)
            }

            if !availableWorkflows.isEmpty {
                Text("Suggested workflows")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)

                VStack(alignment: .leading, spacing: 8) {
                    ForEach(availableWorkflows.prefix(3)) { workflow in
                        workflowCard(workflow)
                    }
                }
            }
        }
        .padding(20)
        .background(Color.secondary.opacity(0.06))
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
    }

    private func presetRow(_ preset: SBCommandPresetRecord) -> some View {
        HStack(spacing: 8) {
            Button {
                applyPreset(preset)
            } label: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(preset.name)
                        .font(.subheadline.weight(.medium))
                        .lineLimit(1)
                    Text(preset.command)
                        .font(.system(.caption2, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .buttonStyle(.plain)

            Button {
                deletePreset(preset.id)
            } label: {
                Image(systemName: "trash")
            }
            .buttonStyle(.borderless)
            .foregroundStyle(.secondary)
        }
        .padding(10)
        .background(Color.secondary.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func runnerGuideCard(title: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(.subheadline.weight(.semibold))
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.secondary.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func statusMetric(title: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.caption)
                .lineLimit(2)
                .textSelection(.enabled)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var railSectionSubtitle: String {
        switch railSection {
        case .start:
            return "Suggested starts, presets, and workflow shortcuts"
        case .library:
            return "\(filteredCommands.count) matching commands"
        case .recovery:
            return "Diagnostics, approvals, and execution recovery"
        }
    }

    private func statChip(title: String, value: Int) -> some View {
        HStack(spacing: 4) {
            Text(title)
            Text("\(value)")
                .fontWeight(.semibold)
        }
        .font(.caption)
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .background(Color.secondary.opacity(0.12))
        .clipShape(Capsule())
    }

    private func load() async {
        loadPresets()
        commands = await store.fetchCommands()
        availableWorkflows = SBCommandCatalog.availableWorkflows(from: commands)
        viewError = store.latestLiveErrorMessage()
        if selectedCommandId == nil {
            selectedCommandId = commands.first?.id
            rawCommand = commands.first?.path.joined(separator: " ") ?? rawCommand
            if let first = commands.first {
                seedDefaultFlags(for: first)
            }
        }
        if let preselected = appState.commandRunnerPreselectedPath {
            applyPreselectedPath(preselected)
        }
        if let prefilled = appState.commandRunnerPrefilledRawCommand {
            applyPrefilledRawCommand(prefilled)
            appState.commandRunnerPrefilledRawCommand = nil
        }
    }

    private func buildStructuredCommand(_ command: SBCommand) -> String {
        var parts = command.path
        let positional = command.flags.filter(\.isPositional)
        let options = command.flags.filter { !$0.isPositional }

        for argument in positional {
            let rawValue = (flagValues[flagStorageKey(for: argument)] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !rawValue.isEmpty {
                parts.append(shellQuote(rawValue))
            }
        }

        for flag in options {
            let token = flag.cliToken ?? flag.name
            let value = (flagValues[flagStorageKey(for: flag)] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            switch flag.type {
            case .bool:
                if boolString(value) == "true" {
                    parts.append(token)
                }
            default:
                let values = structuredValues(for: flag, rawValue: value)
                guard !values.isEmpty else { continue }
                for item in values {
                    parts.append(token)
                    parts.append(shellQuote(item))
                }
            }
        }
        return parts.joined(separator: " ")
    }

    private func seedDefaultFlags(for command: SBCommand) {
        for flag in command.flags where flagValues[flagStorageKey(for: flag)] == nil {
            if let defaultValue = flag.defaultValue {
                flagValues[flagStorageKey(for: flag)] = defaultValue
            } else if flag.type == .enumeration, let first = flag.enumValues?.first {
                flagValues[flagStorageKey(for: flag)] = first
            }
        }
    }

    private func validateStructuredInput(command: SBCommand) -> [String] {
        var issues: [String] = []
        for flag in command.flags {
            let value = (flagValues[flagStorageKey(for: flag)] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let label = flag.isPositional ? "argument \(flag.name)" : flag.name
            if flag.required == true && flag.type != .bool && value.isEmpty {
                issues.append("Required value missing for \(label)")
            }
            let values = structuredValues(for: flag, rawValue: value)
            for entry in values {
                if flag.type == .int && Int(entry) == nil {
                    issues.append("Invalid integer value for \(label): \(entry)")
                }
                if flag.type == .enumeration, let enumValues = flag.enumValues, !enumValues.contains(entry) {
                    issues.append("Invalid value for \(label). Allowed: \(enumValues.joined(separator: ", "))")
                }
            }
        }
        return issues
    }

    private func run() async {
        guard !running else { return }
        running = true
        output = ""
        pendingApprovalRequestId = nil
        pendingApprovalCommand = nil
        pendingApprovalEffect = nil
        let commandToRun: String
        if tab == .structured, let selectedCommand {
            commandToRun = buildStructuredCommand(selectedCommand)
            rawCommand = commandToRun
        } else {
            commandToRun = rawCommand
        }

        let startedAt = Date()
        appState.rememberLastCommand(commandToRun)
        appState.activeRun = SBRun(
            id: "ui_run_\(UUID().uuidString.prefix(8))",
            title: commandToRun,
            status: .running,
            startedAt: startedAt,
            durationMs: nil,
            costUsd: nil,
            trigger: "command_runner"
        )

        let streamTask = Task { [commandToRun, startedAt] in
            var streamExitCode: Int?
            await MainActor.run {
                output.append("$ \(commandToRun)\n")
                output.append("---\n")
            }

            for await line in store.runCommandStream(command: commandToRun) {
                if Task.isCancelled { break }
                await MainActor.run {
                    output.append(line)
                    if !line.hasSuffix("\n") {
                        output.append("\n")
                    }
                    if let approval = parseApprovalEvent(from: line) {
                        pendingApprovalRequestId = approval.requestId
                        if let command = approval.command {
                            pendingApprovalCommand = command
                        } else if pendingApprovalCommand == nil {
                            pendingApprovalCommand = commandToRun
                        }
                        if let effect = approval.effect {
                            pendingApprovalEffect = effect
                        }
                        appState.approvalRecoveryContext = SBApprovalRecoveryContext(
                            requestId: approval.requestId,
                            title: executionContextTitle,
                            subtitle: executionContextSubtitle,
                            command: pendingApprovalCommand ?? commandToRun
                        )
                        appState.selection.approvalId = approval.requestId
                    } else if let requestId = extractApprovalRequestId(from: line) {
                        pendingApprovalRequestId = requestId
                        if pendingApprovalCommand == nil {
                            pendingApprovalCommand = commandToRun
                        }
                        appState.approvalRecoveryContext = SBApprovalRecoveryContext(
                            requestId: requestId,
                            title: executionContextTitle,
                            subtitle: executionContextSubtitle,
                            command: pendingApprovalCommand ?? commandToRun
                        )
                        appState.selection.approvalId = requestId
                    }
                }
                if let parsedExitCode = parseStreamExitCode(from: line) {
                    streamExitCode = parsedExitCode
                }
            }

            await MainActor.run {
                viewError = store.latestLiveErrorMessage()
                let durationMs = Int(Date().timeIntervalSince(startedAt) * 1000)
                let cancelled = Task.isCancelled
                let nonZeroExit = (streamExitCode ?? 0) != 0
                let approvalPending = pendingApprovalRequestId != nil
                let failed = output.lowercased().contains("[live] error")
                    || output.lowercased().contains("daemon returned http")
                    || nonZeroExit
                if cancelled {
                    output.append("[ui] canceled by user\n")
                } else if approvalPending {
                    output.append("[ui] waiting for approval: \(pendingApprovalRequestId ?? "request")\n")
                }
                appState.activeRun = SBRun(
                    id: appState.activeRun?.id ?? "ui_run_\(UUID().uuidString.prefix(8))",
                    title: commandToRun,
                    status: cancelled ? .canceled : (approvalPending ? .queued : (failed ? .failed : .completed)),
                    startedAt: startedAt,
                    durationMs: durationMs,
                    costUsd: nil,
                    trigger: "command_runner"
                )
                running = false
                runTask = nil
                appState.registerActiveRunCancel(nil)
                appState.notifyDataChanged()
            }
        }

        runTask = streamTask
        appState.registerActiveRunCancel {
            streamTask.cancel()
        }
        await streamTask.value
    }

    private func cancelRun() {
        runTask?.cancel()
        appState.cancelActiveRun()
    }

    private func extractApprovalRequestId(from line: String) -> String? {
        let range = line.range(of: #"req_[A-Za-z0-9]+"#, options: .regularExpression)
        guard let range else { return nil }
        return String(line[range])
    }

    private func parseStreamExitCode(from line: String) -> Int? {
        let pattern = #"exit=(\d+)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let nsLine = line as NSString
        guard let match = regex.firstMatch(in: line, range: NSRange(location: 0, length: nsLine.length)) else {
            return nil
        }
        guard match.numberOfRanges > 1 else { return nil }
        let value = nsLine.substring(with: match.range(at: 1))
        return Int(value)
    }

    private func parseApprovalEvent(from line: String) -> (requestId: String, command: String?, effect: String?)? {
        guard let requestId = extractApprovalRequestId(from: line) else { return nil }

        guard let jsonStart = line.firstIndex(of: "{") else {
            return (requestId, nil, nil)
        }

        let jsonText = String(line[jsonStart...])
        guard let data = jsonText.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            return (requestId, nil, nil)
        }

        let effect = (object["effect"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let command = normalizeApprovalCommand((object["command"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines))
        return (requestId, command, effect)
    }

    private func normalizeApprovalCommand(_ command: String?) -> String? {
        guard var command, !command.isEmpty else { return nil }
        if command == "sb" || command.hasPrefix("sb ") {
            return command
        }
        command = command.replacingOccurrences(of: #"^\./"#, with: "", options: .regularExpression)
        return "sb \(command)"
    }

    private func approvePendingApproval(runAfterApprove: Bool) async {
        guard let requestId = pendingApprovalRequestId, !requestId.isEmpty else { return }
        approvalActionInFlight = true
        defer { approvalActionInFlight = false }

        await store.setApproval(id: requestId, status: .approved, scope: "agent", persistRule: false)
        viewError = store.latestLiveErrorMessage()
        await MainActor.run {
            output.append("[approval] approve request \(requestId)\n")
        }

        if let message = store.latestLiveErrorMessage(), !message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            await MainActor.run {
                output.append("[approval] update failed: \(message)\n")
            }
            return
        }

        pendingApprovalRequestId = nil
        pendingApprovalEffect = nil
        appState.approvalRecoveryContext = nil
        appState.selection.approvalId = nil
        appState.notifyDataChanged()

        if runAfterApprove {
            let rerunCommand = pendingApprovalCommand
            if let rerunCommand, !rerunCommand.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                tab = .raw
                rawCommand = rerunCommand
            }
            pendingApprovalCommand = nil
            await run()
            return
        }

        pendingApprovalCommand = nil
    }

    private func savePreset() {
        let name = presetName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }

        let toSave = tab == .raw ? rawCommand : (selectedCommand.map { buildStructuredCommand($0) } ?? rawCommand)
        let tags = presetTagsText
            .split(separator: ",")
            .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }

        if let index = presets.firstIndex(where: { $0.name.caseInsensitiveCompare(name) == .orderedSame }) {
            presets[index].command = toSave
            presets[index].tags = tags
            presets[index].createdAt = Date()
        } else {
            presets.insert(
                SBCommandPresetRecord(id: UUID().uuidString, name: name, command: toSave, tags: tags, createdAt: Date()),
                at: 0
            )
        }

        persistPresets()
        showingSavePresetSheet = false
    }

    private func loadPresets() {
        let v2Key = "SB_COMMAND_PRESETS_V2"
        if let data = UserDefaults.standard.data(forKey: v2Key),
           let decoded = try? JSONDecoder.secondBrainDecoder().decode([SBCommandPresetRecord].self, from: data)
        {
            presets = decoded.sorted(by: { $0.createdAt > $1.createdAt })
        }
    }

    private func persistPresets() {
        let v2Key = "SB_COMMAND_PRESETS_V2"
        guard let data = try? JSONEncoder.secondBrainEncoder().encode(presets) else { return }
        UserDefaults.standard.set(data, forKey: v2Key)
    }

    private func applyPreset(_ preset: SBCommandPresetRecord) {
        tab = .raw
        rawCommand = preset.command
        output = "[preset] loaded \(preset.name)\n"
    }

    private func deletePreset(_ id: String) {
        presets.removeAll(where: { $0.id == id })
        persistPresets()
    }

    private func applyPreselectedPath(_ path: String) {
        guard !path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        selectedCommandId = commands.first(where: { $0.path.joined(separator: " ") == path })?.id
        if let selected = selectedCommand {
            rawCommand = selected.path.joined(separator: " ")
            flagValues = [:]
            seedDefaultFlags(for: selected)
        } else {
            tab = .raw
            rawCommand = path
        }
    }

    private func applyPrefilledRawCommand(_ raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        tab = .raw
        rawCommand = trimmed
        output = "[workflow] loaded command template\n"
    }

    private func labelText(for flag: SBFlag) -> String {
        let base = flag.isPositional ? "<\(flag.name)>" : flag.name
        let repeatableSuffix = flag.allowsMultiple == true ? " +" : ""
        if flag.required == true {
            return "\(base)\(repeatableSuffix) *"
        }
        return "\(base)\(repeatableSuffix)"
    }

    private func flagStorageKey(for flag: SBFlag) -> String {
        flag.isPositional ? "arg:\(flag.name)" : "flag:\(flag.name)"
    }

    private func boolValue(for flag: SBFlag) -> Bool {
        boolString(flagValues[flagStorageKey(for: flag)] ?? flag.defaultValue ?? "false") == "true"
    }

    private func boolString(_ raw: String) -> String {
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return ["1", "true", "yes", "on"].contains(value) ? "true" : "false"
    }

    private func shellQuote(_ value: String) -> String {
        if value.rangeOfCharacter(from: .whitespacesAndNewlines) == nil && !value.contains("'") && !value.contains("\"") {
            return value
        }
        let escaped = value.replacingOccurrences(of: "'", with: "'\"'\"'")
        return "'\(escaped)'"
    }

    private func structuredValues(for flag: SBFlag, rawValue: String) -> [String] {
        let trimmed = rawValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return [] }
        guard flag.allowsMultiple == true else { return [trimmed] }
        let separators = CharacterSet(charactersIn: ",\n")
        return trimmed
            .components(separatedBy: separators)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

}

private struct StatusBadge: View {
    let text: String
    let tint: Color

    var body: some View {
        Text(text)
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(tint.opacity(0.14))
            .foregroundStyle(tint)
            .clipShape(Capsule())
    }
}

struct CommandRunnerView_Previews: PreviewProvider {
    static var previews: some View {
        CommandRunnerView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1400, height: 860)
    }
}

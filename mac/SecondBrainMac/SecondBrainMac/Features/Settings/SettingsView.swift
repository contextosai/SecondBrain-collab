import SwiftUI

struct SettingsView: View {
    @EnvironmentObject var appState: AppState

    @State private var checkStatus = "Unknown"
    @State private var discoveredModelCatalog = SBModelCatalog(provider: "openai", source: nil, models: [], warning: nil)
    @State private var commands: [SBCommand] = []
    @State private var isLoadingModels = false
    @State private var isRefreshing = false

    private var store: SBStore { appState.currentStore }
    private let supportedProviders = ["openai", "gemini", "anthropic", "local"]

    private var diagnostics: SBServiceDiagnostics {
        appState.serviceDiagnostics
    }

    private var diagnosticsSummary: SBServiceDiagnosticsSummary {
        SBServiceDiagnosticsSummary.derive(mode: appState.uiMode, diagnostics: diagnostics)
    }

    private var diagnosticsActions: [SBServiceDiagnosticsAction] {
        appState.serviceDiagnosticsActions
    }

    private var environmentOverrides: [String: String] {
        appState.runtimeEnvironmentOverrides()
    }

    private var settingsWorkflows: [SBWorkflowShortcut] {
        SBSettingsCatalog.settingsWorkflows(from: commands)
    }

    private var summary: SBSettingsWorkspaceSummary {
        SBSettingsWorkspaceSummary.derive(
            mode: appState.uiMode,
            diagnostics: diagnostics,
            modelCatalog: discoveredModelCatalog,
            overrides: environmentOverrides,
            recoveryActions: diagnosticsActions
        )
    }

    var body: some View {
        HSplitView {
            controlRail

            settingsWorkspace

            recoveryRail
        }
        .selectableTextContent()
        .task { await reloadAll() }
        .onChange(of: appState.chatProvider) { _ in
            Task { await refreshModels() }
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await reloadAll() }
        }
    }

    private var controlRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .top) {
                    SectionHeader(title: "Control Rail", subtitle: "Runtime mode, provider inventory, and daemon posture")
                    Spacer()
                    Button("Open Terminal") {
                        appState.selectedSidebarSection = .commandRunner
                    }
                    .buttonStyle(.bordered)
                    Button(isRefreshing ? "Refreshing…" : "Refresh") {
                        Task { await reloadAll() }
                    }
                    .buttonStyle(.bordered)
                    .disabled(isRefreshing)
                }

                panelCard {
                    HStack(spacing: 10) {
                        metricCard(value: summary.modeLabel, label: "Mode")
                        metricCard(value: "\(summary.discoveredModelCount)", label: "Models")
                        metricCard(value: "\(summary.overrideCount)", label: "Overrides")
                    }
                    Text("Recovery actions: \(summary.recoveryActionCount) • Daemon: \(summary.daemonReachable ? "reachable" : "degraded")")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Workspace")
                            .font(.headline)
                        TextField("Workspace path", text: $appState.workspacePath)
                            .textFieldStyle(.roundedBorder)
                        Text("Changing the workspace also refreshes daemon token discovery and local CLI parity context.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Runtime Mode")
                            .font(.headline)
                        Picker("UI Mode", selection: Binding(
                            get: { appState.uiMode },
                            set: { appState.setMode($0) }
                        )) {
                            Text("MOCK").tag(SBUIMode.mock)
                            Text("LIVE").tag(SBUIMode.live)
                        }
                        .pickerStyle(.segmented)
                        Text("MOCK uses preview data and local schema. LIVE uses the daemon and falls back only when connectivity or auth breaks.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                if !settingsWorkflows.isEmpty {
                    panelCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Recommended Workflows")
                                .font(.headline)
                            ForEach(settingsWorkflows) { workflow in
                                Button {
                                    appState.openCommandRunner(path: workflow.expectedCommandPath, rawCommand: workflow.command)
                                } label: {
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text(workflow.title)
                                            .font(.subheadline.weight(.semibold))
                                        Text(workflow.subtitle)
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(12)
                                    .background(
                                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                                            .fill(Color(nsColor: .windowBackgroundColor).opacity(0.8))
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
            }
            .padding(16)
        }
        .frame(minWidth: 300, maxWidth: 350, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var settingsWorkspace: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Runtime Control Plane")
                            .font(.title3.weight(.semibold))
                        Text(diagnosticsSummary.subtitle)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        if let detail = diagnosticsSummary.detail, !detail.isEmpty {
                            Text(detail)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Chat Runtime")
                            .font(.headline)
                        Picker("Provider", selection: $appState.chatProvider) {
                            ForEach(supportedProviders, id: \.self) { provider in
                                Text(provider).tag(provider)
                            }
                        }
                        HStack {
                            Text("Model")
                                .font(.subheadline.weight(.semibold))
                            Spacer()
                            Menu {
                                Button("Provider default") {
                                    appState.chatModel = ""
                                }
                                if discoveredModelCatalog.models.isEmpty {
                                    Text("No models discovered")
                                        .foregroundStyle(.secondary)
                                } else {
                                    ForEach(discoveredModelCatalog.models, id: \.self) { model in
                                        Button(model) {
                                            appState.chatModel = model
                                        }
                                    }
                                }
                            } label: {
                                Text(appState.resolvedChatModel() ?? "Provider default")
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                            }
                            .menuStyle(.borderlessButton)
                        }
                        TextField("Model (optional override)", text: $appState.chatModel)
                            .textFieldStyle(.roundedBorder)
                        HStack(spacing: 10) {
                            Button("Refresh Models") {
                                Task { await refreshModels() }
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(isLoadingModels)
                            if isLoadingModels {
                                ProgressView()
                                    .controlSize(.small)
                            }
                        }
                        if let source = discoveredModelCatalog.source, !source.isEmpty {
                            metaLine(label: "Source", value: "\(source) • \(discoveredModelCatalog.models.count) models")
                        }
                        if let warning = discoveredModelCatalog.warning, !warning.isEmpty {
                            Text(warning)
                                .font(.caption)
                                .foregroundStyle(.orange)
                        }
                    }
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Daemon Control")
                            .font(.headline)
                        TextField("Daemon URL", text: $appState.daemonURL)
                            .textFieldStyle(.roundedBorder)
                        TextField("Python path (optional)", text: $appState.daemonPythonPath)
                            .textFieldStyle(.roundedBorder)
                        SecureField("Daemon token (SB_DAEMON_TOKEN)", text: $appState.daemonToken)
                            .textFieldStyle(.roundedBorder)
                        HStack(spacing: 10) {
                            Button("Check") {
                                Task { await checkDaemon() }
                            }
                            .buttonStyle(.borderedProminent)
                            Button("Load Token") {
                                Task { await loadToken() }
                            }
                            .buttonStyle(.bordered)
                            Button("Start") {
                                Task { await appState.startDaemon() }
                            }
                            .buttonStyle(.bordered)
                            Button("Stop") {
                                Task { await appState.stopDaemon() }
                            }
                            .buttonStyle(.bordered)
                        }
                        if let sourcePath = appState.daemonTokenSourcePath {
                            metaLine(label: "Token", value: sourcePath)
                        }
                        if let command = appState.daemonStartCommand(), !command.isEmpty {
                            metaLine(label: "Start Cmd", value: command)
                        }
                        if let daemonControlMessage = appState.daemonControlMessage, !daemonControlMessage.isEmpty {
                            Text(daemonControlMessage)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Text(checkStatus)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Environment Overrides")
                            .font(.headline)
                        overrideField("OPENAI_API_KEY", text: $appState.overrideOpenAIKey, secure: true)
                        overrideField("SB_OPENAI_MODEL", text: $appState.overrideOpenAIModel)
                        overrideField("SB_OPENAI_API_REGION", text: $appState.overrideOpenAIAPIRegion)
                        overrideField("SB_OPENAI_API_BASE", text: $appState.overrideOpenAIAPIBase)
                        overrideField("GOOGLE_API_KEY", text: $appState.overrideGoogleAPIKey, secure: true)
                        overrideField("SB_GEMINI_MODEL", text: $appState.overrideGeminiModel)
                        overrideField("SB_GEMINI_SEARCH_MODEL", text: $appState.overrideGeminiSearchModel)
                        overrideField("ANTHROPIC_API_KEY", text: $appState.overrideAnthropicAPIKey, secure: true)
                        overrideField("SB_ANTHROPIC_MODEL", text: $appState.overrideAnthropicModel)
                        overrideField("HF_TOKEN", text: $appState.overrideHFToken, secure: true)
                        overrideField("SB_TELEGRAM_BOT_TOKEN", text: $appState.overrideTelegramBotToken, secure: true)
                        Text("Only non-empty overrides are injected into daemon and subprocess environments.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Service Diagnostics")
                            .font(.headline)
                        diagnosticsGrid
                    }
                }
            }
            .padding(16)
        }
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var recoveryRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionHeader(title: "Recovery Rail", subtitle: "Health state, repair actions, and runtime references")

                panelCard {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(diagnosticsSummary.title)
                            .font(.headline)
                        Text(diagnosticsSummary.subtitle)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        if let detail = diagnosticsSummary.detail, !detail.isEmpty {
                            Text(detail)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        HStack(spacing: 10) {
                            metricCard(value: summary.daemonReachable ? "OK" : "Down", label: "Daemon")
                            metricCard(value: diagnostics.schemaSource.uppercased(), label: "Schema")
                            metricCard(value: "\(summary.recoveryActionCount)", label: "Recovery")
                        }
                    }
                }

                if !diagnosticsActions.isEmpty {
                    panelCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Recommended Recovery")
                                .font(.headline)
                            ForEach(diagnosticsActions) { action in
                                VStack(alignment: .leading, spacing: 6) {
                                    Button(action.title) {
                                        Task { await appState.performDiagnosticsAction(action) }
                                    }
                                    .buttonStyle(.bordered)
                                    Text(action.subtitle)
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Runtime References")
                            .font(.headline)
                        metaLine(label: "Workspace", value: appState.workspacePath)
                        metaLine(label: "Support", value: appState.appSupportURL().path)
                        metaLine(label: "Provider", value: appState.resolvedChatProvider())
                        metaLine(label: "Model", value: appState.resolvedChatModel() ?? "Provider default")
                        metaLine(label: "Overrides", value: environmentOverrides.keys.sorted().joined(separator: ", ").isEmpty ? "None" : environmentOverrides.keys.sorted().joined(separator: ", "))
                        Button("Open Logs Folder") {
                            appState.openLogsFolder()
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }
            .padding(16)
        }
        .frame(minWidth: 340, maxWidth: 400, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var diagnosticsGrid: some View {
        VStack(alignment: .leading, spacing: 8) {
            diagnosticsRow("Mode", diagnostics.modeLabel)
            diagnosticsRow("Daemon Reachable", diagnostics.daemonReachable ? "Yes" : "No")
            diagnosticsRow("Schema Source", diagnostics.schemaSource)
            diagnosticsRow("Service", diagnostics.serviceName ?? "n/a")
            diagnosticsRow("Local Schema", diagnostics.localSchemaVersion ?? "n/a")
            diagnosticsRow("Daemon Schema", diagnostics.daemonSchemaVersion ?? "n/a")
            diagnosticsRow("Local Root", diagnostics.localRootCommand ?? "n/a")
            diagnosticsRow("Daemon Root", diagnostics.daemonRootCommand ?? "n/a")
            diagnosticsRow("Local Commands", diagnostics.localCommandCount.map(String.init) ?? "n/a")
            diagnosticsRow("Daemon Commands", diagnostics.daemonCommandCount.map(String.init) ?? "n/a")
            if let warning = diagnostics.warningMessage, !warning.isEmpty {
                Text(warning)
                    .font(.caption)
                    .foregroundStyle(.orange)
            }
            if let error = diagnostics.errorMessage, !error.isEmpty {
                Text(error)
                    .font(.caption)
                    .foregroundStyle(.red)
            }
            if let fallbackReason = diagnostics.fallbackReason, !fallbackReason.isEmpty {
                Text(fallbackReason)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func reloadAll() async {
        isRefreshing = true
        commands = await store.fetchCommands()
        await refreshModels()
        await appState.checkDaemonNow()
        checkStatus = appState.banner?.message ?? "Unknown"
        isRefreshing = false
    }

    private func refreshModels() async {
        isLoadingModels = true
        let provider = appState.resolvedChatProvider()
        discoveredModelCatalog = await store.fetchProviderModels(provider: provider)
        isLoadingModels = false
    }

    private func checkDaemon() async {
        appState.rebuildLiveStore()
        await appState.checkDaemonNow()
        checkStatus = appState.banner?.message ?? "Unknown"
    }

    private func loadToken() async {
        let loaded = appState.loadDaemonTokenFromDisk()
        if loaded {
            await appState.checkDaemonNow()
            checkStatus = appState.banner?.message ?? "Unknown"
        }
    }

    @ViewBuilder
    private func overrideField(_ label: String, text: Binding<String>, secure: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if secure {
                SecureField(label, text: text)
                    .textFieldStyle(.roundedBorder)
            } else {
                TextField(label, text: text)
                    .textFieldStyle(.roundedBorder)
            }
        }
    }

    private func panelCard<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .selectableTextContent()
    }

    private func metricCard(value: String, label: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(value)
                .font(.title3.weight(.semibold))
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(nsColor: .windowBackgroundColor).opacity(0.8))
        )
    }

    private func metaLine(label: String, value: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
                .frame(width: 72, alignment: .leading)
            Text(value)
                .font(.caption)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
        }
    }

    @ViewBuilder
    private func diagnosticsRow(_ label: String, _ value: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
                .frame(width: 120, alignment: .leading)
            Text(value)
                .font(.caption)
                .textSelection(.enabled)
        }
    }
}

struct SettingsView_Previews: PreviewProvider {
    static var previews: some View {
        SettingsView()
            .environmentObject(AppState())
            .frame(width: 1280, height: 760)
    }
}

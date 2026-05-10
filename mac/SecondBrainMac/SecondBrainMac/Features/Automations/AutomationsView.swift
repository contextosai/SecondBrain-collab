import SwiftUI

struct OperationsView: View {
    enum FleetTab: String, CaseIterable {
        case automations = "Automations"
        case integrations = "Integrations"
    }

    let store: SBStore
    @EnvironmentObject var appState: AppState

    @State private var tab: FleetTab = .automations
    @State private var automations: [SBAutomation] = []
    @State private var integrations: [SBIntegration] = []
    @State private var selectedAutomationId: String?
    @State private var selectedAutomationRuns: [SBAutomationRun] = []
    @State private var selectedAutomationDetail: SBAutomation?
    @State private var selectedIntegrationId: String?
    @State private var selectedIntegrationRuns: [SBIntegrationRun] = []
    @State private var selectedIntegrationDetail: SBIntegration?
    @State private var commands: [SBCommand] = []
    @State private var isLoading = false

    private var summary: SBOperationsWorkspaceSummary {
        SBOperationsWorkspaceSummary.derive(automations: automations, integrations: integrations)
    }

    private var supervisionWorkflows: [SBWorkflowShortcut] {
        SBSupervisionCatalog.supervisionWorkflows(from: commands)
    }

    private var selectedAutomation: SBAutomation? {
        selectedAutomationDetail ?? automations.first(where: { $0.id == selectedAutomationId })
    }

    private var selectedIntegration: SBIntegration? {
        selectedIntegrationDetail ?? integrations.first(where: { $0.id == selectedIntegrationId })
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
            fleetRail

            detailWorkspace

            controlRoomRail
        }
        .selectableTextContent()
        .task { await reload() }
        .onChange(of: tab) { newValue in
            switch newValue {
            case .automations:
                appState.selection.operationMode = .automations
                appState.selection.operationId = selectedAutomationId
            case .integrations:
                appState.selection.operationMode = .integrations
                appState.selection.operationId = selectedIntegrationId
            }
        }
        .onChange(of: selectedAutomationId) { newValue in
            guard tab == .automations else { return }
            appState.selection.operationMode = .automations
            appState.selection.operationId = newValue
        }
        .onChange(of: selectedIntegrationId) { newValue in
            guard tab == .integrations else { return }
            appState.selection.operationMode = .integrations
            appState.selection.operationId = newValue
        }
        .onChange(of: appState.selection) { _ in
            syncFromAppSelection()
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await reload() }
        }
        .onChange(of: appState.dataRevision) { _ in
            Task { await reload() }
        }
    }

    private var fleetRail: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                SectionHeader(title: "Control Room", subtitle: "Automations, integrations, and system freshness")
                Spacer()
                Button("Open Terminal") {
                    appState.selectedSidebarSection = .commandRunner
                }
                .buttonStyle(.bordered)
                Button(isLoading ? "Refreshing…" : "Refresh") {
                    Task { await reload() }
                }
                .buttonStyle(.bordered)
                .disabled(isLoading)
            }

            panelCard {
                HStack(spacing: 10) {
                    metricCard(value: "\(summary.automationCount)", label: "Automations")
                    metricCard(value: "\(summary.integrationCount)", label: "Integrations")
                    metricCard(value: "\(summary.unhealthyAutomationCount + summary.failingIntegrationCount)", label: "Attention")
                }
                Text("Due integrations: \(summary.dueIntegrationCount) • Enabled automations: \(summary.enabledAutomationCount)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Picker("Fleet", selection: $tab) {
                ForEach(FleetTab.allCases, id: \.self) { item in
                    Text(item.rawValue).tag(item)
                }
            }
            .pickerStyle(.segmented)

            if let workspaceNotice {
                WorkspaceNoticeCard(
                    notice: workspaceNotice,
                    primaryActionTitle: isLoading ? "Refreshing…" : "Retry Refresh",
                    primaryAction: { Task { await reload() } },
                    primaryActionDisabled: isLoading,
                    secondaryActionTitle: "Open Settings",
                    secondaryAction: { appState.navigate(to: .section(.settings)) }
                )
            }

            Group {
                switch tab {
                case .automations:
                    automationFleetList
                case .integrations:
                    integrationFleetList
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .padding(16)
        .frame(minWidth: 300, maxWidth: 350, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var automationFleetList: some View {
        Group {
            if automations.isEmpty {
                EmptyStateView(
                    icon: "clock.arrow.circlepath",
                    title: "No automations configured",
                    subtitle: "Create or inspect automations from Terminal to populate the fleet rail."
                )
            } else {
                List(selection: $selectedAutomationId) {
                    ForEach(automations) { item in
                        automationRow(item)
                            .tag(Optional(item.id))
                            .listRowInsets(EdgeInsets(top: 6, leading: 0, bottom: 6, trailing: 0))
                            .listRowBackground(Color.clear)
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .background(Color.clear)
                .onChange(of: selectedAutomationId) { newValue in
                    guard let newValue else { return }
                    Task { await loadAutomationDetail(id: newValue) }
                }
            }
        }
    }

    private var integrationFleetList: some View {
        Group {
            if integrations.isEmpty {
                EmptyStateView(
                    icon: "externaldrive.connected.to.line.below",
                    title: "No integrations configured",
                    subtitle: "Connect providers or sync targets from Terminal to populate the fleet rail."
                )
            } else {
                List(selection: $selectedIntegrationId) {
                    ForEach(integrations) { item in
                        integrationRow(item)
                            .tag(Optional(item.id))
                            .listRowInsets(EdgeInsets(top: 6, leading: 0, bottom: 6, trailing: 0))
                            .listRowBackground(Color.clear)
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .background(Color.clear)
                .onChange(of: selectedIntegrationId) { newValue in
                    guard let newValue else { return }
                    Task { await loadIntegrationDetail(id: newValue) }
                }
            }
        }
    }

    private var detailWorkspace: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                switch tab {
                case .automations:
                    if let item = selectedAutomation {
                        automationHeaderCard(item)
                    }
                case .integrations:
                    if let item = selectedIntegration {
                        integrationHeaderCard(item)
                    }
                }
            }
            .padding(16)

            Divider()

            Group {
                switch tab {
                case .automations:
                    automationWorkspace
                case .integrations:
                    integrationWorkspace
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var automationWorkspace: some View {
        Group {
            if let item = selectedAutomation {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        overviewCard(title: "Automation Overview", subtitle: item.id) {
                            metaLine(label: "Schedule", value: item.scheduleText)
                            metaLine(label: "Status", value: item.isEnabled ? "Active" : "Paused")
                            metaLine(label: "Type", value: item.integrationType ?? "automation")
                            metaLine(label: "Latest Run", value: item.latestRunStatus ?? "unknown")
                            metaLine(label: "Source", value: item.source ?? "n/a")
                            if let runCount = item.runCount {
                                metaLine(label: "Run Count", value: String(runCount))
                            }
                            if let recentFailureCount = item.recentFailureCount {
                                metaLine(label: "Failures", value: String(recentFailureCount))
                            }
                            if let lastSuccessAt = item.lastSuccessAt {
                                metaLine(label: "Last Success", value: lastSuccessAt.formatted(date: .abbreviated, time: .shortened))
                            }
                            if let lastError = item.lastError, !lastError.isEmpty {
                                Text(lastError)
                                    .font(.caption)
                                    .foregroundStyle(.red)
                            }
                        }

                        actionCard(title: "Automation Actions", subtitle: "Operate directly on the selected schedule") {
                            HStack(spacing: 10) {
                                Button("Run Now") {
                                    Task {
                                        await store.runAutomationNow(id: item.id)
                                        await reload()
                                        appState.notifyDataChanged()
                                    }
                                }
                                .buttonStyle(.borderedProminent)

                                Button(item.isEnabled ? "Pause" : "Resume") {
                                    Task {
                                        await store.setAutomationEnabled(id: item.id, enabled: !item.isEnabled)
                                        await reload()
                                        appState.notifyDataChanged()
                                    }
                                }
                                .buttonStyle(.bordered)

                                Button("Delete") {
                                    Task {
                                        await store.removeAutomation(id: item.id, deleteRuns: false)
                                        await reload()
                                        appState.notifyDataChanged()
                                    }
                                }
                                .buttonStyle(.bordered)

                                Button("Open CLI") {
                                    appState.openCommandRunner(rawCommand: "sb automations runs \(item.id) --limit 20 --json")
                                }
                                .buttonStyle(.bordered)
                            }
                        }

                        runsCard(
                            title: "Recent Automation Runs",
                            subtitle: "Latest automation activity for the selected schedule",
                            emptyText: "No automation run history available."
                        ) {
                            ForEach(selectedAutomationRuns) { run in
                                runHistoryRow(
                                    title: "\(run.status) • \(run.trigger)",
                                    timestamp: run.startedAt,
                                    payload: run.statsJson,
                                    error: run.errorText
                                )
                            }
                        }
                    }
                    .padding(16)
                }
            } else {
                EmptyStateView(
                    icon: "clock.arrow.circlepath",
                    title: automations.isEmpty ? "No automation selected" : "Select an automation",
                    subtitle: automations.isEmpty
                        ? "Operations will populate as soon as automation schedules exist."
                        : "Choose an automation from the fleet rail to inspect cadence, history, and actions."
                )
            }
        }
    }

    private var integrationWorkspace: some View {
        Group {
            if let item = selectedIntegration {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        overviewCard(title: "Integration Overview", subtitle: item.id) {
                            metaLine(label: "Type", value: item.integrationType)
                            metaLine(label: "Status", value: item.status)
                            metaLine(label: "Due", value: item.due ? "Yes" : "No")
                            metaLine(label: "Source", value: item.source)
                            metaLine(label: "Latest Run", value: item.latestRunStatus ?? "unknown")
                            if let updatedAt = item.updatedAt {
                                metaLine(label: "Updated", value: updatedAt.formatted(date: .abbreviated, time: .shortened))
                            }
                            if let lastSuccessAt = item.lastSuccessAt {
                                metaLine(label: "Last Success", value: lastSuccessAt.formatted(date: .abbreviated, time: .shortened))
                            }
                            if let lastError = item.lastError, !lastError.isEmpty {
                                Text(lastError)
                                    .font(.caption)
                                    .foregroundStyle(.red)
                            }
                        }

                        actionCard(title: "Integration Actions", subtitle: "Operate directly on the selected source") {
                            HStack(spacing: 10) {
                                Button("Sync") {
                                    Task {
                                        _ = await store.syncIntegration(id: item.id)
                                        await loadIntegrationDetail(id: item.id)
                                        appState.notifyDataChanged()
                                    }
                                }
                                .buttonStyle(.borderedProminent)

                                Button("Test") {
                                    Task {
                                        _ = await store.testIntegration(id: item.id)
                                        await loadIntegrationDetail(id: item.id)
                                        appState.notifyDataChanged()
                                    }
                                }
                                .buttonStyle(.bordered)

                                Button("Open CLI") {
                                    appState.openCommandRunner(rawCommand: "sb integrations show \(item.id) --json")
                                }
                                .buttonStyle(.bordered)
                            }
                        }

                        runsCard(
                            title: "Recent Integration Runs",
                            subtitle: "Latest sync and test activity for the selected source",
                            emptyText: "No integration run history available."
                        ) {
                            ForEach(selectedIntegrationRuns) { run in
                                runHistoryRow(
                                    title: "\(run.status) • \(run.trigger)",
                                    timestamp: run.startedAt,
                                    payload: run.statsJson,
                                    error: run.errorText
                                )
                            }
                        }
                    }
                    .padding(16)
                }
            } else {
                EmptyStateView(
                    icon: "externaldrive.connected.to.line.below",
                    title: integrations.isEmpty ? "No integration selected" : "Select an integration",
                    subtitle: integrations.isEmpty
                        ? "Operations will populate as soon as integrations are configured."
                        : "Choose an integration from the fleet rail to inspect sync health and recent failures."
                )
            }
        }
    }

    private var controlRoomRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionHeader(title: "Operations Rail", subtitle: "Health signals, workflows, and fleet pressure")

                healthSummaryCard

                switch tab {
                case .automations:
                    if let item = selectedAutomation {
                        selectedAutomationContextCard(item)
                    }
                case .integrations:
                    if let item = selectedIntegration {
                        selectedIntegrationContextCard(item)
                    }
                }

                if !supervisionWorkflows.isEmpty {
                    workflowsCard
                }
            }
            .padding(16)
        }
        .frame(minWidth: 340, maxWidth: 400, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func automationHeaderCard(_ item: SBAutomation) -> some View {
        panelCard {
            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 8) {
                    Text(item.name)
                        .font(.title2.weight(.semibold))
                        .lineLimit(2)
                    Text(item.scheduleText)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        statusChip(item.isEnabled ? "Active" : "Paused", color: item.isEnabled ? .green : .orange)
                        statusChip(item.latestRunStatus ?? "unknown", color: statusColor(for: item.latestRunStatus))
                        if let nextRunAt = item.nextRunAt {
                            statusChip(nextRunAt.formatted(date: .omitted, time: .shortened), color: .secondary)
                        }
                    }
                }

                Spacer(minLength: 0)

                HStack(spacing: 10) {
                    metricCard(value: "\(selectedAutomationRuns.count)", label: "Runs")
                    metricCard(value: "\(item.recentFailureCount ?? 0)", label: "Failures")
                    metricCard(value: item.runCount.map(String.init) ?? "n/a", label: "Count")
                }
            }
        }
    }

    private func integrationHeaderCard(_ item: SBIntegration) -> some View {
        panelCard {
            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 8) {
                    Text(item.name)
                        .font(.title2.weight(.semibold))
                        .lineLimit(2)
                    Text(item.source)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        statusChip(item.status.capitalized, color: item.status.lowercased() == "active" ? .green : .orange)
                        statusChip(item.latestRunStatus ?? "unknown", color: statusColor(for: item.latestRunStatus))
                        if item.due {
                            statusChip("Due", color: .orange)
                        }
                    }
                }

                Spacer(minLength: 0)

                HStack(spacing: 10) {
                    metricCard(value: "\(selectedIntegrationRuns.count)", label: "Runs")
                    metricCard(value: "\(item.recentFailureCount)", label: "Failures")
                    metricCard(value: "\(item.runCount)", label: "Count")
                }
            }
        }
    }

    private var healthSummaryCard: some View {
        panelCard {
            SectionHeader(title: "Fleet Health", subtitle: "Current automation and integration pressure")
            metaLine(label: "Enabled Automations", value: "\(summary.enabledAutomationCount) / \(summary.automationCount)")
            metaLine(label: "Unhealthy Automations", value: "\(summary.unhealthyAutomationCount)")
            metaLine(label: "Due Integrations", value: "\(summary.dueIntegrationCount)")
            metaLine(label: "Failing Integrations", value: "\(summary.failingIntegrationCount)")
        }
    }

    private func selectedAutomationContextCard(_ item: SBAutomation) -> some View {
        panelCard {
            SectionHeader(title: "Selected Automation", subtitle: "Next step and command context")
            metaLine(label: "Command", value: item.commandTitle)
            metaLine(label: "Next Run", value: item.nextRunAt?.formatted(date: .abbreviated, time: .shortened) ?? "n/a")
            if let source = item.source, !source.isEmpty {
                metaLine(label: "Source", value: source)
            }

            HStack(spacing: 8) {
                Button("Show Runs in CLI") {
                    appState.openCommandRunner(rawCommand: "sb automations runs \(item.id) --limit 20 --json")
                }
                .buttonStyle(.bordered)

                Button("Copy Link") {
                    DeepLinkRouter.copyLink(for: .operation(mode: .automations, id: item.id))
                }
                .buttonStyle(.bordered)

                Button("Open Failures") {
                    appState.openCommandRunner(rawCommand: "sb automations failures --limit 20 --json")
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private func selectedIntegrationContextCard(_ item: SBIntegration) -> some View {
        panelCard {
            SectionHeader(title: "Selected Integration", subtitle: "Operational context and follow-up actions")
            metaLine(label: "Type", value: item.integrationType)
            metaLine(label: "Source", value: item.source)
            metaLine(label: "Latest Run", value: item.latestRunStatus ?? "unknown")
            if let lastError = item.lastError, !lastError.isEmpty {
                Text(lastError)
                    .font(.caption)
                    .foregroundStyle(.red)
            }

            HStack(spacing: 8) {
                Button("Open CLI") {
                    appState.openCommandRunner(rawCommand: "sb integrations show \(item.id) --json")
                }
                .buttonStyle(.bordered)

                Button("Copy Link") {
                    DeepLinkRouter.copyLink(for: .operation(mode: .integrations, id: item.id))
                }
                .buttonStyle(.bordered)

                Button("Open Sync All") {
                    appState.openCommandRunner(rawCommand: "sb integrations sync-all --due-only")
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private var workflowsCard: some View {
        panelCard {
            SectionHeader(title: "Health Workflows", subtitle: "Operational commands available from the current CLI schema")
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

    private func automationRow(_ item: SBAutomation) -> some View {
        let isSelected = item.id == selectedAutomationId

        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.name)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(2)
                    Text(item.scheduleText)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                statusChip(item.isEnabled ? "Active" : "Paused", color: item.isEnabled ? .green : .orange)
            }

            HStack {
                Text(item.latestRunStatus ?? "unknown")
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                Spacer()
                if let source = item.source, !source.isEmpty {
                    Text(source)
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                        .lineLimit(1)
                }
            }
        }
        .padding(12)
        .background(isSelected ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func integrationRow(_ item: SBIntegration) -> some View {
        let isSelected = item.id == selectedIntegrationId

        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.name)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(2)
                    Text(item.integrationType)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                if item.due {
                    statusChip("Due", color: .orange)
                }
            }

            HStack {
                Text(item.status)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                Spacer()
                Text(item.source)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
            }
        }
        .padding(12)
        .background(isSelected ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func overviewCard<Content: View>(
        title: String,
        subtitle: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        panelCard {
            SectionHeader(title: title, subtitle: subtitle)
            content()
        }
    }

    private func actionCard<Content: View>(
        title: String,
        subtitle: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        panelCard {
            SectionHeader(title: title, subtitle: subtitle)
            content()
        }
    }

    private func runsCard<Content: View>(
        title: String,
        subtitle: String,
        emptyText: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        panelCard {
            SectionHeader(title: title, subtitle: subtitle)
            let hasRows = switch tab {
            case .automations:
                !selectedAutomationRuns.isEmpty
            case .integrations:
                !selectedIntegrationRuns.isEmpty
            }
            if hasRows {
                content()
            } else {
                Text(emptyText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func runHistoryRow(
        title: String,
        timestamp: Date,
        payload: String?,
        error: String?
    ) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.subheadline.weight(.medium))
            Text(timestamp.formatted(date: .abbreviated, time: .shortened))
                .font(.caption)
                .foregroundStyle(.secondary)
            if let payload, !payload.isEmpty {
                Text(payload)
                    .font(.system(.caption2, design: .monospaced))
                    .foregroundStyle(.tertiary)
                    .lineLimit(3)
            }
            if let error, !error.isEmpty {
                Text(error)
                    .font(.caption2)
                    .foregroundStyle(.red)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private func panelCard<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12, content: content)
            .padding(14)
            .background(Color.secondary.opacity(0.07))
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .selectableTextContent()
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

    private func statusChip(_ value: String, color: Color) -> some View {
        Text(value.capitalized)
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(color.opacity(0.14))
            .foregroundStyle(color)
            .clipShape(Capsule())
    }

    private func metaLine(label: String, value: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 110, alignment: .leading)
            Text(value)
                .font(.body)
                .textSelection(.enabled)
        }
    }

    private func statusColor(for value: String?) -> Color {
        switch value?.lowercased() {
        case "completed", "success":
            return .green
        case "running":
            return .blue
        case "failed":
            return .red
        case "queued", "pending":
            return .orange
        default:
            return .secondary
        }
    }

    private func reload() async {
        isLoading = true
        defer { isLoading = false }

        automations = await store.fetchAutomations()
        integrations = await store.fetchIntegrations()
        commands = await store.fetchCommands()
        syncFromAppSelection()

        if let current = selectedAutomationId, automations.contains(where: { $0.id == current }) {
            selectedAutomationId = current
        } else {
            selectedAutomationId = automations.first?.id
        }
        if let current = selectedIntegrationId, integrations.contains(where: { $0.id == current }) {
            selectedIntegrationId = current
        } else {
            selectedIntegrationId = integrations.first?.id
        }

        if let selectedAutomationId {
            await loadAutomationDetail(id: selectedAutomationId)
        }
        if let selectedIntegrationId {
            await loadIntegrationDetail(id: selectedIntegrationId)
        }
    }

    private func syncFromAppSelection() {
        switch appState.selection.operationMode {
        case .automations:
            tab = .automations
            if let operationId = appState.selection.operationId,
               automations.contains(where: { $0.id == operationId }) {
                selectedAutomationId = operationId
            }
        case .integrations:
            tab = .integrations
            if let operationId = appState.selection.operationId,
               integrations.contains(where: { $0.id == operationId }) {
                selectedIntegrationId = operationId
            }
        default:
            break
        }
    }

    private func loadAutomationDetail(id: String) async {
        if let detail = await store.fetchAutomationDetail(id: id) {
            selectedAutomationDetail = detail.0
            selectedAutomationRuns = detail.1
        } else {
            selectedAutomationDetail = automations.first(where: { $0.id == id })
            selectedAutomationRuns = []
        }
    }

    private func loadIntegrationDetail(id: String) async {
        if let detail = await store.fetchIntegrationDetail(id: id) {
            selectedIntegrationDetail = detail.0
            selectedIntegrationRuns = detail.1
        } else {
            selectedIntegrationDetail = integrations.first(where: { $0.id == id })
            selectedIntegrationRuns = []
        }
    }
}

struct OperationsView_Previews: PreviewProvider {
    static var previews: some View {
        OperationsView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1200, height: 760)
    }
}

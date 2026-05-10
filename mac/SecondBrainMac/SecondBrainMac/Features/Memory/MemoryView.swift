import SwiftUI

struct MemoryView: View {
    let store: SBStore
    @EnvironmentObject var appState: AppState

    @State private var snapshot: SBMemorySnapshot = .empty
    @State private var selectedEntryId: String?
    @State private var selectedEntry: SBMemoryEntry?
    @State private var commands: [SBCommand] = []
    @State private var isLoading = false

    private struct MemoryTierSection: Identifiable {
        let id: String
        let title: String
        let subtitle: String
        let icon: String
        let entries: [SBMemoryEntry]
    }

    private var tiers: [MemoryTierSection] {
        [
            MemoryTierSection(
                id: "working",
                title: "Working Memory",
                subtitle: "Session-scoped operating context",
                icon: "brain.head.profile",
                entries: snapshot.workingMemory
            ),
            MemoryTierSection(
                id: "episodes",
                title: "Episodes",
                subtitle: "Session and workflow summaries",
                icon: "rectangle.stack",
                entries: snapshot.episodes
            ),
            MemoryTierSection(
                id: "events",
                title: "Episodic Events",
                subtitle: "Detailed event trail",
                icon: "waveform.path.ecg",
                entries: snapshot.episodicEvents
            ),
            MemoryTierSection(
                id: "long-term",
                title: "Long-Term",
                subtitle: "Persisted preferences and durable facts",
                icon: "archivebox",
                entries: snapshot.longTerm
            ),
        ]
    }

    private var summary: SBMemoryWorkspaceSummary {
        SBMemoryWorkspaceSummary.derive(from: snapshot)
    }

    private var memoryWorkflows: [SBWorkflowShortcut] {
        SBMemoryCatalog.memoryWorkflows(from: commands)
    }

    private var allEntries: [SBMemoryEntry] {
        snapshot.workingMemory + snapshot.episodes + snapshot.episodicEvents + snapshot.longTerm
    }

    private var selectedEntrySupportsForget: Bool {
        guard let selectedEntry else { return false }
        switch selectedEntry.kind {
        case .working, .longTerm:
            return true
        case .episode, .episodicEvent:
            return false
        }
    }

    private var selectedEntrySupportsRedaction: Bool {
        selectedEntry?.kind == .longTerm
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
            memoryRail

            detailWorkspace

            governanceRail
        }
        .selectableTextContent()
        .task { await reload() }
        .onChange(of: selectedEntryId) { newValue in
            appState.selection.memoryId = newValue
        }
        .onChange(of: appState.selection.memoryId) { newValue in
            guard let newValue, selectedEntryId != newValue else { return }
            selectedEntryId = newValue
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await reload() }
        }
        .onChange(of: appState.dataRevision) { _ in
            Task { await reload() }
        }
        .onChange(of: selectedEntryId) { newValue in
            selectedEntry = allEntries.first(where: { $0.id == newValue })
        }
    }

    private var memoryRail: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                SectionHeader(title: "Memory Rail", subtitle: "Working, episodic, event, and long-term state")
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
                    metricCard(value: "\(summary.totalCount)", label: "Entries")
                    metricCard(value: "\(summary.governedActionCount)", label: "Governed")
                    metricCard(value: "\(summary.longTermCount)", label: "Long-Term")
                }
                Text("Working: \(summary.workingCount) • Episodes: \(summary.episodeCount) • Events: \(summary.eventCount)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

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

            if allEntries.isEmpty {
                EmptyStateView(
                    icon: "brain.head.profile",
                    title: "No memory available",
                    subtitle: "Memory will populate as soon as the daemon or local store records working context."
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(selection: $selectedEntryId) {
                    ForEach(tiers) { tier in
                        Section("\(tier.title) • \(tier.entries.count)") {
                            if tier.entries.isEmpty {
                                Text("No entries")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            } else {
                                ForEach(tier.entries) { entry in
                                    memoryRow(entry, tier: tier)
                                        .tag(Optional(entry.id))
                                        .listRowInsets(EdgeInsets(top: 6, leading: 0, bottom: 6, trailing: 0))
                                        .listRowBackground(Color.clear)
                                }
                            }
                        }
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .background(Color.clear)
            }
        }
        .padding(16)
        .frame(minWidth: 320, maxWidth: 370, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var detailWorkspace: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                if let selectedEntry {
                    headerCard(for: selectedEntry)
                }
            }
            .padding(16)

            Divider()

            Group {
                if let selectedEntry {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 16) {
                            overviewCard(
                                title: "Memory Detail",
                                subtitle: selectedEntry.id
                            ) {
                                Text(selectedEntry.detail)
                                    .font(.body)
                                    .foregroundStyle(.primary)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .textSelection(.enabled)
                            }

                            overviewCard(
                                title: "Entry Metadata",
                                subtitle: governanceSubtitle(for: selectedEntry)
                            ) {
                                metaLine(label: "Tier", value: kindTitle(for: selectedEntry.kind))
                                if let status = selectedEntry.status, !status.isEmpty {
                                    metaLine(label: "Status", value: status)
                                }
                                if let metadata = selectedEntry.metadataSummary, !metadata.isEmpty {
                                    metaLine(label: "Metadata", value: metadata)
                                }
                                if let createdAt = selectedEntry.createdAt {
                                    metaLine(label: "Created", value: createdAt.formatted(date: .abbreviated, time: .shortened))
                                }
                                if let updatedAt = selectedEntry.updatedAt {
                                    metaLine(label: "Updated", value: updatedAt.formatted(date: .abbreviated, time: .shortened))
                                }
                            }

                            actionCard(
                                title: "Governed Actions",
                                subtitle: selectedEntrySupportsForget || selectedEntrySupportsRedaction
                                    ? "Run reversible memory maintenance from the workspace."
                                    : "This tier is inspection-first in the mac shell."
                            ) {
                                HStack(spacing: 10) {
                                    if selectedEntrySupportsRedaction {
                                        Button("Redact") {
                                            Task { await redactSelectedEntry() }
                                        }
                                        .buttonStyle(.borderedProminent)
                                    }

                                    if selectedEntrySupportsForget {
                                        Button("Forget") {
                                            Task { await forgetSelectedEntry() }
                                        }
                                        .buttonStyle(.bordered)
                                    }

                                    Button("Open CLI") {
                                        appState.openCommandRunner(rawCommand: "sb memory show \(selectedEntry.id)")
                                    }
                                    .buttonStyle(.bordered)
                                }

                                if !selectedEntrySupportsForget && !selectedEntrySupportsRedaction {
                                    Text("Use Terminal workflows when this record needs source-level repair instead of direct mutation.")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                        .padding(16)
                    }
                } else {
                    EmptyStateView(
                        icon: "brain.head.profile",
                        title: allEntries.isEmpty ? "No memory selected" : "Select a memory entry",
                        subtitle: allEntries.isEmpty
                            ? "Memory details will appear here once working context or long-term entries exist."
                            : "Choose an entry from the memory rail to inspect detail, policy, and direct actions."
                    )
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var governanceRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionHeader(title: "Governance Rail", subtitle: "Policy, tier health, and memory workflows")

                panelCard {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("Memory Health")
                            .font(.headline)
                        HStack(spacing: 10) {
                            metricCard(value: "\(summary.workingCount)", label: "Working")
                            metricCard(value: "\(summary.episodeCount + summary.eventCount)", label: "Timeline")
                            metricCard(value: "\(summary.longTermCount)", label: "Durable")
                        }
                        Text("Governed actions are available for working and long-term entries. Episodes and events stay inspection-first here.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                if let selectedEntry {
                    panelCard {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Selected Entry")
                                .font(.headline)
                            Text(selectedEntry.title)
                                .font(.subheadline.weight(.semibold))
                            HStack(spacing: 8) {
                                statusChip(kindTitle(for: selectedEntry.kind), color: color(for: selectedEntry.kind))
                                if let status = selectedEntry.status, !status.isEmpty {
                                    statusChip(status, color: .secondary)
                                }
                            }
                            if let metadata = selectedEntry.metadataSummary, !metadata.isEmpty {
                                metaLine(label: "Context", value: metadata)
                            }
                            metaLine(label: "Recency", value: timestampLabel(for: selectedEntry))
                            HStack(spacing: 10) {
                                Button("Open Stats") {
                                    appState.openCommandRunner(rawCommand: "sb memory stats")
                                }
                                .buttonStyle(.bordered)

                                Button("Inspect in Terminal") {
                                    appState.openCommandRunner(rawCommand: "sb memory show \(selectedEntry.id)")
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                    }
                }

                if !memoryWorkflows.isEmpty {
                    panelCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Recommended Workflows")
                                .font(.headline)
                            ForEach(memoryWorkflows) { workflow in
                                Button {
                                    appState.openCommandRunner(rawCommand: workflow.command)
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
                                            .fill(Color(nsColor: .controlBackgroundColor))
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
        .frame(minWidth: 340, maxWidth: 400, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func headerCard(for entry: SBMemoryEntry) -> some View {
        panelCard {
            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 8) {
                    Text(entry.title)
                        .font(.title2.weight(.semibold))
                        .lineLimit(2)
                    Text(kindTitle(for: entry.kind))
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        statusChip(kindTitle(for: entry.kind), color: color(for: entry.kind))
                        if let status = entry.status, !status.isEmpty {
                            statusChip(status, color: .secondary)
                        }
                        statusChip(timestampLabel(for: entry), color: .secondary)
                    }
                }
                Spacer()
                if let metadata = entry.metadataSummary, !metadata.isEmpty {
                    Text(metadata)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(
                            Capsule(style: .continuous)
                                .fill(Color(nsColor: .controlBackgroundColor))
                        )
                }
            }
        }
    }

    private func memoryRow(_ entry: SBMemoryEntry, tier: MemoryTierSection) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top) {
                Image(systemName: tier.icon)
                    .foregroundStyle(color(for: entry.kind))
                VStack(alignment: .leading, spacing: 4) {
                    Text(entry.title)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(1)
                    Text(entry.detail)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }
                Spacer()
            }
            HStack(spacing: 8) {
                statusChip(kindTitle(for: entry.kind), color: color(for: entry.kind))
                if let status = entry.status, !status.isEmpty {
                    statusChip(status, color: .secondary)
                }
            }
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(
                    selectedEntryId == entry.id
                        ? Color.accentColor.opacity(0.14)
                        : Color(nsColor: .controlBackgroundColor)
                )
        )
    }

    private func overviewCard<Content: View>(
        title: String,
        subtitle: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        panelCard {
            VStack(alignment: .leading, spacing: 12) {
                Text(title)
                    .font(.headline)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                content()
            }
        }
    }

    private func actionCard<Content: View>(
        title: String,
        subtitle: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        panelCard {
            VStack(alignment: .leading, spacing: 12) {
                Text(title)
                    .font(.headline)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                content()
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

    private func statusChip(_ text: String, color: Color) -> some View {
        Text(text)
            .font(.caption.weight(.medium))
            .foregroundStyle(color)
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(
                Capsule(style: .continuous)
                    .fill(color.opacity(0.12))
            )
    }

    private func metaLine(label: String, value: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
                .frame(width: 76, alignment: .leading)
            Text(value)
                .font(.caption)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
        }
    }

    private func kindTitle(for kind: SBMemoryEntryKind) -> String {
        switch kind {
        case .working:
            return "Working"
        case .episode:
            return "Episode"
        case .episodicEvent:
            return "Event"
        case .longTerm:
            return "Long-Term"
        }
    }

    private func governanceSubtitle(for entry: SBMemoryEntry) -> String {
        switch entry.kind {
        case .working:
            return "Working entries are session-scoped and can be forgotten by key."
        case .episode:
            return "Episodes are review artifacts and stay inspection-first here."
        case .episodicEvent:
            return "Events capture trace-level recall and stay read-only in this surface."
        case .longTerm:
            return "Long-term entries support redaction and forgetting."
        }
    }

    private func timestampLabel(for entry: SBMemoryEntry) -> String {
        if let updatedAt = entry.updatedAt {
            return updatedAt.formatted(date: .abbreviated, time: .shortened)
        }
        if let createdAt = entry.createdAt {
            return createdAt.formatted(date: .abbreviated, time: .shortened)
        }
        return "Unknown"
    }

    private func color(for kind: SBMemoryEntryKind) -> Color {
        switch kind {
        case .working:
            return .blue
        case .episode:
            return .orange
        case .episodicEvent:
            return .pink
        case .longTerm:
            return .green
        }
    }

    private func forgetSelectedEntry() async {
        guard let selectedEntry else { return }
        switch selectedEntry.kind {
        case .longTerm:
            await store.forgetMemory(memoryId: selectedEntry.id, sessionId: nil, memoryType: nil, key: nil)
        case .working:
            if let sessionId = selectedEntry.metadataSummary {
                await store.forgetMemory(
                    memoryId: nil,
                    sessionId: sessionId,
                    memoryType: selectedEntry.status,
                    key: selectedEntry.title
                )
            } else {
                await store.forgetMemory(
                    memoryId: nil,
                    sessionId: nil,
                    memoryType: selectedEntry.status,
                    key: selectedEntry.title
                )
            }
        case .episode, .episodicEvent:
            return
        }
        await reload()
        appState.notifyDataChanged()
    }

    private func redactSelectedEntry() async {
        guard let selectedEntry, selectedEntry.kind == .longTerm else { return }
        await store.redactMemory(memoryId: selectedEntry.id, replacement: "[REDACTED]")
        await reload()
        appState.notifyDataChanged()
    }

    private func reload() async {
        isLoading = true
        let freshSnapshot = await store.fetchMemorySnapshot()
        let freshCommands = await store.fetchCommands()
        snapshot = freshSnapshot
        commands = freshCommands
        let flattenedEntries = freshSnapshot.workingMemory + freshSnapshot.episodes + freshSnapshot.episodicEvents + freshSnapshot.longTerm
        if let selectedEntryId, let existing = flattenedEntries.first(where: { $0.id == selectedEntryId }) {
            selectedEntry = existing
        } else {
            selectedEntry = flattenedEntries.first
            selectedEntryId = selectedEntry?.id
        }
        isLoading = false
    }
}

struct MemoryView_Previews: PreviewProvider {
    static var previews: some View {
        MemoryView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1200, height: 760)
    }
}

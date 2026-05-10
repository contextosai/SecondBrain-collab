import SwiftUI

struct ContextPacksView: View {
    let store: SBStore
    @EnvironmentObject var appState: AppState

    @State private var packs: [SBContextPack] = []
    @State private var selectedPackId: String?
    @State private var selectedItemId: String?
    @State private var draftName = ""
    @State private var exportURL: URL?
    @State private var commands: [SBCommand] = []
    @State private var isLoading = false

    private var selectedPack: SBContextPack? {
        packs.first(where: { $0.id == selectedPackId })
    }

    private var selectedItem: SBPackItem? {
        selectedPack?.items.first(where: { $0.id == selectedItemId })
    }

    private var summary: SBContextPackWorkspaceSummary {
        SBContextPackWorkspaceSummary.derive(from: packs)
    }

    private var libraryWorkflows: [SBWorkflowShortcut] {
        SBLibraryCatalog.libraryWorkflows(from: commands)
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
            packRail

            packWorkspace

            compileRail
        }
        .selectableTextContent()
        .task { await reload() }
        .onChange(of: selectedPackId) { _ in
            syncSelectionState()
            appState.selection.packId = selectedPackId
        }
        .onChange(of: appState.selection.packId) { newValue in
            guard let newValue, selectedPackId != newValue else { return }
            selectedPackId = newValue
            syncSelectionState()
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await reload() }
        }
        .onChange(of: appState.dataRevision) { _ in
            Task { await reload() }
        }
    }

    private var packRail: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .top) {
                SectionHeader(title: "Pack Rail", subtitle: "Reusable context bundles and import/export actions")
                Spacer()
                Button("New Pack") {
                    Task { await createPack() }
                }
                .buttonStyle(.borderedProminent)
                Button("Import") {
                    Task { await importPack() }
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
                    metricCard(value: "\(summary.packCount)", label: "Packs")
                    metricCard(value: "\(summary.itemCount)", label: "Items")
                    metricCard(value: "\(summary.tokenEstimateTotal)", label: "Tokens")
                }
                Text("Annotated packs: \(summary.packsWithNotesCount)")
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

            if packs.isEmpty {
                EmptyStateView(
                    icon: "square.stack",
                    title: "No context packs yet",
                    subtitle: "Pin content from Search or create a new pack here to start building reusable bundles."
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(selection: $selectedPackId) {
                    ForEach(packs) { pack in
                        packRow(pack)
                            .tag(Optional(pack.id))
                            .listRowInsets(EdgeInsets(top: 6, leading: 0, bottom: 6, trailing: 0))
                            .listRowBackground(Color.clear)
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .background(Color.clear)
            }
        }
        .padding(16)
        .frame(minWidth: 300, maxWidth: 350, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var packWorkspace: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                if let pack = selectedPack {
                    headerCard(for: pack)
                }
            }
            .padding(16)

            Divider()

            Group {
                if let pack = selectedPack {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 16) {
                            panelCard {
                                VStack(alignment: .leading, spacing: 12) {
                                    Text("Pack Metadata")
                                        .font(.headline)
                                    HStack(spacing: 10) {
                                        TextField("Pack name", text: $draftName)
                                            .textFieldStyle(.roundedBorder)
                                        Button("Save Name") {
                                            Task { await savePackName(pack: pack) }
                                        }
                                        .buttonStyle(.borderedProminent)
                                        .disabled(draftName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || draftName == pack.name)
                                    }
                                    metaLine(label: "Updated", value: pack.updatedAt.formatted(date: .abbreviated, time: .shortened))
                                    metaLine(label: "Items", value: "\(pack.items.count)")
                                    metaLine(label: "Token Est.", value: "~\(pack.tokenEstimate ?? 0)")
                                }
                            }

                            panelCard {
                                VStack(alignment: .leading, spacing: 12) {
                                    Text("Pack Actions")
                                        .font(.headline)
                                    HStack(spacing: 10) {
                                        Button("Add Item") {
                                            addItem(to: pack)
                                        }
                                        .buttonStyle(.borderedProminent)

                                        Button("Export") {
                                            Task { await export(packId: pack.id) }
                                        }
                                        .buttonStyle(.bordered)

                                        Button("Open Search") {
                                            appState.navigate(to: .section(.search))
                                        }
                                        .buttonStyle(.bordered)

                                        Button("Copy Link") {
                                            DeepLinkRouter.copyLink(for: .contextPack(pack.id))
                                        }
                                        .buttonStyle(.bordered)
                                    }

                                    Button("Copy Pack ID") {
                                        SBClipboard.copy(pack.id)
                                    }
                                    .buttonStyle(.bordered)
                                }
                            }

                            panelCard {
                                VStack(alignment: .leading, spacing: 12) {
                                    Text("Pack Items")
                                        .font(.headline)
                                    if pack.items.isEmpty {
                                        EmptyStateView(
                                            icon: "square.stack.3d.up",
                                            title: "No items in this pack",
                                            subtitle: "Add placeholder items here or pin richer material from Search and Chat."
                                        )
                                    } else {
                                        ForEach(pack.items) { item in
                                            packItemRow(item, in: pack)
                                        }
                                    }
                                }
                            }
                        }
                        .padding(16)
                    }
                } else {
                    EmptyStateView(
                        icon: "square.stack",
                        title: "No pack selected",
                        subtitle: packs.isEmpty
                            ? "Create a new context pack or import an existing one."
                            : "Choose a pack from the rail to edit metadata, manage items, and export it."
                    )
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var compileRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionHeader(title: "Compile Rail", subtitle: "Pack health, selected item detail, and research workflows")

                panelCard {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("Pack Health")
                            .font(.headline)
                        HStack(spacing: 10) {
                            metricCard(value: "\(summary.packCount)", label: "Bundles")
                            metricCard(value: "\(summary.itemCount)", label: "Refs")
                            metricCard(value: "\(summary.packsWithNotesCount)", label: "Annotated")
                        }
                        Text("Context packs stay lightweight here: metadata, item composition, and export state are visible without a heavy compile simulator.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                if let pack = selectedPack {
                    panelCard {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Selected Pack")
                                .font(.headline)
                            Text(pack.name)
                                .font(.subheadline.weight(.semibold))
                            HStack(spacing: 8) {
                                statusChip("\(pack.items.count) items", color: .blue)
                                statusChip("~\(pack.tokenEstimate ?? 0) tokens", color: .secondary)
                            }
                            if let exportURL {
                                metaLine(label: "Export", value: exportURL.path)
                            }
                            HStack(spacing: 10) {
                                Button("Create Brief") {
                                    appState.openCommandRunner(rawCommand: "sb brief \"\(pack.name)\"")
                                }
                                .buttonStyle(.bordered)

                                Button("Open Terminal") {
                                    appState.openCommandRunner(rawCommand: "sb brief \"\(pack.name)\"")
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                    }
                }

                if let item = selectedItem {
                    panelCard {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Selected Item")
                                .font(.headline)
                            Text(item.title)
                                .font(.subheadline.weight(.semibold))
                            HStack(spacing: 8) {
                                statusChip(SBLibraryCatalog.title(for: item.type), color: itemColor(for: item.type))
                            }
                            metaLine(label: "Reference", value: item.referencedId)
                            if let note = item.note, !note.isEmpty {
                                Text(note)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .textSelection(.enabled)
                            } else {
                                Text("No annotation on this item yet.")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                }

                if !libraryWorkflows.isEmpty {
                    panelCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Recommended Workflows")
                                .font(.headline)
                            ForEach(libraryWorkflows) { workflow in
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

    private func packRow(_ pack: SBContextPack) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(pack.name)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                    Text(pack.updatedAt.formatted(date: .abbreviated, time: .shortened))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                statusChip("\(pack.items.count)", color: .blue)
            }
            Text("~\(pack.tokenEstimate ?? 0) tokens")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(
                    selectedPackId == pack.id
                        ? Color.accentColor.opacity(0.14)
                        : Color(nsColor: .controlBackgroundColor)
                )
        )
    }

    private func headerCard(for pack: SBContextPack) -> some View {
        panelCard {
            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 8) {
                    Text(pack.name)
                        .font(.title2.weight(.semibold))
                    Text("Reusable context bundle")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        statusChip("\(pack.items.count) items", color: .blue)
                        statusChip("~\(pack.tokenEstimate ?? 0) tokens", color: .secondary)
                        statusChip(pack.updatedAt.formatted(date: .omitted, time: .shortened), color: .secondary)
                    }
                }
                Spacer()
            }
        }
    }

    private func packItemRow(_ item: SBPackItem, in pack: SBContextPack) -> some View {
        Button {
            selectedItemId = item.id
        } label: {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 8) {
                        Text(item.title)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(.primary)
                        statusChip(SBLibraryCatalog.title(for: item.type), color: itemColor(for: item.type))
                    }
                    Text(item.referencedId)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                    if let note = item.note, !note.isEmpty {
                        Text(note)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                }
                Spacer()
                Button("Remove") {
                    Task {
                        await store.removePackItem(packId: pack.id, itemId: item.id)
                        await reload()
                        appState.notifyDataChanged()
                    }
                }
                .buttonStyle(.bordered)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(
                        selectedItemId == item.id
                            ? Color.accentColor.opacity(0.14)
                            : Color(nsColor: .windowBackgroundColor).opacity(0.8)
                    )
            )
        }
        .buttonStyle(.plain)
    }

    private func reload() async {
        isLoading = true
        packs = await store.fetchContextPacks()
        commands = await store.fetchCommands()
        if let preferred = appState.selection.packId, packs.contains(where: { $0.id == preferred }) {
            selectedPackId = preferred
        } else if let selectedPackId, packs.contains(where: { $0.id == selectedPackId }) {
            self.selectedPackId = selectedPackId
        } else {
            selectedPackId = packs.first?.id
        }
        syncSelectionState()
        isLoading = false
    }

    private func syncSelectionState() {
        draftName = selectedPack?.name ?? ""
        exportURL = nil
        if let pack = selectedPack, pack.items.contains(where: { $0.id == selectedItemId }) {
            return
        }
        selectedItemId = selectedPack?.items.first?.id
    }

    private func savePackName(pack: SBContextPack) async {
        let name = draftName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }
        var updated = pack
        updated.name = name
        await store.saveContextPack(updated)
        await reload()
        appState.notifyDataChanged()
    }

    private func createPack() async {
        let pack = SBContextPack(
            id: "pack_\(UUID().uuidString.prefix(6))",
            name: "New Context Pack",
            items: [],
            updatedAt: Date(),
            tokenEstimate: 0
        )
        await store.saveContextPack(pack)
        await reload()
        selectedPackId = pack.id
        syncSelectionState()
        appState.notifyDataChanged()
    }

    private func addItem(to pack: SBContextPack) {
        var updated = pack
        updated.items.append(
            SBPackItem(
                id: UUID().uuidString,
                type: .file,
                title: "New item",
                note: "Add why this reference belongs in the pack.",
                referencedId: "new_ref"
            )
        )
        updated.tokenEstimate = updated.items.count * 180
        Task {
            await store.saveContextPack(updated)
            await reload()
            selectedPackId = updated.id
            selectedItemId = updated.items.last?.id
            appState.notifyDataChanged()
        }
    }

    private func export(packId: String) async {
        exportURL = await store.exportPack(packId: packId)
    }

    private func importPack() async {
        if let imported = await store.importPack() {
            await reload()
            selectedPackId = imported.id
            syncSelectionState()
            appState.notifyDataChanged()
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
                .frame(width: 58, alignment: .leading)
            Text(value)
                .font(.caption)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
        }
    }

    private func itemColor(for type: SBPackItemType) -> Color {
        switch type {
        case .message:
            return .green
        case .searchResult:
            return .blue
        case .decision:
            return .orange
        case .event:
            return .pink
        case .file:
            return .orange
        case .run:
            return .red
        }
    }
}

struct ContextPacksView_Previews: PreviewProvider {
    static var previews: some View {
        ContextPacksView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1200, height: 760)
    }
}

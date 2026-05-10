import SwiftUI

struct SearchView: View {
    let store: SBStore
    @EnvironmentObject var appState: AppState
    @FocusState private var isQueryFieldFocused: Bool

    @State private var query = ""
    @State private var results: [SBSearchResult] = []
    @State private var selectedResultId: String?
    @State private var selectedTypes = Set(SBSearchResultType.allCases)
    @State private var commands: [SBCommand] = []
    @State private var isSearching = false

    private var filteredResults: [SBSearchResult] {
        results.filter { selectedTypes.contains($0.type) }
    }

    private var selectedResult: SBSearchResult? {
        filteredResults.first(where: { $0.id == selectedResultId })
            ?? results.first(where: { $0.id == selectedResultId })
    }

    private var summary: SBSearchWorkspaceSummary {
        SBSearchWorkspaceSummary.derive(results: results, selectedTypes: selectedTypes)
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
            discoveryRail

            resultsWorkspace

            inspectorRail
        }
        .selectableTextContent()
        .task {
            let shouldRunInitialSearch = !applySearchPresentationRequest()
            if shouldRunInitialSearch {
                await performSearch()
            }
        }
        .onChange(of: selectedResultId) { newValue in
            appState.selection.searchId = newValue
        }
        .onChange(of: appState.selection.searchId) { newValue in
            guard let newValue, selectedResultId != newValue else { return }
            selectedResultId = newValue
        }
        .onChange(of: appState.searchPresentation.requestRevision) { _ in
            _ = applySearchPresentationRequest()
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await performSearch() }
        }
    }

    private var discoveryRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .top) {
                    SectionHeader(title: "Discovery Rail", subtitle: "Filters, retrieval health, and research workflows")
                    Spacer()
                    Button("Open Terminal") {
                        appState.openCommandRunner(rawCommand: "sb search \"\(query.trimmingCharacters(in: .whitespacesAndNewlines))\"")
                    }
                    .buttonStyle(.bordered)
                    Button(isSearching ? "Refreshing…" : "Refresh") {
                        Task { await performSearch() }
                    }
                    .buttonStyle(.bordered)
                    .disabled(isSearching)
                }

                panelCard {
                    HStack(spacing: 10) {
                        metricCard(value: "\(summary.totalCount)", label: "Results")
                        metricCard(value: "\(summary.highConfidenceCount)", label: "High Score")
                        metricCard(value: "\(summary.selectedTypeCount)", label: "Sources")
                    }
                    Text("Filtered: \(summary.filteredCount) • Query: \(query.isEmpty ? "recent recall" : query)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                panelCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Source Filters")
                            .font(.headline)
                        ForEach(SBSearchResultType.allCases, id: \.self) { type in
                            Button {
                                toggle(type)
                            } label: {
                                HStack(spacing: 12) {
                                    Image(systemName: SBLibraryCatalog.icon(for: type))
                                        .foregroundStyle(SBLibraryCatalog.color(for: type))
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(type.rawValue.capitalized)
                                            .font(.subheadline.weight(.semibold))
                                        Text("\(results.filter { $0.type == type }.count) results")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    statusChip(
                                        selectedTypes.contains(type) ? "On" : "Off",
                                        color: selectedTypes.contains(type) ? SBLibraryCatalog.color(for: type) : .secondary
                                    )
                                }
                                .padding(12)
                                .background(
                                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                                        .fill(Color(nsColor: .windowBackgroundColor).opacity(0.8))
                                )
                            }
                            .buttonStyle(.plain)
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

    private var resultsWorkspace: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 14) {
                SectionHeader(title: "Search Workspace", subtitle: "Query across docs, chats, decisions, events, and runs")

                HStack(spacing: 10) {
                    TextField("Search across docs, chats, runs, and events", text: $query)
                        .textFieldStyle(.roundedBorder)
                        .focused($isQueryFieldFocused)
                        .onSubmit {
                            Task { await performSearch() }
                        }
                    Button(isSearching ? "Searching…" : "Search") {
                        Task { await performSearch() }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isSearching)
                }

                if let workspaceNotice {
                    WorkspaceNoticeCard(
                        notice: workspaceNotice,
                        primaryActionTitle: isSearching ? "Refreshing…" : "Retry Search",
                        primaryAction: { Task { await performSearch() } },
                        primaryActionDisabled: isSearching,
                        secondaryActionTitle: "Open Settings",
                        secondaryAction: { appState.navigate(to: .section(.settings)) }
                    )
                }
            }
            .padding(16)

            Divider()

            Group {
                if filteredResults.isEmpty {
                    EmptyStateView(
                        icon: "magnifyingglass",
                        title: results.isEmpty ? "No results yet" : "No results match the active filters",
                        subtitle: results.isEmpty
                            ? "Run a search or refresh the library to populate retrieval results."
                            : "Broaden the query or re-enable more source types in the discovery rail."
                    )
                } else {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 12) {
                            ForEach(filteredResults) { item in
                                searchResultCard(item)
                            }
                        }
                        .padding(16)
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var inspectorRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionHeader(title: "Inspector Rail", subtitle: "Selected result context and next actions")

                panelCard {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("Retrieval Health")
                            .font(.headline)
                        HStack(spacing: 10) {
                            metricCard(value: "\(summary.filteredCount)", label: "Visible")
                            metricCard(value: "\(summary.highConfidenceCount)", label: "Trusted")
                            metricCard(value: "\(results.filter { $0.type == .chats || $0.type == .runs }.count)", label: "Runtime")
                        }
                        Text("Use packs when a result should survive beyond the current search. Use Terminal workflows when retrieval needs deeper audit.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                if let item = selectedResult {
                    panelCard {
                        VStack(alignment: .leading, spacing: 12) {
                            HStack(alignment: .top) {
                                VStack(alignment: .leading, spacing: 6) {
                                    Text(item.title)
                                        .font(.headline)
                                    HStack(spacing: 8) {
                                        statusChip(item.type.rawValue.capitalized, color: SBLibraryCatalog.color(for: item.type))
                                        if let score = item.score {
                                            statusChip(String(format: "%.2f", score), color: .secondary)
                                        }
                                    }
                                }
                                Spacer()
                                Image(systemName: SBLibraryCatalog.icon(for: item.type))
                                    .foregroundStyle(SBLibraryCatalog.color(for: item.type))
                            }

                            Text(item.snippet)
                                .font(.body)
                                .foregroundStyle(.primary)
                                .textSelection(.enabled)

                            metaLine(label: "Source", value: item.source)
                            metaLine(label: "Updated", value: item.updatedAt.formatted(date: .abbreviated, time: .shortened))

                            HStack(spacing: 10) {
                                Button("Open") {
                                    openResult(item)
                                }
                                .buttonStyle(.borderedProminent)

                                Button("Create Pack") {
                                    Task { await createPackFromSelection(openContextPacks: true) }
                                }
                                .buttonStyle(.bordered)

                                Button("Brief") {
                                    appState.openCommandRunner(rawCommand: "sb brief \"\(item.title)\"")
                                }
                                .buttonStyle(.bordered)

                                Button("Copy Link") {
                                    DeepLinkRouter.copyLink(for: .searchResult(item.id))
                                }
                                .buttonStyle(.bordered)
                            }

                            HStack(spacing: 10) {
                                Button("Copy Result ID") {
                                    SBClipboard.copy(item.id)
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                    }
                } else {
                    EmptyStateView(
                        icon: "magnifyingglass",
                        title: "No result selected",
                        subtitle: "Select a result from the workspace to inspect source metadata and promote it into a context pack."
                    )
                }
            }
            .padding(16)
        }
        .frame(minWidth: 340, maxWidth: 400, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func searchResultCard(_ item: SBSearchResult) -> some View {
        Button {
            selectedResultId = item.id
        } label: {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .top) {
                    HStack(spacing: 10) {
                        Image(systemName: SBLibraryCatalog.icon(for: item.type))
                            .foregroundStyle(SBLibraryCatalog.color(for: item.type))
                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.title)
                                .font(.headline)
                                .foregroundStyle(.primary)
                                .lineLimit(2)
                            Text(item.source)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                    }
                    Spacer()
                    VStack(alignment: .trailing, spacing: 6) {
                        statusChip(item.type.rawValue.capitalized, color: SBLibraryCatalog.color(for: item.type))
                        if let score = item.score {
                            Text(String(format: "%.2f", score))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                Text(item.snippet)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .lineLimit(3)
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(
                        selectedResultId == item.id
                            ? Color.accentColor.opacity(0.14)
                            : Color(nsColor: .controlBackgroundColor)
                    )
            )
        }
        .buttonStyle(.plain)
    }

    private func toggle(_ type: SBSearchResultType) {
        if selectedTypes.contains(type) {
            if selectedTypes.count > 1 {
                selectedTypes.remove(type)
            }
        } else {
            selectedTypes.insert(type)
        }
    }

    private func performSearch() async {
        isSearching = true
        let fetchedResults = await store.search(query: query)
        let fetchedCommands = await store.fetchCommands()
        results = fetchedResults
        commands = fetchedCommands
        if let preferred = appState.selection.searchId, filteredResults.contains(where: { $0.id == preferred }) {
            selectedResultId = preferred
        } else if filteredResults.contains(where: { $0.id == selectedResultId }) {
            selectedResultId = selectedResultId
        } else {
            selectedResultId = filteredResults.first?.id ?? results.first?.id
        }
        isSearching = false
    }

    private func openResult(_ item: SBSearchResult) {
        switch item.type {
        case .chats:
            appState.navigate(to: .session(item.id))
        case .runs:
            appState.navigate(to: .run(item.id))
        case .docs, .decisions, .events:
            appState.openCommandRunner(rawCommand: "sb search \"\(item.source)\"")
        }
    }

    private func createPackFromSelection(openContextPacks: Bool) async {
        guard let item = selectedResult else { return }
        let pack = await store.createPackFromSearchResults(
            resultIds: [item.id],
            name: "\(item.title) Pack"
        )
        if openContextPacks {
            appState.openContextPackEditor(packId: pack.id)
        } else {
            appState.selection.packId = pack.id
        }
        appState.notifyDataChanged()
    }

    private func applySearchPresentationRequest() -> Bool {
        var triggeredSearch = false
        if let requestedQuery = appState.searchPresentation.requestedQuery {
            triggeredSearch = true
            query = requestedQuery
            Task { await performSearch() }
        }
        if appState.searchPresentation.shouldFocusQuery {
            DispatchQueue.main.async {
                isQueryFieldFocused = true
            }
        }
        appState.consumeSearchPresentationRequest(clearQuery: true)
        return triggeredSearch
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
                .frame(width: 56, alignment: .leading)
            Text(value)
                .font(.caption)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
        }
    }
}

struct SearchView_Previews: PreviewProvider {
    static var previews: some View {
        SearchView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1200, height: 760)
    }
}

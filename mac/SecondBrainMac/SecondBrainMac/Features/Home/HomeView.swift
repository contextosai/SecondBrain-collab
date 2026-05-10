import SwiftUI

struct HomeView: View {
    let store: SBStore
    @EnvironmentObject var appState: AppState

    @State private var sessions: [SBChatSession] = []
    @State private var runs: [SBRun] = []
    @State private var approvals: [SBApproval] = []
    @State private var commands: [SBCommand] = []
    @State private var packs: [SBContextPack] = []
    @State private var capabilityPrefixes: [String] = []

    private let workflowColumns = [
        GridItem(.flexible(minimum: 220), spacing: 12),
        GridItem(.flexible(minimum: 220), spacing: 12),
    ]

    private var pendingApprovals: [SBApproval] {
        approvals.filter { $0.status == .pending }
    }

    private var activeRuns: [SBRun] {
        runs.filter { $0.status == .running || $0.status == .queued }
    }

    private var availableCommandPaths: Set<String> {
        Set(commands.map { $0.path.joined(separator: " ") })
    }

    private var availableSpotlightWorkflows: [SBWorkflowShortcut] {
        SBWorkflowShortcut.architectureSpotlight
            .filter { availableCommandPaths.contains($0.expectedCommandPath) }
            .prefix(4)
            .map { $0 }
    }

    private var recentTaskResults: [SBTaskResultRecord] {
        appState.recentTaskResults(limit: 4, headsOnly: true)
    }

    private var publishedTaskSummary: SBTaskResultWorkspaceSummary {
        SBTaskResultWorkspaceSummary.derive(from: appState.recentTaskResults())
    }

    private var workspaceDigest: SBAgentWorkspaceDigest {
        SBAgentWorkspaceDigest.derive(
            mode: appState.uiMode,
            diagnostics: appState.serviceDiagnostics,
            approvals: approvals,
            runs: runs,
            results: appState.recentTaskResults()
        )
    }

    private var starterTemplates: [SBIntentPromptTemplate] {
        Array(SBIntentPromptTemplate.desktopAgent.prefix(3))
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                heroPanel

                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .top, spacing: 16) {
                        leftColumn
                        rightColumn
                    }

                    VStack(alignment: .leading, spacing: 16) {
                        leftColumn
                        rightColumn
                    }
                }
            }
            .padding(18)
        }
        .selectableTextContent()
        .task { await load() }
        .onChange(of: appState.dataRevision) { _ in
            Task { await load() }
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await load() }
        }
    }

    private var leftColumn: some View {
        VStack(alignment: .leading, spacing: 16) {
            startWorkPanel
            activeWorkPanel
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
    }

    private var rightColumn: some View {
        VStack(alignment: .leading, spacing: 16) {
            recentConversationsPanel
            toolboxPanel
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
    }

    private var heroPanel: some View {
        HStack(alignment: .top, spacing: 20) {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 12) {
                    Image("BrandLogo")
                        .resizable()
                        .interpolation(.high)
                        .frame(width: 46, height: 46)
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))

                    VStack(alignment: .leading, spacing: 4) {
                        Text("Delegate outcomes, not commands")
                            .font(.system(size: 30, weight: .bold, design: .rounded))
                        Text("SecondBrain should capture intent, reveal the plan, and leave behind receipts you can verify and resume.")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: 620, alignment: .leading)
                    }
                }

                HStack(spacing: 8) {
                    TagChip(text: appState.uiMode == .live ? "LIVE" : "MOCK")
                    TagChip(text: appState.serviceDiagnostics.daemonReachable ? "Daemon reachable" : "Daemon unavailable")
                    TagChip(text: "Provider: \(appState.resolvedChatProvider())")
                    if let model = appState.resolvedChatModel(), !model.isEmpty {
                        TagChip(text: "Model: \(model)")
                    }
                }

                Text(appState.workspacePath)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)

                HStack(alignment: .top, spacing: 10) {
                    intentChecklistRow(
                        icon: "target",
                        title: "Outcome",
                        detail: "What finished state do you want the agent to reach?"
                    )
                    intentChecklistRow(
                        icon: "line.3.horizontal.decrease.circle",
                        title: "Constraints",
                        detail: "Budget, deadlines, tone, or technical limits."
                    )
                    intentChecklistRow(
                        icon: "hand.raised",
                        title: "Boundary",
                        detail: "What the agent may execute versus only prepare."
                    )
                }

                HStack(spacing: 10) {
                    Button("New Chat") {
                        appState.beginNewChat(prefill: SBIntentPromptTemplate.desktopAgent[0].prompt)
                    }
                    .buttonStyle(.borderedProminent)

                    Button("Open Terminal") {
                        appState.navigate(to: .section(.commandRunner))
                    }
                    .buttonStyle(.bordered)

                    if !pendingApprovals.isEmpty {
                        Button("Review Approvals") {
                            appState.navigate(to: .section(.approvals))
                        }
                        .buttonStyle(.bordered)
                    } else if let run = activeRuns.first {
                        Button("Open Active Run") {
                            appState.navigate(to: .run(run.id))
                        }
                        .buttonStyle(.bordered)
                    } else if let result = recentTaskResults.first {
                        Button("Open Latest Receipt") {
                            appState.openTaskResult(result)
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }

            Spacer(minLength: 12)

            digestPanel
                .frame(width: 360, alignment: .leading)
        }
        .padding(22)
        .background(
            LinearGradient(
                colors: [
                    Color.accentColor.opacity(0.16),
                    Color.blue.opacity(0.10),
                    Color.secondary.opacity(0.05),
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
        )
        .clipShape(RoundedRectangle(cornerRadius: 26, style: .continuous))
    }

    private var digestPanel: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Current delegation posture")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)

            Text(workspaceDigest.title)
                .font(.title3.weight(.semibold))

            Text(workspaceDigest.subtitle)
                .font(.subheadline)
                .foregroundStyle(.secondary)

            digestDetailRow(label: "Next step", value: workspaceDigest.nextActionTitle, supporting: workspaceDigest.nextActionSubtitle)
            digestDetailRow(label: "Contract", value: workspaceDigest.contractText, supporting: nil)
            digestDetailRow(label: "Verify", value: workspaceDigest.verificationText, supporting: nil)
            digestDetailRow(label: "Safety", value: workspaceDigest.frictionText, supporting: workspaceDigest.salvageText)
        }
        .padding(16)
        .background(Color.white.opacity(0.42))
        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
    }

    private var startWorkPanel: some View {
        surfacePanel {
            SectionHeader(
                title: "Start Work",
                subtitle: "Pick a scaffold, reuse prior context, and get into a live thread quickly."
            )

            Text("A usable agent should not demand a perfect prompt from a blank canvas. Start from a recognizable pattern and let the system clarify the missing parts.")
                .font(.subheadline)
                .foregroundStyle(.secondary)

            ForEach(starterTemplates) { template in
                Button {
                    appState.beginNewChat(prefill: template.prompt)
                } label: {
                    HStack(alignment: .top, spacing: 12) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(template.title)
                                .font(.subheadline.weight(.semibold))
                            Text(template.subtitle)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(3)
                        }

                        Spacer(minLength: 10)

                        Image(systemName: "arrow.up.right")
                            .foregroundStyle(.secondary)
                    }
                    .padding(14)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.secondary.opacity(0.05))
                    .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
                }
                .buttonStyle(.plain)
            }

            HStack(spacing: 10) {
                memorySignal(title: "Threads", value: "\(sessions.count)", detail: sessions.first?.title ?? "No conversations yet")
                memorySignal(title: "Context Packs", value: "\(packs.count)", detail: packs.first?.name ?? "No saved working set")
                memorySignal(title: "Receipts", value: "\(publishedTaskSummary.totalCount)", detail: publishedTaskSummary.latestTitle ?? "No delivered result yet")
            }
        }
    }

    private var activeWorkPanel: some View {
        surfacePanel {
            SectionHeader(
                title: "Active Work",
                subtitle: "See what is blocked, what is running, and what should be verified next."
            )

            VStack(alignment: .leading, spacing: 8) {
                Text(workspaceDigest.title)
                    .font(.headline)
                Text(workspaceDigest.subtitle)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }

            orchestrationLine(title: "Current contract", value: workspaceDigest.contractText)
            orchestrationLine(title: "Verification", value: workspaceDigest.verificationText)
            orchestrationLine(title: "Deliberate friction", value: workspaceDigest.frictionText)
            if let salvageText = workspaceDigest.salvageText {
                orchestrationLine(title: "Salvage value", value: salvageText)
            }

            HStack(spacing: 8) {
                if let firstApproval = pendingApprovals.first {
                    Button("Review \(pendingApprovals.count) Approval\(pendingApprovals.count == 1 ? "" : "s")") {
                        appState.navigate(to: .approval(firstApproval.id))
                    }
                    .buttonStyle(.borderedProminent)
                } else if let activeRun = activeRuns.first {
                    Button("Inspect Active Run") {
                        appState.navigate(to: .run(activeRun.id))
                    }
                    .buttonStyle(.borderedProminent)
                } else if let latestResult = recentTaskResults.first {
                    Button("Open Latest Receipt") {
                        appState.openTaskResult(latestResult)
                    }
                    .buttonStyle(.borderedProminent)
                } else {
                    Button("Start a Guided Chat") {
                        appState.beginNewChat(prefill: SBIntentPromptTemplate.desktopAgent[1].prompt)
                    }
                    .buttonStyle(.borderedProminent)
                }

                Button("Open Terminal") {
                    appState.navigate(to: .section(.commandRunner))
                }
                .buttonStyle(.bordered)
            }

            if !pendingApprovals.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Approval queue")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)

                    ForEach(Array(pendingApprovals.prefix(3))) { approval in
                        Button {
                            appState.navigate(to: .approval(approval.id))
                        } label: {
                            HStack(alignment: .top, spacing: 10) {
                                Image(systemName: "checkmark.shield")
                                    .foregroundStyle(.orange)
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(approval.title)
                                        .font(.subheadline.weight(.semibold))
                                    Text(approval.previewText)
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                        .lineLimit(2)
                                }
                                Spacer()
                                TagChip(text: approval.riskLevel.rawValue.capitalized)
                            }
                            .padding(12)
                            .background(Color.orange.opacity(0.10))
                            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                        }
                        .buttonStyle(.plain)
                    }
                }
            } else if !activeRuns.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Active work")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)

                    ForEach(Array(activeRuns.prefix(3))) { run in
                        Button {
                            appState.navigate(to: .run(run.id))
                        } label: {
                            HStack(spacing: 10) {
                                StatusPill(status: run.status)
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(run.title)
                                        .font(.subheadline.weight(.semibold))
                                        .lineLimit(2)
                                    Text(run.startedAt.formatted(date: .abbreviated, time: .shortened))
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                            }
                            .padding(12)
                            .background(Color.blue.opacity(0.08))
                            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
    }

    private var recentConversationsPanel: some View {
        surfacePanel {
            SectionHeader(
                title: "Recent Threads",
                subtitle: "Resume a useful conversation instead of restating the job."
            )

            if sessions.isEmpty {
                Text("No conversations yet. Start a guided chat to create the first durable thread.")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(Array(sessions.prefix(4))) { session in
                    Button {
                        appState.navigate(to: .session(session.id))
                    } label: {
                        HStack(alignment: .top, spacing: 10) {
                            Image(systemName: "bubble.left.and.bubble.right")
                                .foregroundStyle(.blue)
                            VStack(alignment: .leading, spacing: 4) {
                                Text(session.title)
                                    .font(.subheadline.weight(.semibold))
                                    .lineLimit(2)
                                Text(session.updatedAt.formatted(date: .abbreviated, time: .shortened))
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Text(session.modelName)
                                    .font(.caption2)
                                    .foregroundStyle(.tertiary)
                            }
                            Spacer()
                        }
                        .padding(12)
                        .background(Color.secondary.opacity(0.08))
                        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private var toolboxPanel: some View {
        surfacePanel {
            SectionHeader(
                title: "Correct & Recover",
                subtitle: "Use direct tools when the agent needs correction, inspection, or recovery."
            )

            HStack(spacing: 8) {
                Button("Terminal") {
                    appState.navigate(to: .section(.commandRunner))
                }
                .buttonStyle(.borderedProminent)

                Button("Runs") {
                    appState.navigate(to: .section(.runs))
                }
                .buttonStyle(.bordered)

                Button("Search") {
                    appState.openSearch()
                }
                .buttonStyle(.bordered)

                Button("Context Packs") {
                    appState.navigate(to: .section(.contextPacks))
                }
                .buttonStyle(.bordered)
            }

            if !recentTaskResults.isEmpty {
                Divider()

                Text("Latest receipts")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)

                ForEach(recentTaskResults.prefix(2)) { result in
                    Button {
                        appState.openTaskResult(result)
                    } label: {
                        HStack(alignment: .top, spacing: 10) {
                            Image(systemName: "checkmark.seal")
                                .foregroundStyle(.mint)
                            VStack(alignment: .leading, spacing: 4) {
                                Text(result.title)
                                    .font(.subheadline.weight(.semibold))
                                    .lineLimit(2)
                                Text(result.summaryText)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }
                            Spacer()
                        }
                        .padding(12)
                        .background(Color.mint.opacity(0.10))
                        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                    }
                    .buttonStyle(.plain)
                }
            }

            if !availableSpotlightWorkflows.isEmpty {
                LazyVGrid(columns: workflowColumns, alignment: .leading, spacing: 12) {
                    ForEach(availableSpotlightWorkflows) { workflow in
                        VStack(alignment: .leading, spacing: 10) {
                            Text(workflow.title)
                                .font(.subheadline.weight(.semibold))
                            Text(workflow.subtitle)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(3)
                            Text(workflow.command)
                                .font(.system(.caption, design: .monospaced))
                                .foregroundStyle(.tertiary)
                                .lineLimit(2)
                            Button("Open Workflow") {
                                appState.openCommandRunner(
                                    path: workflow.expectedCommandPath,
                                    rawCommand: workflow.command,
                                    originTitle: workflow.title,
                                    originSubtitle: workflow.subtitle
                                )
                            }
                            .buttonStyle(.bordered)
                        }
                        .padding(14)
                        .frame(maxWidth: .infinity, alignment: .topLeading)
                        .background(Color.accentColor.opacity(0.08))
                        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
                    }
                }
            }

            if !capabilityPrefixes.isEmpty {
                Divider()

                Text("CLI capability shortcuts")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)

                FlowLayout(items: capabilityPrefixes.prefix(8).map { $0 }, spacing: 8) { capability in
                    Button(capabilityLabel(for: capability)) {
                        appState.openCommandRunner(path: "sb \(capability)", rawCommand: "sb \(capability)")
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
    }

    private func intentChecklistRow(icon: String, title: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title, systemImage: icon)
                .font(.caption.weight(.semibold))
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(3)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.white.opacity(0.36))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func digestDetailRow(label: String, value: String, supporting: String?) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.subheadline)
            if let supporting, !supporting.isEmpty {
                Text(supporting)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func surfacePanel<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 14, content: content)
            .padding(18)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.secondary.opacity(0.06))
            .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
    }

    private func memorySignal(title: String, value: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.title3.weight(.semibold))
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(2)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.secondary.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func orchestrationLine(title: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.subheadline)
                .foregroundStyle(.primary)
        }
    }

    private func load() async {
        sessions = await store.fetchChatSessions()
        runs = await store.fetchRuns()
        approvals = await store.fetchApprovals()
        commands = await store.fetchCommands()
        packs = await store.fetchContextPacks()
        capabilityPrefixes = SBCommandCatalog.discoverCapabilityPrefixes(from: commands)
    }

    private func capabilityLabel(for prefix: String) -> String {
        SBCommandCatalog.capabilityLabel(for: prefix)
    }
}

private struct FlowLayout<Item: Hashable, Content: View>: View {
    let items: [Item]
    let spacing: CGFloat
    @ViewBuilder let content: (Item) -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: spacing) {
            ForEach(chunkedItems, id: \.self) { row in
                HStack(spacing: spacing) {
                    ForEach(row, id: \.self, content: content)
                    Spacer(minLength: 0)
                }
            }
        }
    }

    private var chunkedItems: [[Item]] {
        stride(from: 0, to: items.count, by: 3).map { index in
            Array(items[index..<min(index + 3, items.count)])
        }
    }
}

struct HomeView_Previews: PreviewProvider {
    static var previews: some View {
        HomeView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1440, height: 900)
    }
}

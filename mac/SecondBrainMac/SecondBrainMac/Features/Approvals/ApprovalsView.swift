import SwiftUI
#if os(macOS)
import AppKit
#endif

struct ApprovalsView: View {
    let store: SBStore
    @EnvironmentObject var appState: AppState

    @State private var approvals: [SBApproval] = []
    @State private var selectedApprovalId: String?
    @State private var decisionComment: String = ""
    @State private var approvalScope: String = "person"
    @State private var persistRule = false
    @State private var commands: [SBCommand] = []

    private var selectedApproval: SBApproval? {
        approvals.first(where: { $0.id == selectedApprovalId })
    }

    private var selectedScopeDescription: String? {
        guard let approval = selectedApproval else { return nil }
        return scopeOptions(for: approval).first(where: { $0.value == approvalScope })?.description
    }

    private var summary: SBApprovalWorkspaceSummary {
        SBApprovalWorkspaceSummary.derive(from: approvals)
    }

    private var approvalDecisionDigest: SBApprovalDecisionDigest? {
        guard let approval = selectedApproval else { return nil }
        return SBApprovalDecisionDigest.derive(
            approval: approval,
            recoveryContext: recoveryContext(for: approval),
            runnableCommand: SBSupervisionCatalog.runnableCommand(for: approval)
        )
    }

    private var supervisionWorkflows: [SBWorkflowShortcut] {
        SBSupervisionCatalog.supervisionWorkflows(from: commands)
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
            inboxRail

            approvalWorkspace

            actionRail
        }
        .selectableTextContent()
        .task { await reload() }
        .onChange(of: selectedApprovalId) { newValue in
            appState.selection.approvalId = newValue
            resetDecisionDraft(for: selectedApproval)
        }
        .onChange(of: appState.selection.approvalId) { newValue in
            guard let newValue, selectedApprovalId != newValue else { return }
            selectedApprovalId = newValue
            resetDecisionDraft(for: approvals.first(where: { $0.id == newValue }))
        }
        .onChange(of: appState.storeRevision) { _ in
            Task { await reload() }
        }
        .onChange(of: appState.dataRevision) { _ in
            Task { await reload() }
        }
    }

    private var inboxRail: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                SectionHeader(title: "Blocked Work", subtitle: "Pending approval requests across chat, commands, and automation")
                Spacer()
                Button("Refresh") {
                    Task { await reload() }
                }
                .buttonStyle(.bordered)
            }

            panelCard {
                HStack(spacing: 10) {
                    metricCard(value: "\(summary.pendingCount)", label: "Pending")
                    metricCard(value: "\(summary.highRiskCount)", label: "High Risk")
                    metricCard(value: "\(summary.commandBackedCount)", label: "Runnable")
                }
                if approvals.isEmpty {
                    Text("No blocked work is waiting for review.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    Text("Queue is ordered by freshness. High-risk requests stay visible with runnable command context where possible.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Group {
                if approvals.isEmpty {
                    EmptyStateView(
                        icon: "checkmark.shield",
                        title: "No pending approvals",
                        subtitle: "Side-effecting commands, automations, and chat actions will show up here when they need consent."
                    )
                } else {
                    List(selection: $selectedApprovalId) {
                        ForEach(approvals) { approval in
                            approvalRow(approval)
                                .tag(Optional(approval.id))
                                .listRowInsets(EdgeInsets(top: 6, leading: 0, bottom: 6, trailing: 0))
                                .listRowBackground(Color.clear)
                        }
                    }
                    .listStyle(.plain)
                    .scrollContentBackground(.hidden)
                    .background(Color.clear)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .padding(16)
        .frame(minWidth: 300, maxWidth: 340, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var approvalWorkspace: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                if let workspaceNotice {
                    WorkspaceNoticeCard(
                        notice: workspaceNotice,
                        primaryActionTitle: "Retry Refresh",
                        primaryAction: { Task { await reload() } },
                        secondaryActionTitle: "Open Settings",
                        secondaryAction: { appState.navigate(to: .section(.settings)) }
                    )
                }

                if let approval = selectedApproval {
                    approvalHeaderCard(approval)
                }
            }
            .padding(16)

            Divider()

            Group {
                if let approval = selectedApproval {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 16) {
                            if let approvalDecisionDigest {
                                decisionGuideCard(approvalDecisionDigest)
                            }
                            if let recoveryContext = recoveryContext(for: approval) {
                                recoveryContextCard(recoveryContext)
                            }
                            previewCard(for: approval)
                            decisionPanel(for: approval, digest: approvalDecisionDigest)
                        }
                        .padding(16)
                    }
                } else {
                    EmptyStateView(
                        icon: "checkmark.shield",
                        title: approvals.isEmpty ? "No active approval review" : "Select an approval request",
                        subtitle: approvals.isEmpty
                            ? "The workspace will stay clear until a side-effect needs confirmation."
                            : "Choose a request from the blocked-work rail to inspect impact and resolve it."
                    )
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .underPageBackgroundColor))
    }

    private var actionRail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionHeader(title: "Decision Rail", subtitle: "Metadata, command context, and operational follow-ups")

                if let approval = selectedApproval {
                    if let approvalDecisionDigest {
                        clarificationCard(approvalDecisionDigest)
                    }
                    metadataCard(for: approval)
                    commandContextCard(for: approval)

                    if !supervisionWorkflows.isEmpty {
                        workflowsCard
                    }
                } else {
                    panelCard {
                        Text("No approval selected")
                            .font(.headline)
                        Text("Pick a blocked action from the queue to inspect side effects, copy identifiers, or open recovery tooling.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .padding(16)
        }
        .frame(minWidth: 340, maxWidth: 390, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func approvalHeaderCard(_ approval: SBApproval) -> some View {
        panelCard {
            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        Image(systemName: "checkmark.shield")
                            .foregroundStyle(riskColor(for: approval.riskLevel))
                        Text(approval.displayText ?? approval.title)
                            .font(.title2.weight(.semibold))
                    }

                    Text(approval.previewText)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)

                    HStack(spacing: 8) {
                        capsuleLabel(approval.status.rawValue.capitalized, color: .secondary)
                        capsuleLabel(approval.riskLevel.rawValue.replacingOccurrences(of: "_", with: " ").capitalized, color: riskColor(for: approval.riskLevel))
                        if let sourceLabel = approval.sourceLabel, !sourceLabel.isEmpty {
                            capsuleLabel(sourceLabel.replacingOccurrences(of: "_", with: " ").capitalized, color: .blue)
                        }
                    }
                }

                Spacer(minLength: 0)

                VStack(alignment: .trailing, spacing: 10) {
                    metricCard(value: approval.createdAt.formatted(date: .omitted, time: .shortened), label: "Received")
                    metricCard(value: SBSupervisionCatalog.runnableCommand(for: approval) == nil ? "No" : "Yes", label: "Openable")
                }
            }
        }
    }

    private func recoveryContextCard(_ context: SBApprovalRecoveryContext) -> some View {
        panelCard {
            SectionHeader(title: "Recovery Context", subtitle: "Why this request interrupted active work")
            Text(context.title)
                .font(.headline)
            Text(context.subtitle)
                .font(.caption)
                .foregroundStyle(.secondary)
            if let command = context.command, !command.isEmpty {
                Text(command)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
            }
        }
    }

    private func previewCard(for approval: SBApproval) -> some View {
        panelCard {
            SectionHeader(title: approval.previewTitle ?? "Impact Preview", subtitle: approval.id)
            Text(approval.previewText)
                .frame(maxWidth: .infinity, alignment: .leading)
            if let effect = approval.effect, !effect.isEmpty {
                metadataLine(label: "Effect", value: effect)
            }
            if let reason = approval.reason, !reason.isEmpty {
                metadataLine(label: "Reason", value: reason)
            }
            if let command = approval.command, !command.isEmpty {
                metadataLine(label: "Command", value: command)
            }
            if let cwd = approval.workingDirectory, !cwd.isEmpty {
                metadataLine(label: "Working Directory", value: cwd)
            }
            DiffViewer(text: approval.diffText ?? "")
        }
    }

    private func decisionGuideCard(_ digest: SBApprovalDecisionDigest) -> some View {
        panelCard {
            SectionHeader(title: "Decision Guide", subtitle: "Why this surfaced now and how to review it")

            VStack(alignment: .leading, spacing: 8) {
                guideLine(title: digest.urgencyTitle, detail: digest.urgencyDetail)
                guideLine(title: "Why Now", detail: digest.whyNowText)
                guideLine(title: "Recommendation", detail: digest.recommendationText)
            }
        }
    }

    private func decisionPanel(for approval: SBApproval, digest: SBApprovalDecisionDigest?) -> some View {
        panelCard {
            SectionHeader(
                title: "Resolve Request",
                subtitle: digest?.recommendationText ?? "Choose scope, persistence, and final decision"
            )

            if let digest {
                Text(digest.uncertaintyText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Picker("Policy Scope", selection: $approvalScope) {
                ForEach(scopeOptions(for: approval)) { option in
                    Text(option.label).tag(option.value)
                }
            }
            .pickerStyle(.segmented)

            if let selectedScopeDescription, !selectedScopeDescription.isEmpty {
                Text(selectedScopeDescription)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Toggle("Save reusable rule", isOn: $persistRule)
                .disabled(!approval.persistRuleSupported)

            if !approval.persistRuleSupported {
                Text("Reusable rules are unavailable because this request does not expose a stable approval pattern.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            TextField("Optional local decision note", text: $decisionComment, axis: .vertical)
                .textFieldStyle(.roundedBorder)

            if let digest {
                Text(digest.deferText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            HStack(spacing: 10) {
                Button(persistRule ? allowButtonTitle(for: approval) : "Approve Once") {
                    Task { await resolve(approval: approval, status: .approved) }
                }
                .buttonStyle(.borderedProminent)

                Button("Deny") {
                    Task { await resolve(approval: approval, status: .denied) }
                }
                .buttonStyle(.bordered)

                if let command = SBSupervisionCatalog.runnableCommand(for: approval) {
                    Button("Open Terminal") {
                        appState.openCommandRunner(rawCommand: command)
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
    }

    private func clarificationCard(_ digest: SBApprovalDecisionDigest) -> some View {
        panelCard {
            SectionHeader(title: "Clarify Before Approving", subtitle: digest.uncertaintyText)

            ForEach(digest.clarificationItems) { item in
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.title)
                        .font(.subheadline.weight(.semibold))
                    Text(item.detail)
                        .font(item.id.hasSuffix(":command") ? .system(.caption, design: .monospaced) : .caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
            }

            Text(digest.deferText)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private func metadataCard(for approval: SBApproval) -> some View {
        panelCard {
            SectionHeader(title: "Metadata", subtitle: "Identifiers, state, and clipboard-friendly references")
            metadataLine(label: "Approval ID", value: approval.id)
            metadataLine(label: "Created", value: approval.createdAt.formatted(date: .abbreviated, time: .shortened))
            metadataLine(label: "Status", value: approval.status.rawValue.capitalized)
            metadataLine(label: "Risk", value: approval.riskLevel.rawValue.replacingOccurrences(of: "_", with: " ").capitalized)
            metadataLine(label: "Policy Scope", value: approvalScope.capitalized)
            metadataLine(label: "Persist Rule", value: persistRule ? "Yes" : "No")
            if let pattern = approval.pattern, !pattern.isEmpty {
                metadataLine(label: "Pattern", value: pattern)
            }
            if let backgroundSessionId = approval.backgroundSessionId, !backgroundSessionId.isEmpty {
                metadataLine(label: "Background Session", value: backgroundSessionId)
            }
            if let toolId = approval.toolId, !toolId.isEmpty {
                metadataLine(label: "External Tool", value: toolId)
            }
            if let sourceLabel = approval.sourceLabel, !sourceLabel.isEmpty {
                metadataLine(label: "Source", value: sourceLabel)
            }

            HStack(spacing: 8) {
                Button("Copy Deep Link") {
                    DeepLinkRouter.copyLink(for: .approval(approval.id))
                }
                .buttonStyle(.bordered)

                Button("Copy Approval ID") {
                    SBClipboard.copy(approval.id)
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private func commandContextCard(for approval: SBApproval) -> some View {
        panelCard {
            SectionHeader(title: "Command Context", subtitle: "Runnable command, rationale, and side-effect framing")

            if let command = SBSupervisionCatalog.runnableCommand(for: approval) {
                Text(command)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)

                Button("Copy Command") {
                    SBClipboard.copy(command)
                }
                .buttonStyle(.bordered)
            } else {
                Text("No runnable command was attached to this request.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            if let reason = approval.reason, !reason.isEmpty {
                metadataLine(label: "Reason", value: reason)
            }
            if let effect = approval.effect, !effect.isEmpty {
                metadataLine(label: "Effect", value: effect)
            }
            if let chatMessage = approval.chatMessage, !chatMessage.isEmpty {
                metadataLine(label: "Chat Request", value: chatMessage)
            }
            if let goal = approval.goal, !goal.isEmpty {
                metadataLine(label: "Goal", value: goal)
            }
            if let chatProvider = approval.chatProvider, !chatProvider.isEmpty {
                metadataLine(label: "Provider", value: chatProvider)
            }
            if let chatModel = approval.chatModel, !chatModel.isEmpty {
                metadataLine(label: "Model", value: chatModel)
            }
            if !decisionComment.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                metadataLine(label: "Local Note", value: decisionComment)
            }
            if let rawPayloadJSON = approval.rawPayloadJSON, !rawPayloadJSON.isEmpty {
                Divider()
                Text(rawPayloadJSON)
                    .font(.system(.caption2, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
    }

    private var workflowsCard: some View {
        panelCard {
            SectionHeader(title: "Follow-up Workflows", subtitle: "Operational tools for resolving the underlying issue")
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

    private func approvalRow(_ approval: SBApproval) -> some View {
        let isSelected = approval.id == selectedApprovalId

        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(approval.title)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(2)
                    Text(approval.createdAt.formatted(date: .abbreviated, time: .shortened))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                capsuleLabel(
                    approval.riskLevel.rawValue.replacingOccurrences(of: "_", with: " ").capitalized,
                    color: riskColor(for: approval.riskLevel)
                )
            }

            if let sourceLabel = approval.sourceLabel, !sourceLabel.isEmpty {
                Text(sourceLabel.replacingOccurrences(of: "_", with: " ").capitalized)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }
        }
        .padding(12)
        .background(isSelected ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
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

    private func capsuleLabel(_ value: String, color: Color) -> some View {
        Text(value)
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(color.opacity(0.14))
            .foregroundStyle(color)
            .clipShape(Capsule())
    }

    private func metadataLine(label: String, value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            Text(value)
                .font(.caption.weight(.medium))
                .multilineTextAlignment(.trailing)
                .textSelection(.enabled)
        }
    }

    private func guideLine(title: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.subheadline.weight(.semibold))
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
        }
    }

    private func riskColor(for risk: SBRiskLevel) -> Color {
        switch risk {
        case .readOnly:
            return .secondary
        case .low:
            return .blue
        case .medium:
            return .orange
        case .high:
            return .red
        }
    }

    private func reload() async {
        approvals = await store.fetchApprovals().filter { $0.status == .pending }
        commands = await store.fetchCommands()
        if let preferred = appState.selection.approvalId, approvals.contains(where: { $0.id == preferred }) {
            selectedApprovalId = preferred
        } else if let current = selectedApprovalId, approvals.contains(where: { $0.id == current }) {
            selectedApprovalId = current
        } else {
            selectedApprovalId = approvals.first?.id
        }
    }

    private func resolve(approval: SBApproval, status: SBApprovalStatus) async {
        await store.setApproval(
            id: approval.id,
            status: status,
            scope: approvalScope,
            persistRule: persistRule
        )
        if appState.approvalRecoveryContext?.requestId == approval.id {
            appState.approvalRecoveryContext = nil
        }
        decisionComment = ""
        await reload()
        appState.notifyDataChanged()
    }

    private func resetDecisionDraft(for approval: SBApproval?) {
        decisionComment = ""
        approvalScope = defaultApprovalScope(for: approval)
        persistRule = false
    }

    private func recoveryContext(for approval: SBApproval) -> SBApprovalRecoveryContext? {
        guard let context = appState.approvalRecoveryContext, context.requestId == approval.id else {
            return nil
        }
        return context
    }

    private func scopeOptions(for approval: SBApproval) -> [SBApprovalScopeOption] {
        if !approval.ruleScopeOptions.isEmpty {
            return approval.ruleScopeOptions
        }
        return [
            SBApprovalScopeOption(value: "agent", label: "Agent", description: "Future matching requests from this agent only."),
            SBApprovalScopeOption(value: "person", label: "Person", description: "Future matching requests for this operator only."),
            SBApprovalScopeOption(value: "global", label: "Global", description: "Future matching requests from any agent or person."),
        ]
    }

    private func defaultApprovalScope(for approval: SBApproval?) -> String {
        let options = approval.map { scopeOptions(for: $0) } ?? []
        return approval?.defaultRuleScope ?? options.first?.value ?? "person"
    }

    private func allowButtonTitle(for approval: SBApproval) -> String {
        let label = scopeOptions(for: approval).first(where: { $0.value == approvalScope })?.label.lowercased() ?? approvalScope
        return "Allow for \(label)"
    }
}

struct ApprovalsView_Previews: PreviewProvider {
    static var previews: some View {
        ApprovalsView(store: MockStore())
            .environmentObject(AppState())
            .frame(width: 1280, height: 760)
    }
}

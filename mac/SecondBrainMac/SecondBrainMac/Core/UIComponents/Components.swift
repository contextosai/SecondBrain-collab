import SwiftUI
#if os(macOS)
import AppKit
#endif

extension View {
    @ViewBuilder
    func selectableTextContent() -> some View {
#if os(macOS)
        self.textSelection(.enabled)
#else
        self
#endif
    }
}

struct BannerView: View {
    let banner: SBConnectivityBanner
    let retryAction: (() -> Void)?

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: icon)
            Text(banner.message)
                .font(.subheadline)
                .textSelection(.enabled)
            Spacer()
            if let retryAction {
                Button("Retry", action: retryAction)
            }
        }
        .padding(10)
        .background(color.opacity(0.15))
        .foregroundStyle(color)
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .selectableTextContent()
    }

    private var color: Color {
        switch banner.level {
        case .info: return .blue
        case .warning: return .orange
        case .error: return .red
        }
    }

    private var icon: String {
        switch banner.level {
        case .info: return "info.circle"
        case .warning: return "exclamationmark.triangle"
        case .error: return "xmark.octagon"
        }
    }
}

struct WorkspaceNoticeCard: View {
    let notice: SBWorkspaceNotice
    var primaryActionTitle: String?
    var primaryAction: (() -> Void)?
    var primaryActionDisabled: Bool = false
    var secondaryActionTitle: String?
    var secondaryAction: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: notice.symbolName)
                    .foregroundStyle(color)
                    .frame(width: 20, height: 20)

                VStack(alignment: .leading, spacing: 4) {
                    Text(notice.title)
                        .font(.subheadline.weight(.semibold))
                    Text(notice.subtitle)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer(minLength: 0)
            }

            if let detail = notice.detail, !detail.isEmpty {
                Text(detail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }

            if primaryActionTitle != nil || secondaryActionTitle != nil {
                HStack(spacing: 8) {
                    if let primaryActionTitle, let primaryAction {
                        Button(primaryActionTitle, action: primaryAction)
                            .buttonStyle(.borderedProminent)
                            .disabled(primaryActionDisabled)
                    }

                    if let secondaryActionTitle, let secondaryAction {
                        Button(secondaryActionTitle, action: secondaryAction)
                            .buttonStyle(.bordered)
                    }
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(color.opacity(0.08))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(color.opacity(0.2), lineWidth: 1)
        )
        .selectableTextContent()
    }

    private var color: Color {
        switch notice.level {
        case .info: return .blue
        case .warning: return .orange
        case .error: return .red
        }
    }
}

struct EmptyStateView: View {
    let icon: String
    let title: String
    let subtitle: String
    var actionTitle: String?
    var primaryAction: (() -> Void)?

    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 30))
                .foregroundStyle(.secondary)
            Text(title)
                .font(.headline)
                .textSelection(.enabled)
            Text(subtitle)
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
                .textSelection(.enabled)
            if let actionTitle, let primaryAction {
                Button(actionTitle, action: primaryAction)
                    .buttonStyle(.borderedProminent)
            }
        }
        .padding(30)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .selectableTextContent()
    }
}

struct TagChip: View {
    let text: String

    var body: some View {
        Text(text)
            .font(.caption)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(Color.secondary.opacity(0.15))
            .clipShape(Capsule())
            .selectableTextContent()
    }
}

struct ContextChip: View {
    let text: String

    var body: some View {
        Text(text)
            .font(.caption)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(Color.blue.opacity(0.15))
            .clipShape(Capsule())
            .selectableTextContent()
    }
}

struct StatusPill: View {
    let status: SBRunStatus

    var body: some View {
        Text(status.rawValue.capitalized)
            .font(.caption.weight(.semibold))
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(color.opacity(0.16))
            .foregroundStyle(color)
            .clipShape(Capsule())
            .selectableTextContent()
    }

    private var color: Color {
        switch status {
        case .queued: return .secondary
        case .running: return .blue
        case .completed: return .green
        case .failed: return .red
        case .canceled: return .orange
        }
    }
}

struct SectionHeader: View {
    let title: String
    let subtitle: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.title3.weight(.semibold))
                .textSelection(.enabled)
            if let subtitle {
                Text(subtitle)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .selectableTextContent()
    }
}

struct SplitListRow: View {
    let title: String
    let subtitle: String
    var trailing: String?

    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 4) {
                Text(title)
                    .textSelection(.enabled)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
            Spacer()
            if let trailing {
                Text(trailing)
                    .font(.caption)
                    .foregroundStyle(.tertiary)
                    .textSelection(.enabled)
            }
        }
        .padding(.vertical, 4)
        .selectableTextContent()
    }
}

struct DiffViewer: View {
    let text: String

    var body: some View {
        ScrollView([.vertical, .horizontal]) {
            Text(text.isEmpty ? "No diff available." : text)
                .font(.system(.body, design: .monospaced))
                .fixedSize(horizontal: true, vertical: false)
                .frame(maxWidth: .infinity, alignment: .topLeading)
                .padding()
                .textSelection(.enabled)
        }
        .scrollIndicators(.visible, axes: [.vertical, .horizontal])
        .background(Color.secondary.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

enum SBWorkspaceFileActions {
    static func directoryExists(path: String) -> Bool {
        var isDirectory: ObjCBool = false
        let exists = FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory)
        return exists && isDirectory.boolValue
    }

    static func fileExists(path: String) -> Bool {
        var isDirectory: ObjCBool = false
        let exists = FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory)
        return exists && !isDirectory.boolValue
    }

    static func openDirectory(path: String) {
#if os(macOS)
        let url = URL(fileURLWithPath: path)
        NSWorkspace.shared.open(url)
#endif
    }

    static func openFile(path: String) {
#if os(macOS)
        let url = URL(fileURLWithPath: path)
        NSWorkspace.shared.open(url)
#endif
    }

    static func copyPath(_ path: String) {
        SBClipboard.copy(path)
    }

    static func exists(_ file: SBRunChangedFile, workspacePath: String) -> Bool {
        FileManager.default.fileExists(atPath: file.absolutePath(workspacePath: workspacePath))
    }

    static func open(_ file: SBRunChangedFile, workspacePath: String) {
#if os(macOS)
        let url = URL(fileURLWithPath: file.absolutePath(workspacePath: workspacePath))
        NSWorkspace.shared.open(url)
#endif
    }

    static func reveal(_ file: SBRunChangedFile, workspacePath: String) {
#if os(macOS)
        let url = URL(fileURLWithPath: file.absolutePath(workspacePath: workspacePath))
        NSWorkspace.shared.activateFileViewerSelecting([url])
#endif
    }

    static func copyPath(_ file: SBRunChangedFile, workspacePath: String) {
        copyPath(file.absolutePath(workspacePath: workspacePath))
    }

    static func gitDiffCommand(for path: String) -> String {
        "git diff -- \(shellQuote(path))"
    }

    static func gitAddCommand(for path: String) -> String {
        "git add -- \(shellQuote(path))"
    }

    static func gitAddCommand(for paths: [String]) -> String {
        let normalizedPaths = paths
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        guard !normalizedPaths.isEmpty else { return "git add --all" }
        return "git add -- " + normalizedPaths.map(shellQuote).joined(separator: " ")
    }

    static func gitRestoreCommand(for path: String) -> String {
        "git restore --source=HEAD -- \(shellQuote(path))"
    }

    static func gitUnstageCommand(for path: String) -> String {
        "git restore --staged -- \(shellQuote(path))"
    }

    static func gitRestoreWorkTreeCommand(for path: String) -> String {
        "git restore -- \(shellQuote(path))"
    }

    static func gitCommitCommand(message: String = "Review agent task edits") -> String {
        "git commit -m \(shellQuote(message))"
    }

    static func shellQuote(_ value: String) -> String {
        if value.range(of: #"[^A-Za-z0-9._/@\-]"#, options: .regularExpression) == nil {
            return value
        }
        return "'" + value.replacingOccurrences(of: "'", with: "'\"'\"'") + "'"
    }
}

struct SBWorkspaceReviewAction: Identifiable, Equatable {
    enum Kind: Equatable {
        case workspaceStatus
        case reviewSelectedDiff
        case acceptSelectedEdit
        case rejectSelectedEdit
        case acceptReviewedEdits
        case draftCommit
    }

    var id: String { "\(kindLabel):\(rawCommand)" }
    let kind: Kind
    let title: String
    let subtitle: String
    let rawCommand: String
    let expectedPath: String?

    private var kindLabel: String {
        switch kind {
        case .workspaceStatus:
            return "workspace_status"
        case .reviewSelectedDiff:
            return "review_selected_diff"
        case .acceptSelectedEdit:
            return "accept_selected_edit"
        case .rejectSelectedEdit:
            return "reject_selected_edit"
        case .acceptReviewedEdits:
            return "accept_reviewed_edits"
        case .draftCommit:
            return "draft_commit"
        }
    }
}

enum SBWorkspaceReviewActions {
    static func derive(summary: SBRunCodeReviewSummary, selectedFile: SBRunChangedFile?) -> [SBWorkspaceReviewAction] {
        guard summary.hasChanges else {
            return [
                SBWorkspaceReviewAction(
                    kind: .workspaceStatus,
                    title: "Open Git Status",
                    subtitle: "Inspect the workspace before the task produces reviewable edits",
                    rawCommand: "git status --short",
                    expectedPath: "git status"
                ),
            ]
        }

        var actions = [
            SBWorkspaceReviewAction(
                kind: .workspaceStatus,
                title: "Open Git Status",
                subtitle: "Inspect pending workspace changes before accepting or committing task edits",
                rawCommand: "git status --short",
                expectedPath: "git status"
            ),
        ]

        if let selectedFile {
            actions.append(
                SBWorkspaceReviewAction(
                    kind: .reviewSelectedDiff,
                    title: "Review Selected Diff",
                    subtitle: selectedFile.path,
                    rawCommand: SBWorkspaceFileActions.gitDiffCommand(for: selectedFile.path),
                    expectedPath: "git diff"
                )
            )
            actions.append(
                SBWorkspaceReviewAction(
                    kind: .acceptSelectedEdit,
                    title: "Accept Selected Edit",
                    subtitle: "Stage the reviewed file so it moves toward commit",
                    rawCommand: SBWorkspaceFileActions.gitAddCommand(for: selectedFile.path),
                    expectedPath: "git add"
                )
            )
            actions.append(
                SBWorkspaceReviewAction(
                    kind: .rejectSelectedEdit,
                    title: "Reject Selected Edit",
                    subtitle: "Restore the selected file from HEAD before continuing",
                    rawCommand: SBWorkspaceFileActions.gitRestoreCommand(for: selectedFile.path),
                    expectedPath: "git restore"
                )
            )
        }

        let reviewPaths = summary.files.map(\.path)
        if reviewPaths.count > 1 {
            actions.append(
                SBWorkspaceReviewAction(
                    kind: .acceptReviewedEdits,
                    title: "Accept Reviewed Edits",
                    subtitle: "Stage every file surfaced in the current task review",
                    rawCommand: SBWorkspaceFileActions.gitAddCommand(for: reviewPaths),
                    expectedPath: "git add"
                )
            )
        }

        actions.append(
            SBWorkspaceReviewAction(
                kind: .draftCommit,
                title: "Draft Commit",
                subtitle: "Prepare a commit command for the reviewed task edits",
                rawCommand: SBWorkspaceFileActions.gitCommitCommand(),
                expectedPath: "git commit"
            )
        )

        return actions
    }
}

enum SBTaskResultPackageActions {
    static func exists(_ asset: SBTaskResultPackageAsset) -> Bool {
        guard let path = normalized(asset.path) else { return false }
        switch asset.kind {
        case .artifactDirectory:
            return SBWorkspaceFileActions.directoryExists(path: path)
        case .brief, .manifest, .lineageManifest:
            return SBWorkspaceFileActions.fileExists(path: path)
        }
    }

    static func open(_ asset: SBTaskResultPackageAsset) {
        guard let path = normalized(asset.path) else { return }
        switch asset.kind {
        case .artifactDirectory:
            SBWorkspaceFileActions.openDirectory(path: path)
        case .brief, .manifest, .lineageManifest:
            SBWorkspaceFileActions.openFile(path: path)
        }
    }

    static func copyPath(_ asset: SBTaskResultPackageAsset) {
        guard let path = normalized(asset.path) else { return }
        SBWorkspaceFileActions.copyPath(path)
    }

    static func copyPreview(_ asset: SBTaskResultPackageAsset) {
        guard let previewText = normalized(asset.previewText) else { return }
        SBClipboard.copy(previewText)
    }

    static func openButtonTitle(for asset: SBTaskResultPackageAsset) -> String {
        switch asset.kind {
        case .artifactDirectory:
            return "Open Artifacts"
        case .brief, .manifest, .lineageManifest:
            return "Open \(asset.title)"
        }
    }

    static func copyButtonTitle(for asset: SBTaskResultPackageAsset) -> String {
        switch asset.kind {
        case .artifactDirectory:
            return "Copy Artifact Path"
        case .brief, .manifest, .lineageManifest:
            return "Copy \(asset.title) Path"
        }
    }

    static func quickCopyTitle(for asset: SBTaskResultPackageAsset) -> String {
        switch asset.kind {
        case .artifactDirectory:
            return "Copy Artifact Path"
        case .brief, .manifest, .lineageManifest:
            return "Copy \(asset.title)"
        }
    }

    private static func normalized(_ text: String?) -> String? {
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }
}

struct RunDrawer: View {
    let run: SBRun
    let cancelAction: () -> Void

    var body: some View {
        VStack(spacing: 8) {
            Divider()
            HStack {
                StatusPill(status: run.status)
                Text(run.title)
                    .lineLimit(1)
                Spacer()
                if let duration = run.durationMs {
                    Text("\(duration) ms")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Button("Cancel", action: cancelAction)
                    .keyboardShortcut(".", modifiers: [.command])
            }
            .padding(.horizontal)
            .padding(.bottom, 8)
            .selectableTextContent()
        }
        .background(.regularMaterial)
    }
}

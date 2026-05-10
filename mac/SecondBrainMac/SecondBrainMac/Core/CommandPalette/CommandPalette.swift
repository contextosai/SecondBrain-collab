import Foundation

enum SBPaletteEntrySection: Int, Comparable {
    case action
    case recovery
    case section
    case workflow
    case session
    case operation
    case run
    case result
    case pack
    case command

    static func < (lhs: SBPaletteEntrySection, rhs: SBPaletteEntrySection) -> Bool {
        lhs.rawValue < rhs.rawValue
    }

    var title: String {
        switch self {
        case .action:
            return "Quick Action"
        case .recovery:
            return "Recovery"
        case .section:
            return "Section"
        case .workflow:
            return "Workflow"
        case .session:
            return "Chat"
        case .operation:
            return "Operation"
        case .run:
            return "Run"
        case .result:
            return "Published Result"
        case .pack:
            return "Context Pack"
        case .command:
            return "Command"
        }
    }
}

enum SBPaletteEntryKind {
    case action(SBCommandCenterAction)
    case diagnosticsAction(SBServiceDiagnosticsAction)
    case section(SBSidebarSection)
    case command(SBCommand)
    case workflow(SBWorkflowShortcut)
    case session(SBChatSession)
    case automation(SBAutomation)
    case integration(SBIntegration)
    case run(SBRun)
    case result(SBTaskResultRecord)
    case pack(SBContextPack)
}

struct SBPaletteEntry: Identifiable {
    let id: String
    let title: String
    let subtitle: String
    let symbolName: String
    let section: SBPaletteEntrySection
    let accessoryText: String?
    let searchTokens: [String]
    let kind: SBPaletteEntryKind
}

enum SBPaletteFilter {
    static func entries(
        query: String,
        actions: [SBCommandCenterAction],
        diagnosticsActions: [SBServiceDiagnosticsAction],
        sections: [SBSidebarSection],
        commands: [SBCommand],
        workflows: [SBWorkflowShortcut],
        sessions: [SBChatSession],
        automations: [SBAutomation],
        integrations: [SBIntegration],
        runs: [SBRun],
        results: [SBTaskResultRecord] = [],
        packs: [SBContextPack]
    ) -> [SBPaletteEntry] {
        var all: [SBPaletteEntry] = []

        all.append(contentsOf: actions.map {
            SBPaletteEntry(
                id: "action:\($0.id)",
                title: $0.title,
                subtitle: $0.subtitle,
                symbolName: $0.symbolName,
                section: .action,
                accessoryText: $0.keyboardHint,
                searchTokens: [$0.kind.rawValue, $0.keyboardHint, $0.command].compactMap { $0 },
                kind: .action($0)
            )
        })
        all.append(contentsOf: diagnosticsActions.map {
            SBPaletteEntry(
                id: "diagnostics:\($0.id)",
                title: $0.title,
                subtitle: $0.subtitle,
                symbolName: $0.symbolName,
                section: .recovery,
                accessoryText: $0.expectedPath,
                searchTokens: [$0.kindLabel, $0.rawCommand, $0.expectedPath].compactMap { $0 },
                kind: .diagnosticsAction($0)
            )
        })
        all.append(contentsOf: sections.map {
            SBPaletteEntry(
                id: "section:\($0.id)",
                title: $0.rawValue,
                subtitle: $0.subtitle,
                symbolName: $0.iconName,
                section: .section,
                accessoryText: $0.shortcutHint,
                searchTokens: [$0.group.rawValue, $0.shortcutHint],
                kind: .section($0)
            )
        })
        all.append(contentsOf: commands.map {
            SBPaletteEntry(
                id: "command:\($0.id)",
                title: $0.path.joined(separator: " "),
                subtitle: $0.description,
                symbolName: "terminal",
                section: .command,
                accessoryText: riskLabel(for: $0.riskLevel),
                searchTokens: [$0.title, $0.riskLevel.rawValue],
                kind: .command($0)
            )
        })
        all.append(contentsOf: workflows.map {
            SBPaletteEntry(
                id: "workflow:\($0.id)",
                title: $0.title,
                subtitle: "Workflow • \($0.subtitle)",
                symbolName: workflowSymbol(for: $0.kind),
                section: .workflow,
                accessoryText: riskLabel(for: $0.approvalRisk),
                searchTokens: [$0.command, $0.expectedCommandPath, $0.kind.rawValue, $0.preferredSection.rawValue],
                kind: .workflow($0)
            )
        })
        all.append(contentsOf: sessions.map {
            SBPaletteEntry(
                id: "session:\($0.id)",
                title: $0.title,
                subtitle: "Chat • \($0.modelName)",
                symbolName: "bubble.left.and.bubble.right",
                section: .session,
                accessoryText: nil,
                searchTokens: $0.tags + [$0.modelName],
                kind: .session($0)
            )
        })
        all.append(contentsOf: automations.map {
            SBPaletteEntry(
                id: "automation:\($0.id)",
                title: $0.name,
                subtitle: "Automation • \($0.scheduleText)",
                symbolName: "clock.arrow.circlepath",
                section: .operation,
                accessoryText: $0.latestRunStatus ?? ($0.isEnabled ? "Active" : "Paused"),
                searchTokens: [
                    $0.commandTitle,
                    $0.scheduleText,
                    $0.source,
                    $0.integrationType,
                    $0.latestRunStatus,
                    $0.lastError,
                ].compactMap { $0 },
                kind: .automation($0)
            )
        })
        all.append(contentsOf: integrations.map {
            SBPaletteEntry(
                id: "integration:\($0.id)",
                title: $0.name,
                subtitle: "Integration • \($0.integrationType)",
                symbolName: "externaldrive.connected.to.line.below",
                section: .operation,
                accessoryText: $0.latestRunStatus ?? $0.status,
                searchTokens: [
                    $0.integrationType,
                    $0.status,
                    $0.source,
                    $0.latestRunStatus,
                    $0.lastError,
                ].compactMap { $0 },
                kind: .integration($0)
            )
        })
        all.append(contentsOf: runs.map {
            SBPaletteEntry(
                id: "run:\($0.id)",
                title: $0.title,
                subtitle: "Run • \($0.status.rawValue)",
                symbolName: "timeline.selection",
                section: .run,
                accessoryText: $0.trigger.capitalized,
                searchTokens: [$0.status.rawValue, $0.trigger],
                kind: .run($0)
            )
        })
        all.append(contentsOf: results.map {
            SBPaletteEntry(
                id: "result:\($0.id)",
                title: $0.title,
                subtitle: "Published Result • v\($0.generation) • \($0.summaryText)",
                symbolName: "checkmark.seal",
                section: .result,
                accessoryText: $0.commitMessage ?? "v\($0.generation)",
                searchTokens: [$0.summaryText, $0.commitMessage, $0.triggerLabel, $0.sourceEventSummary, $0.sourceEventKind, $0.resultId, $0.briefArtifactPath, $0.manifestArtifactPath, "v\($0.generation)"]
                    .compactMap { $0 } + $0.changedPaths + $0.artifactPaths,
                kind: .result($0)
            )
        })
        all.append(contentsOf: packs.map {
            SBPaletteEntry(
                id: "pack:\($0.id)",
                title: $0.name,
                subtitle: "Context Pack",
                symbolName: "square.stack",
                section: .pack,
                accessoryText: nil,
                searchTokens: $0.items.map(\.title),
                kind: .pack($0)
            )
        })

        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return Array(all.prefix(60))
        }

        let needle = trimmed.lowercased()
        let filtered = all.compactMap { entry -> (entry: SBPaletteEntry, score: Int)? in
            guard let score = matchScore(for: entry, needle: needle) else { return nil }
            return (entry, score)
        }
        .sorted {
            if $0.score != $1.score { return $0.score < $1.score }
            if $0.entry.section != $1.entry.section { return $0.entry.section < $1.entry.section }
            return $0.entry.title.localizedCaseInsensitiveCompare($1.entry.title) == .orderedAscending
        }
        .map(\.entry)
        return Array(filtered.prefix(60))
    }

    private static func matchScore(for entry: SBPaletteEntry, needle: String) -> Int? {
        let title = entry.title.lowercased()
        let subtitle = entry.subtitle.lowercased()
        let tokens = entry.searchTokens.map { $0.lowercased() }

        if title == needle { return 0 }
        if title.hasPrefix(needle) { return 1 }
        if tokens.contains(needle) { return 2 }
        if title.contains(needle) { return 3 }
        if subtitle.contains(needle) { return 4 }
        if tokens.contains(where: { $0.contains(needle) }) { return 5 }
        return nil
    }

    private static func riskLabel(for risk: SBRiskLevel) -> String {
        switch risk {
        case .readOnly:
            return "Read"
        case .low:
            return "Low"
        case .medium:
            return "Medium"
        case .high:
            return "High"
        }
    }

    private static func workflowSymbol(for kind: SBWorkflowKind) -> String {
        switch kind {
        case .travel:
            return "airplane"
        case .memory:
            return "brain.head.profile"
        case .automations:
            return "clock.arrow.circlepath"
        case .integrations:
            return "externaldrive.connected.to.line.below"
        case .operations:
            return "waveform.path.ecg.rectangle"
        case .research:
            return "magnifyingglass"
        case .kernel:
            return "cpu"
        case .skills:
            return "square.grid.2x2"
        case .agentic:
            return "sparkles"
        case .superpowers:
            return "bolt.horizontal.circle"
        case .meeting:
            return "person.2.wave.2"
        case .briefing:
            return "text.alignleft"
        case .growth:
            return "chart.line.uptrend.xyaxis"
        }
    }
}

private extension SBServiceDiagnosticsAction {
    var kindLabel: String {
        switch kind {
        case .openSettings:
            return "open settings"
        case .checkDaemon:
            return "check daemon"
        case .startDaemon:
            return "start daemon"
        case .openCommand:
            return "open command"
        }
    }

    var symbolName: String {
        switch kind {
        case .openSettings:
            return "gearshape"
        case .checkDaemon:
            return "stethoscope"
        case .startDaemon:
            return "play.circle"
        case .openCommand:
            return "wrench.and.screwdriver"
        }
    }
}

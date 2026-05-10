import SwiftUI

@main
struct SecondBrainMacApp: App {
    @StateObject private var appState = AppState()

    private var quickActions: [SBCommandCenterAction] {
        let hasActiveRun = appState.activeRun.map { $0.status == .running || $0.status == .queued } ?? false
        return SBCommandCenterCatalog.quickActions(lastCommand: appState.lastCommand, hasActiveRun: hasActiveRun)
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(appState)
                .onOpenURL { url in
                    if let query = DeepLinkRouter.searchQuery(from: url) {
                        appState.openSearch(query: query, focusQuery: true)
                        return
                    }
                    guard let route = DeepLinkRouter.parse(url) else { return }
                    appState.applyRoute(route)
                }
        }
        .defaultSize(width: 1280, height: 820)
        .commands {
            CommandGroup(after: .appInfo) {
                Button("Command Center") { appState.showCommandPalette = true }
                    .keyboardShortcut("k", modifiers: [.command])
            }

            CommandMenu("SecondBrain") {
                ForEach(SBSidebarSection.allCases) { section in
                    Button(section.commandMenuTitle) {
                        appState.navigate(to: .section(section))
                    }
                    .keyboardShortcut(section.shortcutKey, modifiers: [.command])
                }

                Divider()

                Button("Global Search") { appState.openSearch() }
                    .keyboardShortcut("f", modifiers: [.command])
                Button("New Chat") {
                    appState.beginNewChat()
                }
                    .keyboardShortcut("n", modifiers: [.command])
                Button("Run Last Command") {
                    appState.openCommandRunner(rawCommand: appState.lastCommand)
                }
                    .disabled((appState.lastCommand ?? "").isEmpty)
                    .keyboardShortcut("r", modifiers: [.command])
                Button("Cancel Active Run") {
                    appState.cancelActiveRun()
                }
                .keyboardShortcut(".", modifiers: [.command])
                .disabled(!quickActions.contains(where: { $0.kind == .cancelActiveRun }))
            }
        }
    }
}

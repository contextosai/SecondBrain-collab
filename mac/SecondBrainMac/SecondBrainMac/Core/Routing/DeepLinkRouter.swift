import Foundation
#if os(macOS)
import AppKit
#endif

enum DeepLinkRouter {
    static func parse(_ url: URL) -> SBAppRoute? {
        guard url.scheme == "secondbrain" else { return nil }

        let components = URLComponents(url: url, resolvingAgainstBaseURL: false)
        if components?.host == "open" {
            let type = components?.queryItems?.first(where: { $0.name == "type" })?.value
            let id = components?.queryItems?.first(where: { $0.name == "id" })?.value
            let mode = components?.queryItems?.first(where: { $0.name == "mode" })?.value
            if let type, let id {
                return route(for: type, id: id, mode: mode)
            }
        }

        if let host = components?.host {
            let normalizedHost = host.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            let pathComponents = components?.path
                .split(separator: "/")
                .map(String.init) ?? []

            if pathComponents.isEmpty {
                switch normalizedHost {
                case "new-chat":
                    return .newChat
                case "agent", "home":
                    return .section(.home)
                case "chat", "chats":
                    return .section(.chat)
                case "terminal", "command-runner":
                    return .section(.commandRunner)
                case "approvals":
                    return .section(.approvals)
                case "runs":
                    return .section(.runs)
                case "results":
                    return .section(.runs)
                case "operations":
                    return .section(.operations)
                case "search":
                    return .section(.search)
                case "packs", "context-packs":
                    return .section(.contextPacks)
                case "memory":
                    return .section(.memory)
                case "settings":
                    return .section(.settings)
                default:
                    return nil
                }
            }

            if normalizedHost == "operations", pathComponents.count >= 2 {
                let mode = pathComponents[pathComponents.count - 2]
                let id = pathComponents.last ?? ""
                return route(for: normalizedHost, id: id, mode: mode)
            }

            if let id = pathComponents.last {
                return route(for: normalizedHost, id: id)
            }
        }
        return nil
    }

    static func url(for route: SBAppRoute) -> URL? {
        switch route {
        case .section(let section):
            return URL(string: "secondbrain://\(canonicalHost(for: section))")
        case .newChat:
            return URL(string: "secondbrain://new-chat")
        case .session(let id):
            return entityURL(host: "chats", id: id)
        case .run(let id):
            return entityURL(host: "runs", id: id)
        case .taskResult(let id):
            return entityURL(host: "results", id: id)
        case .approval(let id):
            return entityURL(host: "approvals", id: id)
        case .operation(let mode, let id):
            return nestedEntityURL(host: "operations", pathComponents: [mode.queryValue, id])
        case .memoryEntry(let id):
            return entityURL(host: "memory", id: id)
        case .contextPack(let id):
            return entityURL(host: "context-packs", id: id)
        case .searchResult(let id):
            return entityURL(host: "search", id: id)
        }
    }

    static func string(for route: SBAppRoute) -> String? {
        url(for: route)?.absoluteString
    }

    static func taskResultURL(resultId: String) -> URL? {
        entityURL(host: "results", id: resultId)
    }

    static func taskResultString(resultId: String) -> String? {
        taskResultURL(resultId: resultId)?.absoluteString
    }

    static func copyTaskResultLink(resultId: String) {
        guard let link = taskResultString(resultId: resultId) else { return }
        SBClipboard.copy(link)
    }

    static func copyLink(for route: SBAppRoute) {
        guard let link = string(for: route) else { return }
        SBClipboard.copy(link)
    }

    static func searchQuery(from url: URL) -> String? {
        guard url.scheme == "secondbrain" else { return nil }
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        let host = components.host?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard host == "search" else { return nil }
        let query = components.queryItems?.first(where: { $0.name == "q" })?.value
        let normalizedQuery = query?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let normalizedQuery, !normalizedQuery.isEmpty else { return nil }
        return normalizedQuery
    }

    private static func route(for rawType: String, id: String, mode: String? = nil) -> SBAppRoute? {
        let normalizedType = rawType.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let normalizedID = id.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedID.isEmpty else { return nil }

        switch normalizedType {
        case "session", "chat", "chats":
            return .session(normalizedID)
        case "run", "runs":
            return .run(normalizedID)
        case "result", "results":
            return .taskResult(normalizedID)
        case "approval", "approvals":
            return .approval(normalizedID)
        case "operation", "operations":
            guard let mode,
                  let operationMode = SBOperationRouteMode(rawValue: mode.trimmingCharacters(in: .whitespacesAndNewlines)) else {
                return nil
            }
            return .operation(mode: operationMode, id: normalizedID)
        case "memory":
            return .memoryEntry(normalizedID)
        case "pack", "packs", "context-pack", "context_packs", "context-packs":
            return .contextPack(normalizedID)
        case "search", "search-result":
            return .searchResult(normalizedID)
        default:
            return nil
        }
    }

    private static func canonicalHost(for section: SBSidebarSection) -> String {
        switch section {
        case .home:
            return "agent"
        case .chat:
            return "chats"
        case .commandRunner:
            return "terminal"
        case .approvals:
            return "approvals"
        case .runs:
            return "runs"
        case .operations:
            return "operations"
        case .search:
            return "search"
        case .contextPacks:
            return "context-packs"
        case .memory:
            return "memory"
        case .settings:
            return "settings"
        }
    }

    private static func entityURL(host: String, id: String) -> URL? {
        let normalizedID = id.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedID.isEmpty else { return nil }
        let encodedID = normalizedID.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? normalizedID
        return URL(string: "secondbrain://\(host)/\(encodedID)")
    }

    private static func nestedEntityURL(host: String, pathComponents: [String]) -> URL? {
        let encodedComponents = pathComponents.compactMap { component -> String? in
            let normalized = component.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !normalized.isEmpty else { return nil }
            return normalized.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? normalized
        }
        guard encodedComponents.count == pathComponents.count, !encodedComponents.isEmpty else { return nil }
        return URL(string: "secondbrain://\(host)/\(encodedComponents.joined(separator: "/"))")
    }
}

enum SBClipboard {
    static func copy(_ value: String) {
#if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(value, forType: .string)
#endif
    }
}

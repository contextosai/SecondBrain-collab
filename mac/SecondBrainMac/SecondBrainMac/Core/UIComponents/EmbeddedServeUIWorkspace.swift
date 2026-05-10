import Foundation
import SwiftUI
import WebKit

enum SBServeUIWorkspace {
    static let localStorageTokenKey = "sb_token"
    static let tokenStorageModeKey = "sb_token_storage"

    static func supportsEmbeddedWorkspace(
        section: SBSidebarSection,
        selection: SBSelectionState = SBSelectionState(),
        contextPackSurface: SBContextPackSurface = .nativeEditor
    ) -> Bool {
        switch section {
        case .home, .chat, .commandRunner, .approvals, .runs, .operations, .search, .memory, .settings:
            return true
        case .contextPacks:
            return contextPackSurface == .sharedReadOnly && normalized(selection.packId) != nil
        }
    }

    static func routePath(
        section: SBSidebarSection,
        selection: SBSelectionState,
        command: String? = nil,
        searchQuery: String? = nil
    ) -> String? {
        var components = URLComponents()
        switch section {
        case .home:
            return "/agent"
        case .chat:
            if let sessionID = normalized(selection.sessionId) {
                return "/conversations/\(encodePathComponent(sessionID))"
            }
            return "/conversations"
        case .commandRunner:
            if let command = normalized(command) {
                components.path = "/runner"
                components.queryItems = [URLQueryItem(name: "command", value: command)]
                return components.string
            }
            return "/runner"
        case .runs:
            components.path = "/quality"
            if let runID = normalized(selection.runId) {
                components.queryItems = [URLQueryItem(name: "run", value: runID)]
            }
            return components.string
        case .approvals:
            components.path = "/approvals"
            var queryItems: [URLQueryItem] = []
            if let approvalID = normalized(selection.approvalId) {
                queryItems.append(URLQueryItem(name: "id", value: approvalID))
            }
            components.queryItems = queryItems.isEmpty ? nil : queryItems
            return components.string
        case .operations:
            components.path = "/automations"
            var queryItems = [
                URLQueryItem(
                    name: "mode",
                    value: selection.operationMode?.queryValue ?? SBOperationRouteMode.workflowAutomations.queryValue
                ),
            ]
            if let operationID = normalized(selection.operationId) {
                queryItems.append(URLQueryItem(name: "id", value: operationID))
            }
            components.queryItems = queryItems
            return components.string
        case .search:
            components.path = "/knowledge"
            var queryItems: [URLQueryItem] = []
            if let query = normalized(searchQuery) {
                queryItems.append(URLQueryItem(name: "q", value: query))
            }
            if let itemID = normalized(selection.searchId) {
                queryItems.append(URLQueryItem(name: "item", value: itemID))
            }
            components.queryItems = queryItems.isEmpty ? nil : queryItems
            return components.string
        case .memory:
            components.path = "/memory"
            if let memoryID = normalized(selection.memoryId) {
                components.queryItems = [URLQueryItem(name: "item", value: memoryID)]
            }
            return components.string
        case .settings:
            return "/settings"
        case .contextPacks:
            components.path = "/context-packs"
            if let packID = normalized(selection.packId) {
                components.queryItems = [URLQueryItem(name: "pack", value: packID)]
                return components.string
            }
            return nil
        }
    }

    static func pageURL(
        baseURL: URL,
        section: SBSidebarSection,
        selection: SBSelectionState,
        command: String? = nil,
        searchQuery: String? = nil
    ) -> URL? {
        guard let routePath = routePath(
            section: section,
            selection: selection,
            command: command,
            searchQuery: searchQuery
        ) else {
            return nil
        }
        return pageURL(baseURL: baseURL, routePath: routePath)
    }

    static func liveWorkspaceURL(
        uiMode: SBUIMode,
        baseURLString: String,
        section: SBSidebarSection,
        selection: SBSelectionState,
        contextPackSurface: SBContextPackSurface = .nativeEditor,
        command: String? = nil,
        searchQuery: String? = nil
    ) -> URL? {
        guard uiMode == .live,
              supportsEmbeddedWorkspace(
                  section: section,
                  selection: selection,
                  contextPackSurface: contextPackSurface
              ),
              let baseURL = URL(string: baseURLString) else {
            return nil
        }

        return pageURL(
            baseURL: baseURL,
            section: section,
            selection: selection,
            command: command,
            searchQuery: searchQuery
        )
    }

    static func pageURL(baseURL: URL, routePath: String) -> URL? {
        guard let routeComponents = URLComponents(string: routePath),
              var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            return nil
        }
        components.percentEncodedPath = routeComponents.percentEncodedPath.isEmpty
            ? "/"
            : routeComponents.percentEncodedPath
        components.queryItems = routeComponents.queryItems
        components.fragment = nil
        return components.url
    }

    static func tokenBootstrapScriptSource(token: String) -> String {
        let trimmedToken = SBAuthToken.normalize(token)
        if trimmedToken.isEmpty {
            return """
            try {
              window.localStorage.removeItem(\(javaScriptStringLiteral(localStorageTokenKey)));
              window.sessionStorage.removeItem(\(javaScriptStringLiteral(localStorageTokenKey)));
              window.localStorage.removeItem(\(javaScriptStringLiteral(tokenStorageModeKey)));
            } catch (_error) {}
            """
        }

        return """
        try {
          window.sessionStorage.setItem(
            \(javaScriptStringLiteral(localStorageTokenKey)),
            \(javaScriptStringLiteral(trimmedToken))
          );
          window.localStorage.removeItem(\(javaScriptStringLiteral(localStorageTokenKey)));
          window.localStorage.setItem(\(javaScriptStringLiteral(tokenStorageModeKey)), "session");
        } catch (_error) {}
        """
    }

    static let embeddedChromeScriptSource = """
    (function() {
      const styleId = "sb-mac-embedded-style";
      if (!document.getElementById(styleId)) {
        const style = document.createElement("style");
        style.id = styleId;
        style.textContent = `
          html,
          body,
          #root {
            height: 100% !important;
            min-height: 100% !important;
            overflow: hidden !important;
          }
          body {
            overscroll-behavior: none !important;
          }
          .sidebar,
          .topbar,
          .run-drawer {
            display: none !important;
          }
          .shell {
            display: flex !important;
            flex-direction: column !important;
            width: 100% !important;
            min-width: 0 !important;
            height: 100% !important;
            min-height: 100dvh !important;
            grid-template-columns: minmax(0, 1fr) !important;
            overflow: hidden !important;
          }
          .content {
            display: flex !important;
            flex-direction: column !important;
            width: 100% !important;
            max-width: none !important;
            height: 100% !important;
            min-width: 0 !important;
            min-height: 0 !important;
            overflow: hidden !important;
          }
          .page-content {
            flex: 1 1 auto !important;
            min-width: 0 !important;
            min-height: 0 !important;
            padding-top: 0 !important;
            overflow-y: auto !important;
            overflow-x: hidden !important;
            overscroll-behavior: contain !important;
          }
          .page-content > *,
          .page-grid,
          .hero-card,
          .split-layout,
          .metrics-grid,
          .today-page,
          .today-hero,
          .today-board,
          .today-main-column,
          .today-side-column {
            min-width: 0 !important;
            max-width: 100% !important;
          }
          .page-grid {
            grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
          }
          .hero-card {
            grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr) !important;
          }
          .metrics-grid {
            grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
          }
          .split-layout {
            grid-template-columns: minmax(260px, 340px) minmax(0, 1fr) !important;
          }
        `;
        document.head.appendChild(style);
      }
      document.documentElement.setAttribute("data-mac-embedded", "1");
    })();
    """

    static func javaScriptStringLiteral(_ value: String) -> String {
        guard let data = try? JSONEncoder().encode(value),
              let json = String(data: data, encoding: .utf8) else {
            return "\"\""
        }
        return json
    }

    private static func normalized(_ value: String?) -> String? {
        let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }

    private static func encodePathComponent(_ value: String) -> String {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }
}

struct EmbeddedServeUIWorkspaceView: NSViewRepresentable {
    let url: URL
    let authToken: String

    func makeCoordinator() -> Coordinator {
        Coordinator()
    }

    func makeNSView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        let userContentController = WKUserContentController()
        userContentController.addUserScript(
            WKUserScript(
                source: SBServeUIWorkspace.tokenBootstrapScriptSource(token: authToken),
                injectionTime: .atDocumentStart,
                forMainFrameOnly: false
            )
        )
        userContentController.addUserScript(
            WKUserScript(
                source: SBServeUIWorkspace.embeddedChromeScriptSource,
                injectionTime: .atDocumentEnd,
                forMainFrameOnly: false
            )
        )
        configuration.userContentController = userContentController

        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        webView.setValue(false, forKey: "drawsBackground")
        context.coordinator.refreshToken(on: webView, token: authToken)
        context.coordinator.loadIfNeeded(webView, url: url)
        return webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {
        context.coordinator.refreshToken(on: webView, token: authToken)
        context.coordinator.loadIfNeeded(webView, url: url)
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        private var lastLoadedURL: String?
        private var lastAppliedToken: String?

        func loadIfNeeded(_ webView: WKWebView, url: URL) {
            let absoluteString = url.absoluteString
            guard lastLoadedURL != absoluteString else { return }
            lastLoadedURL = absoluteString
            webView.load(URLRequest(url: url))
        }

        func refreshToken(on webView: WKWebView, token: String) {
            guard lastAppliedToken != token else { return }
            lastAppliedToken = token
            webView.evaluateJavaScript(SBServeUIWorkspace.tokenBootstrapScriptSource(token: token))
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            if let currentURL = webView.url?.absoluteString {
                lastLoadedURL = currentURL
            }
            webView.evaluateJavaScript(SBServeUIWorkspace.embeddedChromeScriptSource)
        }
    }
}

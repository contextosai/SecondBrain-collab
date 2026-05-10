import XCTest
@testable import SecondBrainMac

final class ServeUIWorkspaceTests: XCTestCase {
    func testEmbeddedWorkspaceSupportStopsAtRemainingNativeOnlySections() {
        XCTAssertTrue(SBServeUIWorkspace.supportsEmbeddedWorkspace(section: .home))
        XCTAssertTrue(SBServeUIWorkspace.supportsEmbeddedWorkspace(section: .chat))
        XCTAssertTrue(SBServeUIWorkspace.supportsEmbeddedWorkspace(section: .runs))
        XCTAssertTrue(SBServeUIWorkspace.supportsEmbeddedWorkspace(section: .settings))
        XCTAssertFalse(SBServeUIWorkspace.supportsEmbeddedWorkspace(section: .contextPacks))
        XCTAssertTrue(
            SBServeUIWorkspace.supportsEmbeddedWorkspace(
                section: .contextPacks,
                selection: SBSelectionState(packId: "pack_42"),
                contextPackSurface: .sharedReadOnly
            )
        )
    }

    func testAgentRouteUsesSharedCockpit() {
        XCTAssertEqual(
            SBServeUIWorkspace.routePath(section: .home, selection: SBSelectionState()),
            "/agent"
        )
    }

    func testLiveWorkspaceURLResolvesWithoutDaemonReachabilityGate() {
        let url = SBServeUIWorkspace.liveWorkspaceURL(
            uiMode: .live,
            baseURLString: "http://127.0.0.1:8765",
            section: .home,
            selection: SBSelectionState()
        )

        XCTAssertEqual(url?.absoluteString, "http://127.0.0.1:8765/agent")
    }

    func testMockModeDoesNotEmbedSharedWorkspace() {
        let url = SBServeUIWorkspace.liveWorkspaceURL(
            uiMode: .mock,
            baseURLString: "http://127.0.0.1:8765",
            section: .home,
            selection: SBSelectionState()
        )

        XCTAssertNil(url)
    }

    func testChatRouteUsesSelectedSessionID() {
        let selection = SBSelectionState(sessionId: "chat session/alpha")

        let route = SBServeUIWorkspace.routePath(section: .chat, selection: selection)

        XCTAssertEqual(route, "/conversations/chat%20session%2Falpha")
    }

    func testCommandRunnerURLEncodesRequestedCommand() {
        let url = SBServeUIWorkspace.pageURL(
            baseURL: URL(string: "http://127.0.0.1:8765")!,
            section: .commandRunner,
            selection: SBSelectionState(),
            command: "sb ui-schema --check"
        )

        XCTAssertEqual(url?.absoluteString, "http://127.0.0.1:8765/runner?command=sb%20ui-schema%20--check")
    }

    func testSearchAndRunsMapToWebControlPlaneRoutes() {
        XCTAssertEqual(
            SBServeUIWorkspace.routePath(section: .search, selection: SBSelectionState()),
            "/knowledge"
        )
        XCTAssertEqual(
            SBServeUIWorkspace.routePath(section: .runs, selection: SBSelectionState(runId: "run_1")),
            "/quality?run=run_1"
        )
    }

    func testApprovalsAndOperationsMapToEmbeddedWorkflowRoutes() {
        XCTAssertEqual(
            SBServeUIWorkspace.routePath(section: .approvals, selection: SBSelectionState(approvalId: "apr_123")),
            "/approvals?id=apr_123"
        )
        XCTAssertEqual(
            SBServeUIWorkspace.routePath(section: .operations, selection: SBSelectionState()),
            "/automations?mode=workflowAutomations"
        )
        XCTAssertEqual(
            SBServeUIWorkspace.routePath(
                section: .operations,
                selection: SBSelectionState(operationMode: .backgroundSessions, operationId: "session_42")
            ),
            "/automations?mode=backgroundSessions&id=session_42"
        )
    }

    func testSearchRouteIncludesRequestedQueryAndSelectedItem() {
        let route = SBServeUIWorkspace.routePath(
            section: .search,
            selection: SBSelectionState(searchId: "item_42"),
            searchQuery: "incident response"
        )

        XCTAssertEqual(route, "/knowledge?q=incident%20response&item=item_42")
    }

    func testMemoryRouteIncludesSelectedEntry() {
        let route = SBServeUIWorkspace.routePath(
            section: .memory,
            selection: SBSelectionState(memoryId: "mem_42")
        )

        XCTAssertEqual(route, "/memory?item=mem_42")
    }

    func testContextPacksRouteIncludesSelectedPackForSharedInspectSurface() {
        let route = SBServeUIWorkspace.routePath(
            section: .contextPacks,
            selection: SBSelectionState(packId: "pack_42")
        )

        XCTAssertEqual(route, "/context-packs?pack=pack_42")
    }

    func testSettingsRouteUsesEmbeddedDiagnosticsSurface() {
        XCTAssertEqual(
            SBServeUIWorkspace.routePath(section: .settings, selection: SBSelectionState()),
            "/settings"
        )
    }

    func testEmbeddedChromeScriptConstrainsViewportAndScrolling() {
        let script = SBServeUIWorkspace.embeddedChromeScriptSource

        XCTAssertTrue(script.contains("html,"))
        XCTAssertTrue(script.contains("overflow-y: auto !important"))
        XCTAssertTrue(script.contains("overflow-x: hidden !important"))
        XCTAssertTrue(script.contains("min-height: 100dvh !important"))
    }

    func testTokenBootstrapScriptUsesSessionStorageAndNormalizesCopiedJSON() {
        let script = SBServeUIWorkspace.tokenBootstrapScriptSource(token: #"{"token":"json-token"}"#)

        XCTAssertTrue(script.contains("window.sessionStorage.setItem"))
        XCTAssertTrue(script.contains("json-token"))
        XCTAssertTrue(script.contains("sb_token_storage"))
        XCTAssertTrue(script.contains(#""session""#))
        XCTAssertTrue(script.contains("window.localStorage.removeItem"))
    }

    func testEmptyTokenBootstrapScriptClearsStoredToken() {
        let script = SBServeUIWorkspace.tokenBootstrapScriptSource(token: "")

        XCTAssertTrue(script.contains("window.localStorage.removeItem"))
        XCTAssertTrue(script.contains("window.sessionStorage.removeItem"))
        XCTAssertTrue(script.contains("sb_token_storage"))
    }
}

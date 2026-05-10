import XCTest
@testable import SecondBrainMac

final class LiveStoreFallbackTests: XCTestCase {
    override func tearDown() {
        URLProtocolStub.handler = nil
        super.tearDown()
    }

    func testLiveStoreFallsBackWhenDaemonUnreachable() async {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            throw URLError(.notConnectedToInternet)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session)
        let live = LiveStore(client: client, fallback: MockStore())

        let sessions = await live.fetchChatSessions()
        XCTAssertFalse(sessions.isEmpty)

        let reachable = await live.daemonReachable()
        XCTAssertFalse(reachable)
    }

    func testClientSendsNormalizedAuthorizationHeader() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        var observedAuthHeader: String?
        URLProtocolStub.handler = { request in
            observedAuthHeader = request.value(forHTTPHeaderField: "Authorization")
            let data = #"{"service":"sb-serve"}"#.data(using: .utf8) ?? Data()
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            return (response, data)
        }

        let client = SBClient(
            baseURL: URL(string: "http://127.0.0.1:8765")!,
            session: session,
            authToken: #"{"token":"test-token"}"#
        )

        let service = try await client.version()
        XCTAssertEqual(service, "sb-serve")
        XCTAssertEqual(observedAuthHeader, "Bearer test-token")
    }

    @MainActor
    func testAppStateDiscoversTokenFromSecondBrainStateDirectory() throws {
        let workspaceURL = FileManager.default.temporaryDirectory.appendingPathComponent("sbmac_workspace_\(UUID().uuidString)")
        let homeURL = FileManager.default.temporaryDirectory.appendingPathComponent("sbmac_home_\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: workspaceURL, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(
            at: homeURL.appendingPathComponent(".secondbrain/state"),
            withIntermediateDirectories: true
        )
        defer {
            try? FileManager.default.removeItem(at: workspaceURL)
            try? FileManager.default.removeItem(at: homeURL)
        }

        let authFile = homeURL.appendingPathComponent(".secondbrain/state/serve_auth.json")
        try #"{"token":"home-state-token"}"#.write(to: authFile, atomically: true, encoding: .utf8)

        let detected = AppState.discoverDaemonToken(
            workspacePath: workspaceURL.path,
            env: [:],
            homeDirectory: homeURL
        )

        XCTAssertEqual(detected.token, "home-state-token")
        XCTAssertEqual(detected.path, authFile.path)
    }

    @MainActor
    func testAppStateDiscoversAndNormalizesRawWorkspaceToken() throws {
        let workspaceURL = FileManager.default.temporaryDirectory.appendingPathComponent("sbmac_workspace_\(UUID().uuidString)")
        try FileManager.default.createDirectory(
            at: workspaceURL.appendingPathComponent(".secondbrain/state"),
            withIntermediateDirectories: true
        )
        defer { try? FileManager.default.removeItem(at: workspaceURL) }

        let authFile = workspaceURL.appendingPathComponent(".secondbrain/state/serve_auth.json")
        try #""workspace-token""#.write(to: authFile, atomically: true, encoding: .utf8)

        let detected = AppState.discoverDaemonToken(
            workspacePath: workspaceURL.path,
            env: [:],
            homeDirectory: FileManager.default.temporaryDirectory.appendingPathComponent("unused-home")
        )

        XCTAssertEqual(detected.token, "workspace-token")
        XCTAssertEqual(detected.path, authFile.path)
    }

    func testClientVersionInfoDecodesNumericSchemaVersion() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let data = #"{"service":"sb-serve","schema_version":2,"root_command":"sb","state_dir":"/tmp/sb-state"}"#.data(using: .utf8) ?? Data()
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let version = try await client.versionInfo()

        XCTAssertEqual(version.service, "sb-serve")
        XCTAssertEqual(version.schemaVersion, "2")
        XCTAssertEqual(version.rootCommand, "sb")
        XCTAssertEqual(version.stateDir, "/tmp/sb-state")
    }

    func testLiveStoreUsesTraceEndpointWhenAvailable() async {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let urlPath = request.url?.path ?? ""
            let data: Data
            if urlPath == "/traces/trace_123" {
                data = #"""
                {
                  "trace": {"trace_id":"trace_123","status":"running","goal":"demo","started_at":"2026-02-17T21:00:00Z"},
                  "tool_calls": [
                    {
                      "id": 42,
                      "tool_name": "run_command",
                      "status": "ok",
                      "created_at": "2026-02-17T21:00:01Z",
                      "tool_args_json": "{\"command\":\"sb status\"}",
                      "tool_result_json": "{\"ok\":true}"
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
            } else {
                data = #"{"status":"ok","service":"sb-serve"}"#.data(using: .utf8) ?? Data()
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let live = LiveStore(client: client, fallback: MockStore())

        let events = await live.fetchTraceEvents(runId: "trace_123")
        XCTAssertEqual(events.count, 1)
        XCTAssertEqual(events.first?.runId, "trace_123")
        XCTAssertEqual(events.first?.kind, "tool_call")
        XCTAssertTrue(events.first?.summary.contains("run_command") ?? false)
        guard
            let payloadData = events.first?.payloadJson?.data(using: .utf8),
            let payloadObject = try? JSONSerialization.jsonObject(with: payloadData) as? [String: Any],
            let toolArgs = payloadObject["tool_args"] as? [String: Any],
            let toolResult = payloadObject["tool_result"] as? [String: Any]
        else {
            return XCTFail("Missing combined trace payload")
        }
        XCTAssertEqual(payloadObject["tool_name"] as? String, "run_command")
        XCTAssertEqual(toolArgs["command"] as? String, "sb status")
        XCTAssertEqual(toolResult["ok"] as? Bool, true)
    }

    func testClientFetchCliSchemaMapsOptionsAndArguments() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            if path == "/cli/schema" {
                let data = #"""
                {
                  "commands": [
                    {
                      "path": ["sb", "demo", "run"],
                      "description": "Demo command",
                      "kind": "command",
                      "effect": "read_only",
                      "arguments": [
                        {
                          "name": "target",
                          "type": "text",
                          "default": null,
                          "help": "Target id",
                          "required": true,
                          "choices": []
                        }
                      ],
                      "flags": [
                        {
                          "name": "json_out",
                          "flags": ["--json"],
                          "type": "boolean",
                          "default": false,
                          "help": "Output JSON",
                          "required": false,
                          "choices": [],
                          "is_bool_flag": true
                        },
                        {
                          "name": "top_k",
                          "flags": ["--top-k"],
                          "type": "integer range",
                          "default": 20,
                          "help": "How many records",
                          "required": false,
                          "choices": [],
                          "is_bool_flag": false
                        }
                      ]
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            let data = #"{"detail":"not found"}"#.data(using: .utf8) ?? Data()
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let commands = try await client.fetchCliSchema()

        XCTAssertEqual(commands.count, 1)
        guard let command = commands.first else { return XCTFail("Expected one command") }

        XCTAssertEqual(command.path, ["sb", "demo", "run"])
        XCTAssertEqual(command.riskLevel, .readOnly)

        let positional = command.flags.first(where: { $0.isPositional })
        XCTAssertEqual(positional?.name, "target")
        XCTAssertEqual(positional?.required, true)
        XCTAssertEqual(positional?.type, .string)

        let jsonFlag = command.flags.first(where: { $0.name == "--json" })
        XCTAssertNotNil(jsonFlag)
        XCTAssertEqual(jsonFlag?.type, .bool)
        XCTAssertEqual(jsonFlag?.defaultValue, "false")
        XCTAssertEqual(jsonFlag?.cliToken, "--json")

        let intFlag = command.flags.first(where: { $0.name == "--top-k" })
        XCTAssertNotNil(intFlag)
        XCTAssertEqual(intFlag?.type, .int)
        XCTAssertEqual(intFlag?.defaultValue, "20")
    }

    func testLiveStoreDiagnosticsSnapshotCapturesSchemaMismatchAndFallbackSource() async {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!

            switch path {
            case "/health":
                return (response, #"{"status":"ok"}"#.data(using: .utf8) ?? Data())
            case "/version":
                return (
                    response,
                    #"{"service":"sb-serve","schema_version":"remote-v2","root_command":"sbx"}"#.data(using: .utf8) ?? Data()
                )
            case "/cli/schema":
                return (
                    response,
                    #"""
                    {
                      "commands": [
                        {
                          "path": ["sb", "doctor"],
                          "description": "Doctor",
                          "kind": "command",
                          "effect": "read_only",
                          "arguments": [],
                          "flags": []
                        }
                      ]
                    }
                    """#.data(using: .utf8) ?? Data()
                )
            default:
                let notFound = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 404,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                return (notFound, #"{"detail":"not found"}"#.data(using: .utf8) ?? Data())
            }
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let live = LiveStore(client: client, fallback: MockStore())

        let reachable = await live.daemonReachable()
        XCTAssertTrue(reachable)
        _ = await live.fetchCommands()

        let diagnostics = live.diagnosticsSnapshot()
        XCTAssertTrue(diagnostics.daemonReachable)
        XCTAssertEqual(diagnostics.serviceName, "sb-serve")
        XCTAssertEqual(diagnostics.daemonSchemaVersion, "remote-v2")
        XCTAssertEqual(diagnostics.daemonRootCommand, "sbx")
        XCTAssertEqual(diagnostics.daemonCommandCount, 1)
        XCTAssertEqual(diagnostics.schemaSource, "daemon")
        XCTAssertTrue(diagnostics.warningMessage?.contains("Schema version mismatch") ?? false)
        XCTAssertTrue(diagnostics.warningMessage?.contains("Root command mismatch") ?? false)
    }

    func testRunCommandReturnsDaemonFailureOutput() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            if path == "/cli/run" {
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 400,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                let data = #"""
                {
                  "argv": ["doctor"],
                  "cwd": "/opt/SecondBrain",
                  "effect": "read_only",
                  "exit_code": 2,
                  "stdout": "",
                  "stderr": "Unknown option: --bad-flag",
                  "duration_ms": 5
                }
                """#.data(using: .utf8) ?? Data()
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            let data = #"{"detail":"not found"}"#.data(using: .utf8) ?? Data()
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let result = try await client.runCommand(command: "sb doctor --bad-flag")

        XCTAssertEqual(result.exitCode, 2)
        XCTAssertTrue(result.output.contains("Unknown option: --bad-flag"))
    }

    func testListApprovalsDecodesCommandAndEffectMetadata() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            if path == "/approvals" {
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                let data = #"""
                {
                  "approvals": [
                    {
                      "request_id": "req_approval123",
                      "tool_name": "run_command",
                      "status": "pending",
                      "created_at": "2026-02-21T10:00:00Z",
                      "display": "Run travel planner",
                      "reason": "Potential side effects in memory + files.",
                      "pattern": "cmdsha:travel",
                      "command_display": "travel plan Goa --origin DEL --budget 50000",
                      "preview_title": "Command preview",
                      "preview_text": "sb travel plan Goa --origin DEL --budget 50000",
                      "persist_rule_supported": true,
                      "rule_scope_options": [
                        { "value": "agent", "label": "This agent", "description": "Future matching requests from agent `serve` only." },
                        { "value": "person", "label": "This person", "description": "Future matching requests for operator `local_ui` only." },
                        { "value": "global", "label": "Global", "description": "Future matching requests from any agent or person." }
                      ],
                      "default_rule_scope": "person",
                      "payload": {
                        "subject": "Run travel planner",
                        "display": "This action will execute travel planning.",
                        "reason": "Potential side effects in memory + files.",
                        "effect": "side_effecting",
                        "command": "travel plan Goa --origin DEL --budget 50000"
                      }
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            let data = #"{"detail":"not found"}"#.data(using: .utf8) ?? Data()
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let approvals = try await client.listApprovals()

        XCTAssertEqual(approvals.count, 1)
        XCTAssertEqual(approvals[0].id, "req_approval123")
        XCTAssertEqual(approvals[0].title, "Run travel planner")
        XCTAssertEqual(approvals[0].riskLevel, .high)
        XCTAssertEqual(approvals[0].effect, "side_effecting")
        XCTAssertEqual(approvals[0].command, "sb travel plan Goa --origin DEL --budget 50000")
        XCTAssertEqual(approvals[0].reason, "Potential side effects in memory + files.")
        XCTAssertEqual(approvals[0].previewTitle, "Command preview")
        XCTAssertEqual(approvals[0].ruleScopeOptions.count, 3)
        XCTAssertEqual(approvals[0].defaultRuleScope, "person")
    }

    func testClientListModelsDecodesJSONPayload() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            if path == "/cli/run" {
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                let data = #"""
                {
                  "argv": ["models"],
                  "cwd": "/opt/SecondBrain",
                  "effect": "read_only",
                  "exit_code": 0,
                  "stdout": "{\"provider\":\"gemini\",\"source\":\"api\",\"count\":2,\"models\":[\"gemini-2.0-flash\",\"gemini-2.5-pro\"],\"error\":null}",
                  "stderr": "",
                  "duration_ms": 8
                }
                """#.data(using: .utf8) ?? Data()
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            let data = #"{"detail":"not found"}"#.data(using: .utf8) ?? Data()
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let catalog = try await client.listModels(provider: "gemini")

        XCTAssertEqual(catalog.provider, "gemini")
        XCTAssertEqual(catalog.source, "api")
        XCTAssertEqual(catalog.models, ["gemini-2.0-flash", "gemini-2.5-pro"])
        XCTAssertNil(catalog.warning)
    }

    func testClientListsAutomationsFromDaemonEndpoint() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            if request.url?.path == "/automations" {
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                let data = #"""
                {
                  "count": 1,
                  "automations": [
                    {
                      "integration_id": "int_auto_1",
                      "name": "Inbox Watch",
                      "integration_type": "inbox",
                      "status": "active",
                      "updated_at": "2026-03-29T10:00:00Z",
                      "source": "01_inbox",
                      "interval_seconds": 300,
                      "latest_run_status": "completed",
                      "last_success_at": "2026-03-29T09:55:00Z",
                      "last_error": null,
                      "recent_failure_count": 0,
                      "run_count": 4
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            return (response, #"{"detail":"not found"}"#.data(using: .utf8) ?? Data())
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let automations = try await client.listAutomations()

        XCTAssertEqual(automations.count, 1)
        XCTAssertEqual(automations.first?.id, "int_auto_1")
        XCTAssertEqual(automations.first?.source, "01_inbox")
        XCTAssertEqual(automations.first?.latestRunStatus, "completed")
        XCTAssertEqual(automations.first?.runCount, 4)
    }

    func testClientFetchesAutomationDetailWithRuns() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            if request.url?.path == "/automations/int_auto_1" {
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                let data = #"""
                {
                  "integration_id": "int_auto_1",
                  "name": "Inbox Watch",
                  "integration_type": "inbox",
                  "status": "active",
                  "updated_at": "2026-03-29T10:00:00Z",
                  "source": "01_inbox",
                  "interval_seconds": 300,
                  "latest_run_status": "completed",
                  "last_success_at": "2026-03-29T09:55:00Z",
                  "last_error": null,
                  "recent_failure_count": 0,
                  "run_count": 4,
                  "runs": [
                    {
                      "run_id": "run_auto_1",
                      "integration_id": "int_auto_1",
                      "trigger": "daemon",
                      "status": "completed",
                      "started_at": "2026-03-29T09:55:00Z",
                      "ended_at": "2026-03-29T09:55:10Z",
                      "stats": {"indexed_count": 3},
                      "error_text": null
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            return (response, #"{"detail":"not found"}"#.data(using: .utf8) ?? Data())
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let detail = try await client.automationDetail(id: "int_auto_1")

        XCTAssertEqual(detail.0.id, "int_auto_1")
        XCTAssertEqual(detail.0.scheduleText, "Every 300s")
        XCTAssertEqual(detail.1.count, 1)
        XCTAssertEqual(detail.1.first?.automationId, "int_auto_1")
        XCTAssertTrue(detail.1.first?.statsJson?.contains("indexed_count") ?? false)
    }

    func testClientFetchesIntegrationsAndMemorySnapshot() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            switch path {
            case "/integrations":
                let data = #"""
                {
                  "count": 1,
                  "integrations": [
                    {
                      "integration_id": "int_git_1",
                      "name": "GitHub Repo",
                      "integration_type": "github",
                      "status": "active",
                      "source": "owner/repo",
                      "due": false,
                      "updated_at": "2026-03-29T10:00:00Z",
                      "last_success_at": "2026-03-29T09:50:00Z",
                      "last_error": "token missing",
                      "latest_run_status": "failed",
                      "recent_failure_count": 1,
                      "run_count": 3
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
                return (response, data)
            case "/memory/entries":
                let data = #"""
                {
                  "working_memory": [
                    {
                      "session_id": "chat_1",
                      "memory_type": "session_state",
                      "key": "current_task",
                      "content": "SecondBrainMac catch-up",
                      "created_at": "2026-03-29T09:00:00Z",
                      "updated_at": "2026-03-29T09:30:00Z"
                    }
                  ],
                  "episodes": [],
                  "episodic_events": [],
                  "long_term": [
                    {
                      "memory_id": "ltm_1",
                      "category": "preference",
                      "content": "Prefer daemon-first integrations.",
                      "status": "active",
                      "created_at": "2026-03-28T09:00:00Z",
                      "updated_at": "2026-03-29T08:00:00Z"
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
                return (response, data)
            default:
                let notFound = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 404,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                return (notFound, #"{"detail":"not found"}"#.data(using: .utf8) ?? Data())
            }
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let integrations = try await client.listIntegrations()
        let snapshot = try await client.memorySnapshot()

        XCTAssertEqual(integrations.count, 1)
        XCTAssertEqual(integrations.first?.integrationType, "github")
        XCTAssertEqual(integrations.first?.latestRunStatus, "failed")
        XCTAssertEqual(snapshot.workingMemory.first?.title, "current_task")
        XCTAssertEqual(snapshot.longTerm.first?.id, "ltm_1")
    }

    func testListChatSessionsFallsBackToPreviewTitleAndParsesLegacyDate() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            if path == "/chat/sessions" {
                let data = #"""
                {
                  "sessions": [
                    {
                      "session_id": "chat_1",
                      "created_at": "2026-02-17T08:29:27.241382+00:00",
                      "updated_at": "2026-02-17 17:13:57",
                      "title": "",
                      "model": "gpt-5-mini",
                      "last_message_preview": "hello from preview"
                    }
                  ]
                }
                """#.data(using: .utf8) ?? Data()
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            let data = #"{"detail":"not found"}"#.data(using: .utf8) ?? Data()
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let sessions = try await client.listChatSessions()

        XCTAssertEqual(sessions.count, 1)
        XCTAssertEqual(sessions.first?.title, "hello from preview")
    }

    func testSendChatMessageParsesStreamingSSECompletedEvent() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            if path == "/chat/send" {
                let data = """
                data: {"type":"session","payload":{"session_id":"chat_stream_1"}}

                data: {"type":"token","payload":{"text":"Hello"}}

                data: {"type":"token","payload":{"text":" world"}}

                data: {"type":"completed","payload":{"session_id":"chat_stream_1","text":"Hello world"}}

                """.data(using: .utf8) ?? Data()
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "text/event-stream"]
                )!
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            let data = #"{"detail":"not found"}"#.data(using: .utf8) ?? Data()
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        let message = try await client.sendChatMessage(sessionId: "chat_stream_1", text: "hi")

        XCTAssertEqual(message.sessionId, "chat_stream_1")
        XCTAssertEqual(message.role, .assistant)
        XCTAssertEqual(message.text, "Hello world")
    }

    func testSendChatMessageStreamEmitsToolAndCompletionEvents() async {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)

        URLProtocolStub.handler = { request in
            let path = request.url?.path ?? ""
            if path == "/chat/send" {
                let data = """
                data: {"type":"session","payload":{"session_id":"chat_stream_2"}}

                data: {"type":"turn_start","payload":{"turn_number":3}}

                data: {"type":"thinking","payload":{"text":"Planning response"}}

                data: {"type":"tool_call","payload":{"name":"run_command","arguments":{"command":"sb status"}}}

                data: {"type":"tool_result","payload":{"name":"run_command","result":{"ok":true}}}

                data: {"type":"token","payload":{"text":"Done"}}

                data: {"type":"completed","payload":{"session_id":"chat_stream_2","text":"Done"}}

                """.data(using: .utf8) ?? Data()
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "text/event-stream"]
                )!
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            let data = #"{"detail":"not found"}"#.data(using: .utf8) ?? Data()
            return (response, data)
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        var sawSession = false
        var sawTurnStart = false
        var sawToolCall = false
        var sawCompletion = false

        for await event in client.sendChatMessageStream(sessionId: nil, text: "hi") {
            switch event {
            case .session(let sid):
                sawSession = sid == "chat_stream_2"
            case .thinking(let text):
                if text == "Turn 3 started" {
                    sawTurnStart = true
                }
            case .toolCall(let name, let args):
                sawToolCall = name == "run_command" && (args?.contains("sb status") ?? false)
            case .completed(let sid, let text):
                sawCompletion = sid == "chat_stream_2" && text == "Done"
            default:
                continue
            }
        }

        XCTAssertTrue(sawSession)
        XCTAssertTrue(sawTurnStart)
        XCTAssertTrue(sawToolCall)
        XCTAssertTrue(sawCompletion)
    }

    func testSendChatMessageStreamIncludesAgentProfileInRequest() async {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [URLProtocolStub.self]
        let session = URLSession(configuration: config)
        let expectedProfile = "travel"
        let expectedProvider = "gemini"
        let expectedModel = "gemini-2.0-flash"
        var capturedBody: Data?

        func requestBody(_ request: URLRequest) -> Data? {
            if let body = request.httpBody {
                return body
            }
            guard let stream = request.httpBodyStream else { return nil }
            stream.open()
            defer { stream.close() }
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 1024)
            while stream.hasBytesAvailable {
                let read = stream.read(&buffer, maxLength: buffer.count)
                if read < 0 { return nil }
                if read == 0 { break }
                data.append(buffer, count: read)
            }
            return data
        }

        URLProtocolStub.handler = { request in
            if request.url?.path == "/chat/send" {
                capturedBody = requestBody(request)
                let data = """
                data: {"type":"completed","payload":{"session_id":"chat_stream_profile","text":"ok"}}

                """.data(using: .utf8) ?? Data()
                let response = HTTPURLResponse(
                    url: request.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "text/event-stream"]
                )!
                return (response, data)
            }

            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 404,
                httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            return (response, Data())
        }

        let client = SBClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session, authToken: "token")
        for await _ in client.sendChatMessageStream(
            sessionId: "chat_stream_profile",
            text: "hi",
            agentProfile: expectedProfile,
            provider: expectedProvider,
            model: expectedModel
        ) {}

        guard let capturedBody else {
            return XCTFail("Missing chat request body")
        }
        guard
            let object = try? JSONSerialization.jsonObject(with: capturedBody) as? [String: Any],
            let actual = object["agent_profile"] as? String
        else {
            return XCTFail("Missing agent_profile in chat request body")
        }
        XCTAssertEqual(actual, expectedProfile)
        XCTAssertEqual(object["provider"] as? String, expectedProvider)
        XCTAssertEqual(object["model"] as? String, expectedModel)
    }

    @MainActor
    func testAppStateCancelRunCallsHandlerAndStoresLastCommand() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let appState = AppState(defaults: defaults, mockStore: MockStore(), liveStore: MockStore())
        appState.activeRun = SBRun(
            id: "run_active",
            title: "sb status",
            status: .running,
            startedAt: Date(),
            durationMs: nil,
            costUsd: nil,
            trigger: "command_runner"
        )

        var cancelled = false
        appState.registerActiveRunCancel { cancelled = true }
        appState.cancelActiveRun()
        appState.rememberLastCommand("sb status --json")

        XCTAssertTrue(cancelled)
        XCTAssertEqual(appState.activeRun?.status, .canceled)
        XCTAssertEqual(appState.lastCommand, "sb status --json")

        let reloaded = AppState(defaults: defaults, mockStore: MockStore(), liveStore: MockStore())
        XCTAssertEqual(reloaded.lastCommand, "sb status --json")
    }

    @MainActor
    func testAppStateSupportsOperationsAndMemorySections() {
        let appState = AppState(defaults: UserDefaults.standard, mockStore: MockStore(), liveStore: MockStore())
        appState.selectedSidebarSection = .operations
        XCTAssertEqual(appState.selectedSidebarSection.rawValue, "Operations")

        appState.selectedSidebarSection = .memory
        XCTAssertEqual(appState.selectedSidebarSection.rawValue, "Memory")
    }

    @MainActor
    func testAppStateDiagnosticsCommandActionOpensCommandRunner() async {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let appState = AppState(defaults: defaults, mockStore: MockStore(), liveStore: MockStore())
        appState.uiMode = .live
        let action = SBServiceDiagnosticsAction(
            kind: .openCommand,
            title: "Inspect Schema Drift",
            subtitle: "Check local CLI schema status before falling back again",
            rawCommand: "sb ui-schema --check",
            expectedPath: "sb ui-schema"
        )

        await appState.performDiagnosticsAction(action)

        XCTAssertEqual(appState.selectedSidebarSection, .commandRunner)
        XCTAssertEqual(appState.commandRunnerPreselectedPath, "sb ui-schema")
        XCTAssertEqual(appState.commandRunnerPrefilledRawCommand, "sb ui-schema --check")
        XCTAssertEqual(appState.commandRunnerOriginTitle, "LIVE mode is degraded")
        XCTAssertEqual(appState.commandRunnerOriginSubtitle, "The daemon is unreachable or the app is relying on local fallback paths.")
        XCTAssertEqual(appState.lastCommand, "sb ui-schema --check")
    }

    @MainActor
    func testAppStateExposesDiagnosticsRecoveryActionsInLiveMode() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let appState = AppState(defaults: defaults, mockStore: MockStore(), liveStore: MockStore())
        appState.uiMode = .live

        let actionTitles = appState.serviceDiagnosticsActions.map(\.title)

        XCTAssertTrue(actionTitles.contains("Start Daemon"))
        XCTAssertTrue(actionTitles.contains("Open Settings"))
        XCTAssertTrue(actionTitles.contains("Inspect Schema Drift"))
    }

    @MainActor
    func testAppStateNormalizesLegacyDaemonURLAndScheme() {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }

        defaults.set("127.0.0.1:8787", forKey: "SB_DAEMON_URL_STORED")
        let appState = AppState(defaults: defaults, mockStore: MockStore(), liveStore: MockStore())
        XCTAssertEqual(appState.daemonURL, "http://127.0.0.1:8765")

        appState.daemonURL = "localhost:8787/health"
        XCTAssertEqual(appState.daemonURL, "http://localhost:8765")
    }

    @MainActor
    func testAppStateStartDaemonDoesNotLaunchWhenHealthRespondsButLiveAuthFails() async {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }
        defaults.set("http://127.0.0.1:9999", forKey: "SB_DAEMON_URL_STORED")

        let fakeDaemon = FakeDaemonController()
        fakeDaemon.healthCheckResult = true
        let appState = AppState(
            defaults: defaults,
            mockStore: MockStore(),
            liveStore: LiveStore(client: nil, fallback: MockStore()),
            daemonController: fakeDaemon
        )

        await appState.startDaemon()

        XCTAssertEqual(fakeDaemon.startCallCount, 0)
        XCTAssertTrue(appState.daemonControlMessage?.contains("auth failed") ?? false)
    }

    @MainActor
    func testAppStateStartDaemonReportsPortReclaimFailure() async {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }
        defaults.set("http://127.0.0.1:9999", forKey: "SB_DAEMON_URL_STORED")

        let fakeDaemon = FakeDaemonController()
        fakeDaemon.healthCheckResult = false
        fakeDaemon.defaultIsPortListening = true
        fakeDaemon.stopByPortResult = false
        fakeDaemon.lastErrorMessage = "operation not permitted"
        let appState = AppState(
            defaults: defaults,
            mockStore: MockStore(),
            liveStore: LiveStore(client: nil, fallback: MockStore()),
            daemonController: fakeDaemon
        )

        await appState.startDaemon()

        XCTAssertEqual(fakeDaemon.startCallCount, 0)
        XCTAssertTrue(appState.daemonControlMessage?.contains("Could not reclaim it") ?? false)
        XCTAssertTrue(appState.daemonControlMessage?.contains("operation not permitted") ?? false)
    }

    @MainActor
    func testAppStateStopDaemonKeepsCleanupFailureDetails() async {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }
        defaults.set("http://127.0.0.1:9999", forKey: "SB_DAEMON_URL_STORED")

        let fakeDaemon = FakeDaemonController()
        fakeDaemon.isRunning = true
        fakeDaemon.defaultIsPortListening = true
        fakeDaemon.portListeningResponses = [true, false]
        fakeDaemon.stopByPortResult = false
        fakeDaemon.lastErrorMessage = "operation not permitted"
        let appState = AppState(
            defaults: defaults,
            mockStore: MockStore(),
            liveStore: LiveStore(client: nil, fallback: MockStore()),
            daemonController: fakeDaemon
        )

        await appState.stopDaemon()

        XCTAssertTrue(appState.daemonControlMessage?.contains("cleanup failed") ?? false)
        XCTAssertTrue(appState.daemonControlMessage?.contains("operation not permitted") ?? false)
    }

    @MainActor
    func testAppStateStartDaemonSurfacesChildExitMessage() async {
        let suiteName = "SecondBrainMacTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suiteName) else {
            return XCTFail("Could not create isolated defaults suite")
        }
        defaults.removePersistentDomain(forName: suiteName)
        defer { defaults.removePersistentDomain(forName: suiteName) }
        defaults.set("http://127.0.0.1:9999", forKey: "SB_DAEMON_URL_STORED")

        let fakeDaemon = FakeDaemonController()
        fakeDaemon.healthCheckResponses = Array(repeating: false, count: 16)
        fakeDaemon.exitFailureMessage = "bind failed on 127.0.0.1:9999"
        let appState = AppState(
            defaults: defaults,
            mockStore: MockStore(),
            liveStore: LiveStore(client: nil, fallback: MockStore()),
            daemonController: fakeDaemon
        )

        await appState.startDaemon()

        XCTAssertEqual(fakeDaemon.startCallCount, 1)
        XCTAssertTrue(appState.daemonControlMessage?.contains("Daemon exited during startup") ?? false)
        XCTAssertTrue(appState.daemonControlMessage?.contains("bind failed on 127.0.0.1:9999") ?? false)
    }
}

private final class FakeDaemonController: DaemonControlling {
    var isRunning: Bool = false
    var lastErrorMessage: String?
    var healthCheckResult: Bool = false
    var healthCheckResponses: [Bool] = []
    var defaultIsPortListening: Bool = false
    var portListeningResponses: [Bool] = []
    var stopByPortResult: Bool = false
    var startCallCount: Int = 0
    var exitFailureMessage: String?

    func configuredStartCommand() -> String? { nil }

    func daemonPort(daemonURL: String) -> Int {
        URL(string: daemonURL)?.port ?? 8765
    }

    func defaultStartCommand(daemonURL: String, workspacePath: String, pythonPath: String?) -> String {
        "sb serve --port \(daemonPort(daemonURL: daemonURL))"
    }

    func resolvedStartCommand(daemonURL: String, workspacePath: String, pythonPath: String?) -> String {
        defaultStartCommand(daemonURL: daemonURL, workspacePath: workspacePath, pythonPath: pythonPath)
    }

    func start(command: String, workspacePath: String, envOverrides: [String : String]?) throws {
        startCallCount += 1
        isRunning = true
    }

    func stopIfRunning() {
        isRunning = false
    }

    func isPortListening(daemonURL: String) -> Bool {
        if !portListeningResponses.isEmpty {
            return portListeningResponses.removeFirst()
        }
        return defaultIsPortListening
    }

    func stopByPort(daemonURL: String) -> Bool {
        stopByPortResult
    }

    func healthCheck(urlString: String) async -> Bool {
        if !healthCheckResponses.isEmpty {
            return healthCheckResponses.removeFirst()
        }
        return healthCheckResult
    }

    func pollExitFailure() -> String? {
        guard let exitFailureMessage else { return nil }
        isRunning = false
        lastErrorMessage = exitFailureMessage
        self.exitFailureMessage = nil
        return lastErrorMessage
    }
}

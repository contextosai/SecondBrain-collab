import XCTest
@testable import SecondBrainMac

final class ModelDecodingTests: XCTestCase {
    func testDecodeCommandFromJSON() throws {
        let json = """
        {
          "path": ["sb", "tasks", "run"],
          "title": "Run Task",
          "description": "Execute task graph",
          "flags": [
            {
              "name": "--json",
              "type": "bool",
              "defaultValue": "false",
              "help": "JSON output",
              "required": false,
              "enumValues": null,
              "allowsMultiple": true
            }
          ],
          "riskLevel": "high"
        }
        """.data(using: .utf8)!

        let command = try JSONDecoder.secondBrainDecoder().decode(SBCommand.self, from: json)
        XCTAssertEqual(command.path, ["sb", "tasks", "run"])
        XCTAssertEqual(command.flags.first?.type, .bool)
        XCTAssertEqual(command.flags.first?.allowsMultiple, true)
        XCTAssertEqual(command.riskLevel, .high)
    }

    func testDecodeChatSessionFromAPIPayload() throws {
        let iso = ISO8601DateFormatter().string(from: Date())
        let payload = """
        {
          "id": "chat_1",
          "title": "Ops",
          "updatedAt": "\(iso)",
          "tags": ["ops"],
          "modelName": "gpt-5-mini",
          "costUsd": 0.2,
          "latencyMs": 320
        }
        """.data(using: .utf8)!

        let session = try JSONDecoder.secondBrainDecoder().decode(SBChatSession.self, from: payload)
        XCTAssertEqual(session.id, "chat_1")
        XCTAssertEqual(session.modelName, "gpt-5-mini")
        XCTAssertEqual(session.tags, ["ops"])
    }

    func testServiceDiagnosticsActionsPreferSchemaRepairCommandsOnDrift() {
        let diagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: true,
            serviceName: "sb-serve",
            localSchemaVersion: "1",
            daemonSchemaVersion: "remote-v2",
            localRootCommand: "sb",
            daemonRootCommand: "sbx",
            localCommandCount: 579,
            daemonCommandCount: 1,
            schemaSource: "daemon",
            fallbackReason: nil,
            warningMessage: "Schema version mismatch local=1 daemon=remote-v2. Root command mismatch local=sb daemon=sbx.",
            errorMessage: nil
        )
        let commands = [
            SBCommand(path: ["sb", "ui-schema"], title: "UI Schema", description: "Inspect schema", flags: [], riskLevel: .readOnly)
        ]

        let actions = SBServiceDiagnosticsAction.derive(from: diagnostics, availableCommands: commands)

        XCTAssertEqual(actions.map(\.title), [
            "Retry Diagnostics",
            "Regenerate Local Schema",
            "Inspect Schema Drift",
        ])
        XCTAssertEqual(actions.last?.rawCommand, "sb ui-schema --check")
    }

    func testServiceDiagnosticsActionsOfferDaemonRecoveryWhenUnreachable() {
        let diagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: false,
            serviceName: nil,
            localSchemaVersion: "1",
            daemonSchemaVersion: nil,
            localRootCommand: "sb",
            daemonRootCommand: nil,
            localCommandCount: 579,
            daemonCommandCount: nil,
            schemaSource: "local-fallback",
            fallbackReason: "Using local CLI schema fallback because daemon schema could not be loaded.",
            warningMessage: nil,
            errorMessage: "Connection refused"
        )
        let commands = [
            SBCommand(path: ["sb", "serve"], title: "Serve", description: "Run daemon", flags: [], riskLevel: .readOnly),
            SBCommand(path: ["sb", "ui-schema"], title: "UI Schema", description: "Inspect schema", flags: [], riskLevel: .readOnly),
        ]

        let actions = SBServiceDiagnosticsAction.derive(from: diagnostics, availableCommands: commands)

        XCTAssertEqual(actions.map(\.title), [
            "Start Daemon",
            "Open Settings",
            "Inspect Schema Drift",
        ])
        XCTAssertEqual(actions.first?.expectedPath, "sb serve")
    }

    func testServiceDiagnosticsSummaryUsesWarningToneForLiveSchemaDrift() {
        let diagnostics = SBServiceDiagnostics(
            modeLabel: "LIVE",
            daemonReachable: true,
            serviceName: "sb-serve",
            localSchemaVersion: "1",
            daemonSchemaVersion: "remote-v2",
            localRootCommand: "sb",
            daemonRootCommand: "sbx",
            localCommandCount: 579,
            daemonCommandCount: 1,
            schemaSource: "daemon",
            fallbackReason: nil,
            warningMessage: "Schema version mismatch local=1 daemon=remote-v2.",
            errorMessage: nil
        )

        let summary = SBServiceDiagnosticsSummary.derive(mode: .live, diagnostics: diagnostics)

        XCTAssertEqual(summary.title, "Schema drift needs attention")
        XCTAssertEqual(summary.tone, .warning)
        XCTAssertEqual(summary.detail, "Schema version mismatch local=1 daemon=remote-v2.")
    }

    func testServiceDiagnosticsSummaryUsesInfoToneForMockMode() {
        let diagnostics = SBServiceDiagnostics.mock(local: (schemaVersion: "1", rootCommand: "sb", commandCount: 579))

        let summary = SBServiceDiagnosticsSummary.derive(mode: .mock, diagnostics: diagnostics)

        XCTAssertEqual(summary.title, "MOCK mode is active")
        XCTAssertEqual(summary.tone, .info)
    }
}

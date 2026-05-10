import XCTest
@testable import SecondBrainMac

final class LocalCLIParityTests: XCTestCase {
    func testLoadCommandsParsesSchemaFromExplicitPath() throws {
        let temporaryDirectory = FileManager.default.temporaryDirectory
            .appendingPathComponent("SecondBrainMacTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: temporaryDirectory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: temporaryDirectory) }

        let schemaURL = temporaryDirectory.appendingPathComponent("cli_schema.json")
        let schema = #"""
        {
          "commands": [
            {
              "path": ["sb", "demo"],
              "name": "demo",
              "description": "Demo group",
              "kind": "group",
              "effect": "read_only",
              "flags": [],
              "arguments": []
            },
            {
              "path": ["sb", "demo", "run"],
              "name": "run",
              "description": "Run demo",
              "help": "Execute demo command",
              "kind": "command",
              "effect": "read_only",
              "flags": [
                {
                  "name": "json",
                  "flags": ["--json"],
                  "type": "boolean",
                  "default": false,
                  "help": "Output JSON",
                  "required": false,
                  "choices": [],
                  "is_bool_flag": true,
                  "multiple": false
                },
                {
                  "name": "tag",
                  "flags": ["--tag"],
                  "type": "text",
                  "default": null,
                  "help": "Repeatable tag",
                  "required": false,
                  "choices": [],
                  "is_bool_flag": false,
                  "multiple": true
                }
              ],
              "arguments": [
                {
                  "name": "target",
                  "type": "text",
                  "default": null,
                  "help": "Target value",
                  "required": true,
                  "choices": [],
                  "multiple": false
                }
              ]
            }
          ]
        }
        """#
        try schema.write(to: schemaURL, atomically: true, encoding: .utf8)

        setenv("SB_UI_SCHEMA_PATH", schemaURL.path, 1)
        defer { unsetenv("SB_UI_SCHEMA_PATH") }

        let commands = SBLocalCLIParity.loadCommands(forceRefresh: true)
        XCTAssertNotNil(commands)
        guard let command = commands?.first(where: { $0.path == ["sb", "demo", "run"] }) else {
            return XCTFail("Expected schema command to be loaded")
        }
        XCTAssertEqual(command.riskLevel, .readOnly)
        XCTAssertTrue(command.flags.contains(where: { $0.isPositional && $0.name == "target" }))
        XCTAssertTrue(command.flags.contains(where: { $0.name == "--json" && $0.type == .bool }))
        XCTAssertTrue(command.flags.contains(where: { $0.name == "--tag" && $0.allowsMultiple == true }))
    }

    func testRunLocalCommandExecutesShellCommand() async {
        let result = await SBLocalCLIParity.runLocalCommand(command: "echo parity_ok")
        XCTAssertNotNil(result)
        XCTAssertEqual(result?.exitCode, 0)
        XCTAssertTrue(result?.output.contains("parity_ok") ?? false)
    }

    func testLoadRepoSnapshotReadsWorkspaceGitState() async throws {
        let temporaryDirectory = FileManager.default.temporaryDirectory
            .appendingPathComponent("SecondBrainMacRepo-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: temporaryDirectory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: temporaryDirectory) }

        try runShell("git init", workspacePath: temporaryDirectory.path)

        let trackedFile = temporaryDirectory.appendingPathComponent("tracked.txt")
        try "first\n".write(to: trackedFile, atomically: true, encoding: .utf8)
        try runShell("git add tracked.txt", workspacePath: temporaryDirectory.path)
        try "first\nsecond\n".write(to: trackedFile, atomically: true, encoding: .utf8)

        let untrackedFile = temporaryDirectory.appendingPathComponent("scratch.txt")
        try "draft\n".write(to: untrackedFile, atomically: true, encoding: .utf8)

        let snapshot = await SBLocalCLIParity.loadRepoSnapshot(workspacePathOverride: temporaryDirectory.path)

        XCTAssertNil(snapshot.errorMessage)
        XCTAssertEqual(snapshot.stagedCount, 1)
        XCTAssertEqual(snapshot.unstagedCount, 1)
        XCTAssertEqual(snapshot.untrackedCount, 1)
        XCTAssertEqual(snapshot.file(path: "tracked.txt")?.statusLabel, "Staged + Modified")
        XCTAssertEqual(snapshot.file(path: "scratch.txt")?.statusLabel, "Untracked")
    }

    func testLocalSchemaMetadataNormalizesNumericSchemaVersion() throws {
        let temporaryDirectory = FileManager.default.temporaryDirectory
            .appendingPathComponent("SecondBrainMacTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: temporaryDirectory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: temporaryDirectory) }

        let schemaURL = temporaryDirectory.appendingPathComponent("cli_schema.json")
        let schema = #"""
        {
          "schema_version": 1,
          "root_command": "sb",
          "stats": { "commands": 1, "total": 2 },
          "commands": [
            {
              "path": ["sb", "demo"],
              "description": "Demo",
              "kind": "group",
              "effect": "read_only",
              "flags": [],
              "arguments": []
            },
            {
              "path": ["sb", "doctor"],
              "description": "Doctor",
              "kind": "command",
              "effect": "read_only",
              "flags": [],
              "arguments": []
            }
          ]
        }
        """#
        try schema.write(to: schemaURL, atomically: true, encoding: .utf8)

        setenv("SB_UI_SCHEMA_PATH", schemaURL.path, 1)
        defer { unsetenv("SB_UI_SCHEMA_PATH") }

        let metadata = SBLocalCLIParity.localSchemaMetadata()
        XCTAssertEqual(metadata?.schemaVersion, "1")
        XCTAssertEqual(metadata?.rootCommand, "sb")
        XCTAssertEqual(metadata?.commandCount, 1)
    }

    private func runShell(_ command: String, workspacePath: String) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/zsh")
        process.arguments = ["-lc", command]
        process.currentDirectoryURL = URL(fileURLWithPath: workspacePath, isDirectory: true)

        do {
            try process.run()
            process.waitUntilExit()
        } catch {
            XCTFail("Failed to launch shell command: \(command)")
            throw error
        }

        XCTAssertEqual(process.terminationStatus, 0, "Shell command failed: \(command)")
    }
}

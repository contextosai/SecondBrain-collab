import XCTest
@testable import SecondBrainMac

final class DaemonControllerTests: XCTestCase {
    func testDaemonPortParsingAndFallback() {
        let controller = DaemonController()
        XCTAssertEqual(controller.daemonPort(daemonURL: "http://127.0.0.1:9911"), 9911)
        XCTAssertEqual(controller.daemonPort(daemonURL: "invalid-url"), 8765)
    }

    func testDefaultStartCommandIncludesWorkspaceVenvAndDaemonPort() {
        let controller = DaemonController()
        let command = controller.defaultStartCommand(
            daemonURL: "http://127.0.0.1:9999",
            workspacePath: "/opt/SecondBrain"
        )

        XCTAssertTrue(command.contains(".venv/bin/python"))
        XCTAssertTrue(command.contains("--port 9999"))
        XCTAssertTrue(command.contains("cd '/opt/SecondBrain'"))
    }

    func testStartThrowsWhenCommandExitsImmediately() {
        let controller = DaemonController()

        XCTAssertThrowsError(
            try controller.start(command: "echo fail >&2; exit 7", workspacePath: "/opt/SecondBrain")
        ) { error in
            guard case DaemonController.DaemonControllerError.launchFailed(let message) = error else {
                return XCTFail("Unexpected error type: \(error)")
            }
            XCTAssertTrue(message.contains("fail"))
        }
        XCTAssertFalse(controller.isRunning)
    }

    func testStartAndStopLongRunningProcess() throws {
        let controller = DaemonController()
        try controller.start(command: "sleep 5", workspacePath: "/opt/SecondBrain")

        XCTAssertTrue(controller.isRunning)

        controller.stopIfRunning()
        XCTAssertFalse(controller.isRunning)
    }

    func testPollExitFailureCapturesDeferredDaemonExitMessage() throws {
        let controller = DaemonController()
        try controller.start(
            command: "sleep 1; echo bind failed >&2; exit 1",
            workspacePath: "/opt/SecondBrain"
        )

        XCTAssertTrue(controller.isRunning)
        usleep(1_300_000)

        let failure = controller.pollExitFailure()
        XCTAssertEqual(failure, "bind failed")
        XCTAssertFalse(controller.isRunning)
        XCTAssertEqual(controller.lastErrorMessage, "bind failed")
    }

    func testStopByPortTerminatesExternalListener() throws {
        let controller = DaemonController()
        let port = Int.random(in: 20000...45000)

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-m", "http.server", "\(port)", "--bind", "127.0.0.1"]
        proc.standardOutput = Pipe()
        proc.standardError = Pipe()
        try proc.run()
        defer {
            if proc.isRunning {
                proc.terminate()
                proc.waitUntilExit()
            }
        }

        var listening = false
        for _ in 0..<20 {
            if controller.isPortListening(daemonURL: "http://127.0.0.1:\(port)") {
                listening = true
                break
            }
            usleep(100_000)
        }

        if !listening, !proc.isRunning {
            throw XCTSkip("Could not start test listener on port \(port).")
        }

        XCTAssertTrue(listening)
        XCTAssertTrue(controller.stopByPort(daemonURL: "http://127.0.0.1:\(port)"))

        var stopped = false
        for _ in 0..<20 {
            if !controller.isPortListening(daemonURL: "http://127.0.0.1:\(port)") {
                stopped = true
                break
            }
            usleep(100_000)
        }
        XCTAssertTrue(stopped)
    }

    func testWorkspaceEnvLoadsDotEnvIntoProcessEnvironment() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("sbmac_env_\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let envFile = root.appendingPathComponent(".env")
        let content = """
        OPENAI_API_KEY=from-dotenv
        export GOOGLE_API_KEY="google-value"
        ANTHROPIC_API_KEY='anthropic-value'
        """
        try content.write(to: envFile, atomically: true, encoding: .utf8)

        let merged = SBWorkspaceEnv.mergedEnvironment(base: [:], workspacePath: root.path)
        XCTAssertEqual(merged["OPENAI_API_KEY"], "from-dotenv")
        XCTAssertEqual(merged["GOOGLE_API_KEY"], "google-value")
        XCTAssertEqual(merged["ANTHROPIC_API_KEY"], "anthropic-value")
        XCTAssertTrue((merged["PATH"] ?? "").contains("/usr/bin"))
    }
}

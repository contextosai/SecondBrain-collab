import Foundation

protocol DaemonControlling: AnyObject {
    var isRunning: Bool { get }
    var lastErrorMessage: String? { get }

    func configuredStartCommand() -> String?
    func daemonPort(daemonURL: String) -> Int
    func defaultStartCommand(daemonURL: String, workspacePath: String, pythonPath: String?) -> String
    func resolvedStartCommand(daemonURL: String, workspacePath: String, pythonPath: String?) -> String
    func start(command: String, workspacePath: String, envOverrides: [String: String]?) throws
    func stopIfRunning()
    func isPortListening(daemonURL: String) -> Bool
    func stopByPort(daemonURL: String) -> Bool
    func healthCheck(urlString: String) async -> Bool
    func pollExitFailure() -> String?
}

enum SBWorkspaceEnv {
    private static let defaultPath = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

    static func mergedEnvironment(base: [String: String], workspacePath: String) -> [String: String] {
        mergedEnvironment(base: base, workspacePath: workspacePath, overrides: nil)
    }

    static func mergedEnvironment(
        base: [String: String],
        workspacePath: String,
        overrides: [String: String]?
    ) -> [String: String] {
        var env = base
        env["PATH"] = normalizedPath(env["PATH"])

        let envURL = URL(fileURLWithPath: workspacePath).appendingPathComponent(".env")
        let fileValues = parseDotEnvFile(at: envURL)
        for (key, value) in fileValues where !key.isEmpty {
            env[key] = value
        }
        if let overrides {
            for (key, value) in overrides {
                let trimmedKey = key.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmedKey.isEmpty else { continue }
                let trimmedValue = value.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmedValue.isEmpty else { continue }
                env[trimmedKey] = trimmedValue
            }
        }
        return env
    }

    static func workspaceDotEnvValues(workspacePath: String) -> [String: String] {
        let envURL = URL(fileURLWithPath: workspacePath).appendingPathComponent(".env")
        return parseDotEnvFile(at: envURL)
    }

    private static func normalizedPath(_ raw: String?) -> String {
        let trimmed = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return defaultPath }

        let parts = trimmed.split(separator: ":").map(String.init)
        let required = ["/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        var merged = parts
        for entry in required where !merged.contains(entry) {
            merged.append(entry)
        }
        return merged.joined(separator: ":")
    }

    private static func parseDotEnvFile(at url: URL) -> [String: String] {
        guard let text = try? String(contentsOf: url, encoding: .utf8) else { return [:] }
        var values: [String: String] = [:]
        for rawLine in text.components(separatedBy: .newlines) {
            guard let (key, value) = parseDotEnvLine(rawLine) else { continue }
            values[key] = value
        }
        return values
    }

    private static func parseDotEnvLine(_ raw: String) -> (String, String)? {
        var line = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !line.isEmpty, !line.hasPrefix("#") else { return nil }
        if line.hasPrefix("export ") {
            line = String(line.dropFirst("export ".count)).trimmingCharacters(in: .whitespacesAndNewlines)
        }

        guard let split = line.firstIndex(of: "=") else { return nil }
        let key = String(line[..<split]).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { return nil }
        var value = String(line[line.index(after: split)...]).trimmingCharacters(in: .whitespacesAndNewlines)

        if value.hasPrefix("'"), value.hasSuffix("'"), value.count >= 2 {
            value = String(value.dropFirst().dropLast())
        } else if value.hasPrefix("\""), value.hasSuffix("\""), value.count >= 2 {
            value = String(value.dropFirst().dropLast())
            value = value
                .replacingOccurrences(of: "\\n", with: "\n")
                .replacingOccurrences(of: "\\r", with: "\r")
                .replacingOccurrences(of: "\\t", with: "\t")
                .replacingOccurrences(of: "\\\"", with: "\"")
                .replacingOccurrences(of: "\\\\", with: "\\")
        } else if let hash = value.firstIndex(of: "#") {
            value = String(value[..<hash]).trimmingCharacters(in: .whitespacesAndNewlines)
        }

        return (key, value)
    }
}

final class DaemonController: DaemonControlling {
    enum DaemonControllerError: LocalizedError {
        case launchFailed(String)

        var errorDescription: String? {
            switch self {
            case .launchFailed(let message):
                return message
            }
        }
    }

    private var process: Process?
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private(set) var lastErrorMessage: String?
    private let fileManager = FileManager.default

    func configuredStartCommand() -> String? {
        let raw = ProcessInfo.processInfo.environment["SB_DAEMON_START_CMD"]?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let raw, !raw.isEmpty else { return nil }
        return raw
    }

    func daemonPort(daemonURL: String) -> Int {
        URL(string: daemonURL)?.port ?? 8765
    }

    func defaultStartCommand(daemonURL: String, workspacePath: String, pythonPath: String? = nil) -> String {
        let port = daemonPort(daemonURL: daemonURL)
        let quotedWorkspace = shellQuote(workspacePath)
        let preferredPython = pythonPath?.trimmingCharacters(in: .whitespacesAndNewlines)
        let preferredBranch: String
        if let preferredPython, !preferredPython.isEmpty {
            let quotedPython = shellQuote(preferredPython)
            preferredBranch = "if [ -x \(quotedPython) ]; then exec \(quotedPython) -m brain.cli serve --port \(port); elif "
        } else {
            preferredBranch = "if "
        }
        return """
        cd \(quotedWorkspace) && \(preferredBranch)[ -x ".venv/bin/python" ]; then exec .venv/bin/python -m brain.cli serve --port \(port); elif command -v sb >/dev/null 2>&1; then exec sb serve --port \(port); elif command -v uv >/dev/null 2>&1; then exec uv run python -m brain.cli serve --port \(port); elif command -v python3 >/dev/null 2>&1; then exec python3 -m brain.cli serve --port \(port); else echo "Could not find configured python path, .venv python, sb, uv, or python3 on PATH." 1>&2; exit 127; fi
        """
    }

    func resolvedStartCommand(daemonURL: String, workspacePath: String, pythonPath: String? = nil) -> String {
        configuredStartCommand() ?? defaultStartCommand(
            daemonURL: daemonURL,
            workspacePath: workspacePath,
            pythonPath: pythonPath
        )
    }

    var isRunning: Bool {
        guard let process else { return false }
        return process.isRunning
    }

    func start(command: String, workspacePath: String, envOverrides: [String: String]? = nil) throws {
        lastErrorMessage = nil
        if let process, process.isRunning {
            return
        }
        guard FileManager.default.fileExists(atPath: workspacePath) else {
            let message = "Workspace path does not exist: \(workspacePath)"
            lastErrorMessage = message
            throw DaemonControllerError.launchFailed(message)
        }
        if process != nil {
            self.process = nil
            stdoutPipe = nil
            stderrPipe = nil
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/zsh")
        proc.arguments = ["-lc", command]
        proc.currentDirectoryURL = URL(fileURLWithPath: workspacePath, isDirectory: true)
        proc.environment = SBWorkspaceEnv.mergedEnvironment(
            base: ProcessInfo.processInfo.environment,
            workspacePath: workspacePath,
            overrides: envOverrides
        )
        let out = Pipe()
        let err = Pipe()
        proc.standardOutput = out
        proc.standardError = err
        try proc.run()
        usleep(250_000)
        if !proc.isRunning {
            stdoutPipe = out
            stderrPipe = err
            let message = consumeProcessOutput(defaultMessage: "Daemon process exited immediately.")
            lastErrorMessage = message
            throw DaemonControllerError.launchFailed(message)
        }
        process = proc
        stdoutPipe = out
        stderrPipe = err
    }

    func stopIfRunning() {
        lastErrorMessage = nil
        guard let proc = process else { return }
        if proc.isRunning {
            proc.terminate()
            usleep(150_000)
            if proc.isRunning {
                proc.interrupt()
            }
        }
        process = nil
        stdoutPipe = nil
        stderrPipe = nil
    }

    func isPortListening(daemonURL: String) -> Bool {
        let port = daemonPort(daemonURL: daemonURL)
        guard let (_, stdout, _) = runShell("\(shellQuote(resolveBinaryPath(candidates: ["/usr/sbin/lsof", "/usr/bin/lsof"], fallback: "lsof"))) -ti tcp:\(port) -sTCP:LISTEN 2>/dev/null || true") else {
            return false
        }
        return !stdout.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    func stopByPort(daemonURL: String) -> Bool {
        lastErrorMessage = nil
        let port = daemonPort(daemonURL: daemonURL)
        let pids = listeningPIDs(port: port)
        guard !pids.isEmpty else {
            if lastErrorMessage == nil {
                lastErrorMessage = "No listening process found on port \(port)."
            }
            return false
        }

        let termResult = sendSignal(signal: nil, to: pids)
        if !termResult.success {
            lastErrorMessage = termResult.errorMessage ?? "Failed to send termination signal to port \(port) listeners."
            return false
        }
        if waitForPortToClose(daemonURL: daemonURL, attempts: 8, intervalUs: 150_000) {
            return true
        }

        let killResult = sendSignal(signal: "KILL", to: pids)
        if !killResult.success {
            lastErrorMessage = killResult.errorMessage ?? "Failed to force-stop listeners on port \(port)."
            return false
        }
        let stopped = waitForPortToClose(daemonURL: daemonURL, attempts: 8, intervalUs: 100_000)
        if !stopped, lastErrorMessage == nil {
            lastErrorMessage = "Process on port \(port) did not terminate after TERM/KILL."
        }
        return stopped
    }

    func healthCheck(urlString: String) async -> Bool {
        guard let baseURL = URL(string: urlString), let healthURL = URL(string: "/health", relativeTo: baseURL) else {
            return false
        }

        var request = URLRequest(url: healthURL)
        request.httpMethod = "GET"
        request.timeoutInterval = 2

        do {
            let (_, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse else { return false }
            return (200...299).contains(http.statusCode)
        } catch {
            return false
        }
    }

    func pollExitFailure() -> String? {
        guard let proc = process, !proc.isRunning else { return nil }
        let message = consumeProcessOutput(defaultMessage: "Daemon process exited during startup.")
        process = nil
        stdoutPipe = nil
        stderrPipe = nil
        lastErrorMessage = message
        return message
    }

    private func shellQuote(_ value: String) -> String {
        let escaped = value.replacingOccurrences(of: "'", with: "'\"'\"'")
        return "'\(escaped)'"
    }

    private func runShell(_ command: String) -> (status: Int32, stdout: String, stderr: String)? {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/zsh")
        proc.arguments = ["-lc", command]
        proc.environment = SBWorkspaceEnv.mergedEnvironment(
            base: ProcessInfo.processInfo.environment,
            workspacePath: FileManager.default.currentDirectoryPath
        )
        let out = Pipe()
        let err = Pipe()
        proc.standardOutput = out
        proc.standardError = err
        do {
            try proc.run()
            proc.waitUntilExit()
            let stdoutData = out.fileHandleForReading.readDataToEndOfFile()
            let stderrData = err.fileHandleForReading.readDataToEndOfFile()
            let stdout = String(data: stdoutData, encoding: .utf8) ?? ""
            let stderr = String(data: stderrData, encoding: .utf8) ?? ""
            return (proc.terminationStatus, stdout, stderr)
        } catch {
            return nil
        }
    }

    private func consumeProcessOutput(defaultMessage: String) -> String {
        let stdoutData = stdoutPipe?.fileHandleForReading.readDataToEndOfFile() ?? Data()
        let stderrData = stderrPipe?.fileHandleForReading.readDataToEndOfFile() ?? Data()
        let stdout = String(data: stdoutData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let stderr = String(data: stderrData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let combined = [stderr, stdout].filter { !$0.isEmpty }.joined(separator: "\n")
        return combined.isEmpty ? defaultMessage : combined
    }

    private func listeningPIDs(port: Int) -> [String] {
        let lsof = resolveBinaryPath(candidates: ["/usr/sbin/lsof", "/usr/bin/lsof"], fallback: "lsof")
        guard let (_, stdout, stderr) = runShell("\(shellQuote(lsof)) -ti tcp:\(port) -sTCP:LISTEN 2>/dev/null || true") else {
            lastErrorMessage = "Failed to inspect listening port \(port)."
            return []
        }
        let trimmedErr = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedErr.isEmpty {
            lastErrorMessage = trimmedErr
        }
        return stdout
            .split(whereSeparator: \.isWhitespace)
            .map(String.init)
            .filter { !$0.isEmpty }
    }

    private func sendSignal(signal: String?, to pids: [String]) -> (success: Bool, errorMessage: String?) {
        let killPath = resolveBinaryPath(candidates: ["/bin/kill", "/usr/bin/kill"], fallback: "kill")
        let signalPrefix = signal.map { "-\($0) " } ?? ""
        let args = pids.joined(separator: " ")
        guard let result = runShell("\(shellQuote(killPath)) \(signalPrefix)\(args) 2>&1") else {
            return (false, "Failed to execute kill for pids: \(args)")
        }
        if result.status == 0 {
            return (true, nil)
        }

        let merged = [result.stderr, result.stdout]
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
            .joined(separator: "\n")
        if merged.isEmpty {
            return (false, "kill command failed for pids: \(args)")
        }
        return (false, merged)
    }

    private func waitForPortToClose(daemonURL: String, attempts: Int, intervalUs: useconds_t) -> Bool {
        for _ in 0..<max(1, attempts) {
            if !isPortListening(daemonURL: daemonURL) {
                return true
            }
            usleep(intervalUs)
        }
        return !isPortListening(daemonURL: daemonURL)
    }

    private func resolveBinaryPath(candidates: [String], fallback: String) -> String {
        for candidate in candidates where fileManager.isExecutableFile(atPath: candidate) {
            return candidate
        }
        return fallback
    }
}

import Foundation

enum SBLocalCLIParity {
    private static let commandCacheQueue = DispatchQueue(label: "SecondBrainMac.LocalCLIParity.cache")
    private static var cachedCommands: [SBCommand] = []
    private static var lastCacheRefreshAt: Date = .distantPast

    static func loadCommands(forceRefresh: Bool = false) -> [SBCommand]? {
        if !forceRefresh {
            let cached = commandCacheQueue.sync {
                let age = Date().timeIntervalSince(lastCacheRefreshAt)
                return age < 10 ? cachedCommands : []
            }
            if !cached.isEmpty {
                return cached
            }
        }

        let discovered = loadCommandsFromSchemaFile() ?? loadCommandsFromCLI()
        guard let discovered, !discovered.isEmpty else { return nil }

        commandCacheQueue.sync {
            cachedCommands = discovered
            lastCacheRefreshAt = Date()
        }
        return discovered
    }

    static func runLocalCommand(command: String, workspacePathOverride: String? = nil) async -> SBCommandRunResult? {
        let startedAt = Date()
        let workspacePath = effectiveWorkspacePath(workspacePathOverride)
        let shellCommand = wrappedShellCommand(for: command, workspacePath: workspacePath)
        guard let (status, stdout, stderr) = runShell(command: shellCommand, workspacePath: workspacePath) else {
            return nil
        }

        let mergedOutput = mergeOutput(stdout: stdout, stderr: stderr)
        return SBCommandRunResult(
            command: command,
            output: mergedOutput,
            exitCode: Int(status),
            startedAt: startedAt,
            durationMs: Int(Date().timeIntervalSince(startedAt) * 1000)
        )
    }

    static func loadRepoSnapshot(workspacePathOverride: String? = nil) async -> SBWorkspaceRepoSnapshot {
        let workspacePath = effectiveWorkspacePath(workspacePathOverride)
        let shellCommand = wrappedShellCommand(
            for: "git status --short --branch --untracked-files=all",
            workspacePath: workspacePath
        )
        guard let (status, stdout, stderr) = runShell(command: shellCommand, workspacePath: workspacePath) else {
            return SBWorkspaceRepoSnapshot(
                branchLabel: nil,
                files: [],
                errorMessage: "Could not launch git status for the current workspace."
            )
        }
        guard status == 0 else {
            return SBWorkspaceRepoSnapshot.parse(
                statusOutput: stdout,
                errorMessage: mergeOutput(stdout: stdout, stderr: stderr)
            )
        }
        return SBWorkspaceRepoSnapshot.parse(statusOutput: stdout)
    }

    static func runLocalCommandStream(command: String) -> AsyncStream<String> {
        AsyncStream { continuation in
            let workspacePath = resolvedWorkspacePath()
            let startedAt = Date()
            let shellCommand = wrappedShellCommand(for: command, workspacePath: workspacePath)
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/bin/zsh")
            process.arguments = ["-lc", shellCommand]
            process.currentDirectoryURL = URL(fileURLWithPath: workspacePath, isDirectory: true)
            process.environment = SBWorkspaceEnv.mergedEnvironment(
                base: ProcessInfo.processInfo.environment,
                workspacePath: workspacePath
            )

            let stdoutPipe = Pipe()
            let stderrPipe = Pipe()
            process.standardOutput = stdoutPipe
            process.standardError = stderrPipe

            let stateQueue = DispatchQueue(label: "SecondBrainMac.LocalCLIParity.stream")
            var stdoutBuffer = Data()
            var stderrBuffer = Data()

            func emitBufferedLines(from buffer: inout Data, prefix: String) {
                while let newlineRange = buffer.firstRange(of: Data([0x0A])) {
                    let lineData = buffer.subdata(in: 0..<newlineRange.lowerBound)
                    buffer.removeSubrange(0...newlineRange.lowerBound)
                    guard !lineData.isEmpty else { continue }
                    let line = String(decoding: lineData, as: UTF8.self)
                    continuation.yield(prefix + line)
                }
            }

            func flushRemainder(from buffer: inout Data, prefix: String) {
                guard !buffer.isEmpty else { return }
                let line = String(decoding: buffer, as: UTF8.self)
                if !line.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    continuation.yield(prefix + line)
                }
                buffer.removeAll(keepingCapacity: false)
            }

            stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
                let data = handle.availableData
                guard !data.isEmpty else { return }
                stateQueue.async {
                    stdoutBuffer.append(data)
                    emitBufferedLines(from: &stdoutBuffer, prefix: "")
                }
            }

            stderrPipe.fileHandleForReading.readabilityHandler = { handle in
                let data = handle.availableData
                guard !data.isEmpty else { return }
                stateQueue.async {
                    stderrBuffer.append(data)
                    emitBufferedLines(from: &stderrBuffer, prefix: "")
                }
            }

            process.terminationHandler = { proc in
                stateQueue.async {
                    stdoutPipe.fileHandleForReading.readabilityHandler = nil
                    stderrPipe.fileHandleForReading.readabilityHandler = nil
                    flushRemainder(from: &stdoutBuffer, prefix: "")
                    flushRemainder(from: &stderrBuffer, prefix: "")
                    let durationMs = Int(Date().timeIntervalSince(startedAt) * 1000)
                    continuation.yield("[local] completed exit=\(proc.terminationStatus) duration=\(durationMs)ms")
                    continuation.finish()
                }
            }

            continuation.onTermination = { _ in
                stateQueue.async {
                    stdoutPipe.fileHandleForReading.readabilityHandler = nil
                    stderrPipe.fileHandleForReading.readabilityHandler = nil
                }
                if process.isRunning {
                    process.terminate()
                }
            }

            do {
                try process.run()
                continuation.yield("[local] running in \(workspacePath)")
            } catch {
                continuation.yield("[local] failed to launch command: \(error.localizedDescription)")
                continuation.finish()
            }
        }
    }

    private static func loadCommandsFromSchemaFile() -> [SBCommand]? {
        for candidate in schemaFileCandidates() {
            guard let data = try? Data(contentsOf: candidate) else { continue }
            if let commands = parseCommands(fromSchemaData: data), !commands.isEmpty {
                return commands
            }
        }
        return nil
    }

    private static func loadCommandsFromCLI() -> [SBCommand]? {
        let workspacePath = resolvedWorkspacePath()
        let command = """
        if [ -x ".venv/bin/python" ]; then .venv/bin/python -m brain.cli ui-schema; \
        elif command -v sb >/dev/null 2>&1; then sb ui-schema; \
        elif command -v python3 >/dev/null 2>&1; then python3 -m brain.cli ui-schema; \
        else exit 127; fi
        """
        guard let (status, stdout, stderr) = runShell(command: command, workspacePath: workspacePath) else {
            return nil
        }
        guard status == 0 else {
            let merged = mergeOutput(stdout: stdout, stderr: stderr)
            if !merged.isEmpty {
                NSLog("[SecondBrainMac] sb ui-schema failed: %@", merged)
            }
            return nil
        }
        guard let data = stdout.data(using: .utf8) else { return nil }
        return parseCommands(fromSchemaData: data)
    }

    private static func parseCommands(fromSchemaData data: Data) -> [SBCommand]? {
        struct AnyJSONValue: Decodable {
            let value: Any

            init(from decoder: Decoder) throws {
                let container = try decoder.singleValueContainer()
                if container.decodeNil() {
                    value = NSNull()
                } else if let boolValue = try? container.decode(Bool.self) {
                    value = boolValue
                } else if let intValue = try? container.decode(Int.self) {
                    value = intValue
                } else if let doubleValue = try? container.decode(Double.self) {
                    value = doubleValue
                } else if let stringValue = try? container.decode(String.self) {
                    value = stringValue
                } else if let arrayValue = try? container.decode([AnyJSONValue].self) {
                    value = arrayValue.map(\.value)
                } else if let objectValue = try? container.decode([String: AnyJSONValue].self) {
                    value = objectValue.mapValues(\.value)
                } else {
                    throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unsupported JSON value")
                }
            }
        }

        struct ArgumentPayload: Decodable {
            let name: String?
            let type: String?
            let defaultValue: AnyJSONValue?
            let help: String?
            let required: Bool?
            let choices: [String]?
            let multiple: Bool?

            enum CodingKeys: String, CodingKey {
                case name
                case type
                case defaultValue = "default"
                case help
                case required
                case choices
                case multiple
            }
        }

        struct FlagPayload: Decodable {
            let name: String?
            let flags: [String]?
            let type: String?
            let defaultValue: AnyJSONValue?
            let help: String?
            let required: Bool?
            let choices: [String]?
            let isBoolFlag: Bool?
            let multiple: Bool?

            enum CodingKeys: String, CodingKey {
                case name
                case flags
                case type
                case defaultValue = "default"
                case help
                case required
                case choices
                case isBoolFlag = "is_bool_flag"
                case multiple
            }
        }

        struct CommandPayload: Decodable {
            let path: [String]
            let description: String?
            let help: String?
            let kind: String
            let flags: [FlagPayload]?
            let arguments: [ArgumentPayload]?
            let effect: String?
        }

        struct SchemaPayload: Decodable {
            let commands: [CommandPayload]
        }

        guard let payload = try? JSONDecoder.secondBrainDecoder().decode(SchemaPayload.self, from: data) else {
            return nil
        }

        let mapped = payload.commands
            .filter { $0.kind == "command" }
            .map { row in
                let args = (row.arguments ?? []).compactMap { argument -> SBFlag? in
                    guard let name = argument.name, !name.isEmpty else { return nil }
                    return SBFlag(
                        name: name,
                        cliToken: nil,
                        isPositional: true,
                        type: mapFlagType(argument.type, choices: argument.choices),
                        defaultValue: stringValue(argument.defaultValue),
                        help: argument.help ?? "Value for \(name)",
                        required: argument.required,
                        enumValues: argument.choices,
                        allowsMultiple: argument.multiple
                    )
                }

                let options = (row.flags ?? []).compactMap { flag -> SBFlag? in
                    let inferredToken = inferOptionToken(primary: flag.flags?.first, fallbackName: flag.name)
                    guard let optionToken = inferredToken else { return nil }
                    return SBFlag(
                        name: optionToken,
                        cliToken: optionToken,
                        isPositional: false,
                        type: mapFlagType(flag.type, choices: flag.choices, isBoolFlag: flag.isBoolFlag),
                        defaultValue: stringValue(flag.defaultValue),
                        help: flag.help ?? optionToken,
                        required: flag.required,
                        enumValues: flag.choices,
                        allowsMultiple: flag.multiple
                    )
                }

                let description = [row.description, row.help]
                    .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .first(where: { !$0.isEmpty }) ?? ""

                return SBCommand(
                    path: row.path,
                    title: row.path.last ?? row.path.joined(separator: " "),
                    description: description,
                    flags: args + options,
                    riskLevel: row.effect == "read_only" ? .readOnly : .high
                )
            }

        return mapped.sorted { lhs, rhs in
            lhs.path.joined(separator: " ") < rhs.path.joined(separator: " ")
        }
    }

    private static func mapFlagType(
        _ rawType: String?,
        choices: [String]? = nil,
        isBoolFlag: Bool? = nil
    ) -> SBFlagValueType {
        if isBoolFlag == true { return .bool }
        if let choices, !choices.isEmpty { return .enumeration }
        let normalized = (rawType ?? "").lowercased()
        if normalized.contains("bool") { return .bool }
        if normalized.contains("int") { return .int }
        if normalized.contains("enum") || normalized.contains("choice") { return .enumeration }
        return .string
    }

    private static func inferOptionToken(primary: String?, fallbackName: String?) -> String? {
        if let primary, !primary.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return primary
        }
        guard let fallbackName, !fallbackName.isEmpty else { return nil }
        let normalized = fallbackName
            .replacingOccurrences(of: "_", with: "-")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else { return nil }
        return "--\(normalized)"
    }

    private static func stringValue(_ value: Any?) -> String? {
        guard let value else { return nil }
        switch value {
        case is NSNull:
            return nil
        case let string as String:
            return string
        case let intValue as Int:
            return String(intValue)
        case let doubleValue as Double:
            if doubleValue.rounded() == doubleValue {
                return String(Int(doubleValue))
            }
            return String(doubleValue)
        case let boolValue as Bool:
            return boolValue ? "true" : "false"
        case let arrayValue as [Any]:
            let text = arrayValue.compactMap { stringValue($0) }.joined(separator: " ")
            return text.isEmpty ? nil : text
        default:
            return nil
        }
    }

    static func localSchemaMetadata() -> (schemaVersion: String?, rootCommand: String?, commandCount: Int?)? {
        for candidate in schemaFileCandidates() {
            guard let data = try? Data(contentsOf: candidate),
                  let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            else {
                continue
            }

            let schemaVersion = stringValue(object["schema_version"])
            let rootCommand = stringValue(object["root_command"])
            let commandCount: Int?
            if let stats = object["stats"] as? [String: Any], let commands = stats["commands"] as? Int {
                commandCount = commands
            } else if let stats = object["stats"] as? [String: Any], let total = stats["total"] as? Int {
                commandCount = total
            } else if let commands = object["commands"] as? [Any] {
                commandCount = commands.count
            } else {
                commandCount = nil
            }
            return (schemaVersion, rootCommand, commandCount)
        }
        return nil
    }

    private static func runShell(command: String, workspacePath: String) -> (status: Int32, stdout: String, stderr: String)? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/zsh")
        process.arguments = ["-lc", command]
        process.currentDirectoryURL = URL(fileURLWithPath: workspacePath, isDirectory: true)
        process.environment = SBWorkspaceEnv.mergedEnvironment(
            base: ProcessInfo.processInfo.environment,
            workspacePath: workspacePath
        )

        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe

        do {
            try process.run()
            process.waitUntilExit()
            let stdout = String(data: stdoutPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            let stderr = String(data: stderrPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            return (process.terminationStatus, stdout, stderr)
        } catch {
            return nil
        }
    }

    private static func mergeOutput(stdout: String, stderr: String) -> String {
        let trimmedStdout = stdout.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedStderr = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmedStdout.isEmpty { return trimmedStderr }
        if trimmedStderr.isEmpty { return trimmedStdout }
        return "\(trimmedStdout)\n\(trimmedStderr)"
    }

    private static func wrappedShellCommand(for rawCommand: String, workspacePath: String) -> String {
        let command = normalizeCommand(rawCommand, workspacePath: workspacePath)
        return "cd \(shellQuote(workspacePath)) && \(command)"
    }

    private static func normalizeCommand(_ rawCommand: String, workspacePath: String) -> String {
        let trimmed = rawCommand.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "true" }
        if trimmed == "sb" {
            if FileManager.default.isExecutableFile(atPath: "\(workspacePath)/.venv/bin/python") {
                return ".venv/bin/python -m brain.cli"
            }
            return trimmed
        }
        guard trimmed.hasPrefix("sb ") else { return trimmed }
        guard FileManager.default.isExecutableFile(atPath: "\(workspacePath)/.venv/bin/python") else {
            return trimmed
        }
        let remainder = String(trimmed.dropFirst(3))
        return ".venv/bin/python -m brain.cli \(remainder)"
    }

    private static func schemaFileCandidates() -> [URL] {
        var candidates: [URL] = []
        let env = ProcessInfo.processInfo.environment
        if let explicit = env["SB_UI_SCHEMA_PATH"], !explicit.isEmpty {
            candidates.append(URL(fileURLWithPath: explicit))
        }

        let workspacePath = resolvedWorkspacePath()
        candidates.append(URL(fileURLWithPath: workspacePath).appendingPathComponent("brain/ui_schema/cli_schema.json"))
        candidates.append(URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("brain/ui_schema/cli_schema.json"))
        candidates.append(URL(fileURLWithPath: "/opt/SecondBrain/brain/ui_schema/cli_schema.json"))

        var seen: Set<String> = []
        return candidates.filter { candidate in
            let key = candidate.standardizedFileURL.path
            if seen.contains(key) {
                return false
            }
            seen.insert(key)
            return true
        }
    }

    private static func resolvedWorkspacePath() -> String {
        effectiveWorkspacePath(nil)
    }

    private static func effectiveWorkspacePath(_ override: String?) -> String {
        if let override {
            let trimmedOverride = override.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmedOverride.isEmpty {
                return trimmedOverride
            }
        }
        let env = ProcessInfo.processInfo.environment
        let defaults = UserDefaults.standard.string(forKey: "SB_WORKSPACE_PATH")
        let candidates = [
            env["SB_WORKSPACE_PATH"],
            defaults,
            "/opt/SecondBrain",
            FileManager.default.currentDirectoryPath,
        ]
        for candidate in candidates {
            guard let candidate else { continue }
            let trimmed = candidate.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { continue }
            if FileManager.default.fileExists(atPath: trimmed) {
                return trimmed
            }
        }
        return "/opt/SecondBrain"
    }

    private static func shellQuote(_ value: String) -> String {
        let escaped = value.replacingOccurrences(of: "'", with: "'\"'\"'")
        return "'\(escaped)'"
    }
}

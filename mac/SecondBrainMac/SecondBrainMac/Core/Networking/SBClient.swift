import Foundation

enum SBClientError: Error, LocalizedError {
    case invalidURL
    case invalidResponse
    case statusCode(Int, String?)
    case decoding
    case transport(String)

    var errorDescription: String? {
        switch self {
        case .invalidURL: return "Invalid daemon URL."
        case .invalidResponse: return "Invalid daemon response."
        case .statusCode(let code, let detail):
            if let detail, !detail.isEmpty {
                return "Daemon returned HTTP \(code): \(detail)"
            }
            return "Daemon returned HTTP \(code)."
        case .decoding: return "Could not decode daemon payload."
        case .transport(let message): return "Could not reach daemon: \(message)"
        }
    }
}

enum SBAuthToken {
    static func normalize(_ raw: String?) -> String {
        var token = raw?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !token.isEmpty else { return "" }
        if token.lowercased().hasPrefix("bearer ") {
            token = String(token.dropFirst(7)).trimmingCharacters(in: .whitespacesAndNewlines)
        }

        if let data = token.data(using: .utf8),
           let parsed = try? JSONSerialization.jsonObject(with: data)
        {
            if let text = parsed as? String {
                return text.trimmingCharacters(in: .whitespacesAndNewlines)
            }
            if let object = parsed as? [String: Any],
               let value = object["token"]
            {
                return String(describing: value).trimmingCharacters(in: .whitespacesAndNewlines)
            }
        }

        if let match = token.range(
            of: #""token"\s*:\s*"((?:\\.|[^"\\])*)""#,
            options: .regularExpression
        ) {
            let matched = String(token[match])
            if let valueRange = matched.range(
                of: #":\s*"((?:\\.|[^"\\])*)""#,
                options: .regularExpression
            ) {
                let quoted = String(matched[valueRange])
                    .replacingOccurrences(of: #"^\s*:\s*"#, with: "", options: .regularExpression)
                if let data = quoted.data(using: .utf8),
                   let parsed = try? JSONSerialization.jsonObject(with: data) as? String
                {
                    return parsed.trimmingCharacters(in: .whitespacesAndNewlines)
                }
                return quoted.trimmingCharacters(in: CharacterSet(charactersIn: "\"").union(.whitespacesAndNewlines))
            }
        }

        if token.count >= 2,
           let first = token.first,
           first == token.last,
           first == "\"" || first == "'"
        {
            token.removeFirst()
            token.removeLast()
            return token.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return token
    }
}

struct SBClient {
    let baseURL: URL
    let session: URLSession
    let authToken: String?

    init(baseURL: URL, session: URLSession = .shared, authToken: String? = nil) {
        self.baseURL = baseURL
        self.session = session
        let cleaned = SBAuthToken.normalize(authToken)
        self.authToken = cleaned.isEmpty ? nil : cleaned
    }

    static func fromEnvironment(session: URLSession = .shared) -> SBClient? {
        let raw = ProcessInfo.processInfo.environment["SB_DAEMON_URL"] ?? "http://127.0.0.1:8765"
        let token = ProcessInfo.processInfo.environment["SB_DAEMON_TOKEN"]
        guard let url = URL(string: raw) else { return nil }
        return SBClient(baseURL: url, session: session, authToken: token)
    }

    func health() async throws -> Bool {
        struct Payload: Decodable { let status: String }
        let payload: Payload = try await request(path: "/health", method: "GET")
        return payload.status.lowercased() == "ok"
    }

    func versionInfo() async throws -> SBServiceVersionInfo {
        struct LossyString: Decodable {
            let value: String

            init(from decoder: Decoder) throws {
                let container = try decoder.singleValueContainer()
                if let text = try? container.decode(String.self) {
                    value = text
                } else if let intValue = try? container.decode(Int.self) {
                    value = String(intValue)
                } else if let doubleValue = try? container.decode(Double.self) {
                    if doubleValue.rounded() == doubleValue {
                        value = String(Int(doubleValue))
                    } else {
                        value = String(doubleValue)
                    }
                } else if let boolValue = try? container.decode(Bool.self) {
                    value = boolValue ? "true" : "false"
                } else {
                    throw SBClientError.decoding
                }
            }
        }

        struct Payload: Decodable {
            let service: String
            let schemaVersion: LossyString?
            let rootCommand: LossyString?
            let stateDir: LossyString?

            enum CodingKeys: String, CodingKey {
                case service
                case schemaVersion = "schema_version"
                case rootCommand = "root_command"
                case stateDir = "state_dir"
            }
        }

        let payload: Payload = try await request(path: "/version", method: "GET")
        return SBServiceVersionInfo(
            service: payload.service,
            schemaVersion: payload.schemaVersion?.value,
            rootCommand: payload.rootCommand?.value,
            stateDir: payload.stateDir?.value
        )
    }

    func version() async throws -> String {
        (try await versionInfo()).service
    }

    func fetchCliSchema() async throws -> [SBCommand] {
        struct ArgumentPayload: Decodable {
            let name: String?
            let type: String?
            let defaultValue: JSONValue?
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
            let defaultValue: JSONValue?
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
            let kind: String
            let flags: [FlagPayload]?
            let arguments: [ArgumentPayload]?
            let effect: String?
        }

        struct SchemaPayload: Decodable {
            let commands: [CommandPayload]
        }

        let payload: SchemaPayload = try await request(path: "/cli/schema", method: "GET")
        return payload.commands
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

                return SBCommand(
                    path: row.path,
                    title: row.path.last ?? row.path.joined(separator: " "),
                    description: row.description ?? "",
                    flags: args + options,
                    riskLevel: row.effect == "read_only" ? .readOnly : .high
                )
            }
    }

    func runCommand(command: String, stream: Bool = false) async throws -> SBCommandRunResult {
        struct RequestPayload: Encodable {
            let command: String
            let stream: Bool
        }

        struct ResponsePayload: Decodable {
            let stdout: String
            let stderr: String?
            let exitCode: Int
            let durationMs: Int?

            enum CodingKeys: String, CodingKey {
                case stdout
                case stderr
                case exitCode = "exit_code"
                case durationMs = "duration_ms"
            }
        }

        let started = Date()
        let payload: ResponsePayload = try await requestAllowingClientErrorStatus(
            path: "/cli/run",
            method: "POST",
            body: RequestPayload(command: command, stream: stream)
        )
        let stderr = payload.stderr?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let output: String
        if stderr.isEmpty {
            output = payload.stdout
        } else if payload.stdout.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            output = stderr
        } else {
            output = "\(payload.stdout)\n\(stderr)"
        }
        return SBCommandRunResult(
            command: command,
            output: output,
            exitCode: payload.exitCode,
            startedAt: started,
            durationMs: payload.durationMs ?? 0
        )
    }

    func runCommandStream(command: String) -> AsyncStream<String> {
        struct RequestPayload: Encodable {
            let command: String
            let stream: Bool
        }

        return AsyncStream { continuation in
            Task {
                do {
                    var request = try makeRequest(path: "/cli/run", method: "POST")
                    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                    request.httpBody = try JSONEncoder.secondBrainEncoder().encode(
                        RequestPayload(command: command, stream: true)
                    )

                    let (bytes, response) = try await session.bytes(for: request)
                    guard let http = response as? HTTPURLResponse else {
                        continuation.yield("[live] invalid daemon response.")
                        continuation.finish()
                        return
                    }

                    guard (200...299).contains(http.statusCode) else {
                        var buffer = Data()
                        for try await byte in bytes {
                            buffer.append(byte)
                        }
                        let body = String(decoding: buffer, as: UTF8.self)
                        let detail = decodeErrorDetail(from: buffer) ?? body
                        continuation.yield("[live] daemon returned HTTP \(http.statusCode): \(detail)")
                        continuation.finish()
                        return
                    }

                    for try await line in bytes.lines {
                        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !trimmed.isEmpty else { continue }
                        guard trimmed.hasPrefix("data:") else {
                            continuation.yield(trimmed)
                            continue
                        }

                        let payloadText = String(trimmed.dropFirst(5)).trimmingCharacters(in: .whitespaces)
                        guard !payloadText.isEmpty else { continue }
                        guard let payloadData = payloadText.data(using: .utf8) else { continue }

                        if let object = try? JSONSerialization.jsonObject(with: payloadData) as? [String: Any],
                           let type = object["type"] as? String
                        {
                            switch type {
                            case "started":
                                if let pid = object["pid"] as? Int {
                                    continuation.yield("[live] started (pid \(pid))")
                                } else {
                                    continuation.yield("[live] started")
                                }
                            case "output":
                                if let text = object["text"] as? String {
                                    continuation.yield(text)
                                }
                            case "completed":
                                let exitCode = object["exit_code"] as? Int ?? 0
                                let durationMs = object["duration_ms"] as? Int ?? 0
                                continuation.yield("[live] completed exit=\(exitCode) duration=\(durationMs)ms")
                            case "timeout":
                                let timeoutS = object["timeout_s"] as? Int ?? 0
                                continuation.yield("[live] timeout after \(timeoutS)s")
                            case "error":
                                if let payload = object["payload"] as? [String: Any],
                                   let message = payload["message"] as? String
                                {
                                    continuation.yield("[live] error: \(message)")
                                } else {
                                    continuation.yield("[live] error")
                                }
                            default:
                                continuation.yield("[live] \(payloadText)")
                            }
                        } else {
                            continuation.yield(payloadText)
                        }
                    }
                } catch {
                    continuation.yield("[live] stream failed: \(error.localizedDescription)")
                }
                continuation.finish()
            }
        }
    }

    func listChatSessions() async throws -> [SBChatSession] {
        struct SessionPayload: Decodable {
            let sessionId: String
            let createdAt: String?
            let title: String?
            let updatedAt: String?
            let model: String?
            let lastMessagePreview: String?

            enum CodingKeys: String, CodingKey {
                case sessionId = "session_id"
                case createdAt = "created_at"
                case title
                case updatedAt = "updated_at"
                case model
                case lastMessagePreview = "last_message_preview"
            }
        }

        struct Envelope: Decodable { let sessions: [SessionPayload] }

        let payload: Envelope = try await request(path: "/chat/sessions", method: "GET")
        return payload.sessions.map { row in
            let rawTitle = (row.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let previewTitle = (row.lastMessagePreview ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let resolvedTitle = rawTitle.isEmpty ? (previewTitle.isEmpty ? "Untitled session" : previewTitle) : rawTitle
            return SBChatSession(
                id: row.sessionId,
                title: resolvedTitle,
                updatedAt: parseFlexibleDate(row.updatedAt) ?? parseFlexibleDate(row.createdAt) ?? Date(),
                tags: [],
                modelName: row.model ?? "unknown",
                costUsd: nil,
                latencyMs: nil
            )
        }
    }

    func listChatMessages(sessionId: String) async throws -> [SBChatMessage] {
        struct MessagePayload: Decodable {
            let id: String
            let sessionId: String
            let role: String
            let content: String
            let createdAt: String?

            enum CodingKeys: String, CodingKey {
                case id
                case sessionId = "session_id"
                case role
                case content
                case createdAt = "created_at"
            }
        }
        struct Envelope: Decodable { let messages: [MessagePayload] }

        let payload: Envelope = try await request(path: "/chat/sessions/\(sessionId)/messages", method: "GET")
        return payload.messages.map { row in
            SBChatMessage(
                id: row.id,
                sessionId: row.sessionId,
                role: mapChatRole(row.role),
                text: row.content,
                createdAt: parseFlexibleDate(row.createdAt) ?? Date()
            )
        }
    }

    func sendChatMessage(
        sessionId: String?,
        text: String,
        agentProfile: String? = nil,
        provider: String? = nil,
        model: String? = nil
    ) async throws -> SBChatMessage {
        struct RequestPayload: Encodable {
            let message: String
            let sessionId: String?
            let agentProfile: String?
            let provider: String?
            let model: String?
            let stream: Bool

            enum CodingKeys: String, CodingKey {
                case message
                case sessionId = "session_id"
                case agentProfile = "agent_profile"
                case provider
                case model
                case stream
            }
        }

        var request = try makeRequest(path: "/chat/send", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder.secondBrainEncoder().encode(
            RequestPayload(
                message: text,
                sessionId: sessionId,
                agentProfile: agentProfile,
                provider: provider,
                model: model,
                stream: true
            )
        )

        let bytes: URLSession.AsyncBytes
        let response: URLResponse
        do {
            (bytes, response) = try await session.bytes(for: request)
        } catch {
            if let localized = (error as NSError).localizedDescription as String? {
                throw SBClientError.transport(localized)
            }
            throw SBClientError.transport("request failed")
        }
        guard let http = response as? HTTPURLResponse else {
            throw SBClientError.invalidResponse
        }

        guard (200...299).contains(http.statusCode) else {
            var body = Data()
            for try await byte in bytes {
                body.append(byte)
            }
            let detail = decodeErrorDetail(from: body) ?? String(decoding: body, as: UTF8.self)
            throw SBClientError.statusCode(http.statusCode, detail)
        }

        var resolvedSessionId = sessionId
        var completedText = ""
        var streamedText = ""

        for try await line in bytes.lines {
            let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty, trimmed.hasPrefix("data:") else { continue }

            let payloadText = String(trimmed.dropFirst(5)).trimmingCharacters(in: .whitespaces)
            guard let data = payloadText.data(using: .utf8) else { continue }
            guard
                let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                let type = object["type"] as? String
            else {
                continue
            }
            let payload = object["payload"] as? [String: Any]

            switch type {
            case "session":
                if let sid = payload?["session_id"] as? String, !sid.isEmpty {
                    resolvedSessionId = sid
                }
            case "token":
                if let token = payload?["text"] as? String {
                    streamedText += token
                }
            case "completed":
                if let sid = payload?["session_id"] as? String, !sid.isEmpty {
                    resolvedSessionId = sid
                }
                if let text = payload?["text"] as? String {
                    completedText = text
                }
            case "error":
                let message = (payload?["message"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                throw SBClientError.statusCode(http.statusCode, message ?? "Chat request failed.")
            default:
                continue
            }
        }

        let assistantText: String
        if !completedText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            assistantText = completedText
        } else if !streamedText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            assistantText = streamedText
        } else {
            throw SBClientError.decoding
        }

        return SBChatMessage(
            id: UUID().uuidString,
            sessionId: resolvedSessionId ?? sessionId ?? "chat_\(UUID().uuidString.prefix(8))",
            role: .assistant,
            text: assistantText,
            createdAt: Date()
        )
    }

    func sendChatMessageStream(
        sessionId: String?,
        text: String,
        agentProfile: String? = nil,
        provider: String? = nil,
        model: String? = nil
    ) -> AsyncStream<SBChatStreamEvent> {
        struct RequestPayload: Encodable {
            let message: String
            let sessionId: String?
            let agentProfile: String?
            let provider: String?
            let model: String?
            let stream: Bool

            enum CodingKeys: String, CodingKey {
                case message
                case sessionId = "session_id"
                case agentProfile = "agent_profile"
                case provider
                case model
                case stream
            }
        }

        return AsyncStream { continuation in
            Task {
                do {
                    var request = try makeRequest(path: "/chat/send", method: "POST")
                    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                    request.httpBody = try JSONEncoder.secondBrainEncoder().encode(
                        RequestPayload(
                            message: text,
                            sessionId: sessionId,
                            agentProfile: agentProfile,
                            provider: provider,
                            model: model,
                            stream: true
                        )
                    )

                    let (bytes, response) = try await session.bytes(for: request)
                    guard let http = response as? HTTPURLResponse else {
                        continuation.yield(.error("Invalid daemon response."))
                        continuation.finish()
                        return
                    }

                    guard (200...299).contains(http.statusCode) else {
                        var body = Data()
                        for try await byte in bytes {
                            body.append(byte)
                        }
                        let detail = decodeErrorDetail(from: body) ?? String(decoding: body, as: UTF8.self)
                        continuation.yield(.error("Daemon returned HTTP \(http.statusCode): \(detail)"))
                        continuation.finish()
                        return
                    }

                    for try await line in bytes.lines {
                        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !trimmed.isEmpty, trimmed.hasPrefix("data:") else { continue }
                        let payloadText = String(trimmed.dropFirst(5)).trimmingCharacters(in: .whitespaces)
                        guard let data = payloadText.data(using: .utf8) else { continue }
                        guard
                            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                            let type = object["type"] as? String
                        else {
                            continue
                        }
                        let payload = object["payload"] as? [String: Any]

                        switch type {
                        case "session":
                            continuation.yield(.session(payload?["session_id"] as? String ?? ""))
                        case "turn_start":
                            if let turn = payload?["turn_number"] as? Int, turn > 0 {
                                continuation.yield(.thinking("Turn \(turn) started"))
                            } else {
                                continuation.yield(.thinking("Turn started"))
                            }
                        case "thinking":
                            continuation.yield(.thinking(payload?["text"] as? String ?? ""))
                        case "token":
                            continuation.yield(.token(payload?["text"] as? String ?? ""))
                        case "response":
                            continuation.yield(.token(payload?["text"] as? String ?? ""))
                        case "tool_call":
                            let name = payload?["name"] as? String ?? "tool"
                            continuation.yield(.toolCall(name: name, arguments: stringifyJSON(payload?["arguments"])))
                        case "tool_result":
                            let name = payload?["name"] as? String ?? "tool"
                            continuation.yield(.toolResult(name: name, result: stringifyJSON(payload?["result"])))
                        case "write_confirmation_required":
                            let name = payload?["tool_name"] as? String ?? "tool"
                            continuation.yield(.toolCall(name: name, arguments: stringifyJSON(payload?["arguments"])))
                        case "usage":
                            let input = payload?["input_tokens"] as? Int ?? 0
                            let output = payload?["output_tokens"] as? Int ?? 0
                            continuation.yield(.thinking("Usage: in \(input), out \(output) tokens"))
                        case "completed":
                            continuation.yield(
                                .completed(
                                    sessionId: payload?["session_id"] as? String,
                                    text: payload?["text"] as? String
                                )
                            )
                        case "error":
                            continuation.yield(.error(payload?["message"] as? String ?? "Chat stream failed."))
                        default:
                            continue
                        }
                    }
                } catch {
                    continuation.yield(.error(error.localizedDescription))
                }
                continuation.finish()
            }
        }
    }

    func search(query: String) async throws -> [SBSearchResult] {
        struct RequestPayload: Encodable {
            let query: String
            let topK: Int

            enum CodingKeys: String, CodingKey {
                case query
                case topK = "top_k"
            }
        }

        struct Item: Decodable {
            let itemId: String
            let sourceType: String
            let title: String
            let snippet: String
            let score: Double?

            enum CodingKeys: String, CodingKey {
                case itemId = "item_id"
                case sourceType = "source_type"
                case title
                case snippet
                case score
            }
        }

        struct Envelope: Decodable { let results: [Item] }

        let payload: Envelope = try await request(
            path: "/search",
            method: "POST",
            body: RequestPayload(query: query, topK: 20)
        )
        return payload.results.map {
            SBSearchResult(
                id: $0.itemId,
                type: mapSearchType($0.sourceType),
                title: $0.title,
                snippet: $0.snippet,
                score: $0.score,
                updatedAt: Date(),
                source: $0.sourceType
            )
        }
    }

    func listRuns() async throws -> [SBRun] {
        struct Item: Decodable {
            let traceId: String
            let status: String?
            let goal: String?
            let startedAt: String?
            let latencyMs: Int?

            enum CodingKeys: String, CodingKey {
                case traceId = "trace_id"
                case status
                case goal
                case startedAt = "started_at"
                case latencyMs = "latency_ms"
            }
        }

        struct Envelope: Decodable { let runs: [Item] }

        let payload: Envelope = try await request(path: "/runs", method: "GET")
        return payload.runs.map { row in
            SBRun(
                id: row.traceId,
                title: row.goal ?? row.traceId,
                status: mapRunStatus(row.status ?? "completed"),
                startedAt: parseFlexibleDate(row.startedAt) ?? Date(),
                durationMs: row.latencyMs,
                costUsd: nil,
                trigger: "daemon"
            )
        }
    }

    func getRun(id: String) async throws -> SBRun {
        struct Payload: Decodable {
            let traceId: String
            let status: String?
            let goal: String?
            let startedAt: String?
            let latencyMs: Int?

            enum CodingKeys: String, CodingKey {
                case traceId = "trace_id"
                case status
                case goal
                case startedAt = "started_at"
                case latencyMs = "latency_ms"
            }
        }

        let row: Payload = try await request(path: "/runs/\(id)", method: "GET")
        return SBRun(
            id: row.traceId,
            title: row.goal ?? row.traceId,
            status: mapRunStatus(row.status ?? "completed"),
            startedAt: parseFlexibleDate(row.startedAt) ?? Date(),
            durationMs: row.latencyMs,
            costUsd: nil,
            trigger: "daemon"
        )
    }

    func getTraceEvents(runId: String) async throws -> [SBTraceEvent] {
        struct ToolCallPayload: Decodable {
            let id: Int
            let toolName: String?
            let status: String?
            let createdAt: String?
            let toolArgsJson: String?
            let toolResultJson: String?

            enum CodingKeys: String, CodingKey {
                case id
                case toolName = "tool_name"
                case status
                case createdAt = "created_at"
                case toolArgsJson = "tool_args_json"
                case toolResultJson = "tool_result_json"
            }
        }

        struct TracePayload: Decodable {
            let traceId: String?
            let status: String?
            let goal: String?
            let startedAt: String?

            enum CodingKeys: String, CodingKey {
                case traceId = "trace_id"
                case status
                case goal
                case startedAt = "started_at"
            }
        }

        struct Envelope: Decodable {
            let trace: TracePayload
            let toolCalls: [ToolCallPayload]

            enum CodingKeys: String, CodingKey {
                case trace
                case toolCalls = "tool_calls"
            }
        }

        let payload: Envelope = try await request(path: "/traces/\(runId)", method: "GET")
        if payload.toolCalls.isEmpty {
            return [
                SBTraceEvent(
                    id: "trace-\(runId)",
                    runId: runId,
                    ts: parseISODate(payload.trace.startedAt) ?? Date(),
                    kind: "trace",
                    summary: "\(payload.trace.goal ?? runId) • \(payload.trace.status ?? "completed")",
                    payloadJson: nil
                )
            ]
        }
        return payload.toolCalls.map { row in
            SBTraceEvent(
                id: "tool-\(row.id)",
                runId: runId,
                ts: parseFlexibleDate(row.createdAt) ?? Date(),
                kind: "tool_call",
                summary: "\(row.toolName ?? "tool") • \(row.status ?? "unknown")",
                payloadJson: combinedTracePayloadJSON(
                    toolName: row.toolName,
                    status: row.status,
                    toolArgsJSON: row.toolArgsJson,
                    toolResultJSON: row.toolResultJson
                )
            )
        }
    }

    func listApprovals() async throws -> [SBApproval] {
        struct ScopeOptionPayload: Decodable {
            let value: String
            let label: String
            let description: String
        }

        struct Item: Decodable {
            let requestId: String
            let toolName: String?
            let status: String
            let payload: [String: JSONValue]?
            let createdAt: String
            let subject: String?
            let display: String?
            let reason: String?
            let pattern: String?
            let commandDisplay: String?
            let cwd: String?
            let previewKind: String?
            let previewTitle: String?
            let previewText: String?
            let chatMessage: String?
            let chatProvider: String?
            let chatModel: String?
            let goal: String?
            let backgroundSessionId: String?
            let toolId: String?
            let persistRuleSupported: Bool?
            let ruleScopeOptions: [ScopeOptionPayload]?
            let defaultRuleScope: String?

            enum CodingKeys: String, CodingKey {
                case requestId = "request_id"
                case toolName = "tool_name"
                case status
                case payload
                case createdAt = "created_at"
                case subject
                case display
                case reason
                case pattern
                case commandDisplay = "command_display"
                case cwd
                case previewKind = "preview_kind"
                case previewTitle = "preview_title"
                case previewText = "preview_text"
                case chatMessage = "chat_message"
                case chatProvider = "chat_provider"
                case chatModel = "chat_model"
                case goal
                case backgroundSessionId = "background_session_id"
                case toolId = "tool_id"
                case persistRuleSupported = "persist_rule_supported"
                case ruleScopeOptions = "rule_scope_options"
                case defaultRuleScope = "default_rule_scope"
            }
        }

        struct Envelope: Decodable { let approvals: [Item] }

        let payload: Envelope = try await request(path: "/approvals", method: "GET")
        return payload.approvals.map { row in
            let effect = stringValue(row.payload?["effect"])?.lowercased()
            let riskLevel = mapApprovalRisk(effect: effect)
            let subject = (row.subject ?? stringValue(row.payload?["subject"]) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let title = subject.isEmpty ? (row.toolName ?? "Approval request") : subject
            let command = normalizeCommandForUI(
                (row.commandDisplay ?? stringValue(row.payload?["command"]))?.trimmingCharacters(in: .whitespacesAndNewlines)
            )
            let reason = (row.reason ?? stringValue(row.payload?["reason"]))?.trimmingCharacters(in: .whitespacesAndNewlines)
            let sourceLabel = stringValue(row.payload?["source"]) ?? row.toolName
            let previewText = row.previewText ?? stringValue(row.payload?["display"]) ?? (reason ?? "")
            let diffText = row.previewKind == "diff" ? row.previewText : nil
            let payloadJSON: String? = {
                guard let payload = row.payload else { return nil }
                let jsonObjectValue = jsonObject(forObject: payload)
                guard JSONSerialization.isValidJSONObject(jsonObjectValue) else { return nil }
                guard let data = try? JSONSerialization.data(withJSONObject: jsonObjectValue, options: [.prettyPrinted, .sortedKeys]) else {
                    return nil
                }
                return String(data: data, encoding: .utf8)
            }()
            return SBApproval(
                id: row.requestId,
                title: title,
                riskLevel: riskLevel,
                createdAt: parseFlexibleDate(row.createdAt) ?? Date(),
                previewText: previewText,
                previewTitle: row.previewTitle,
                diffText: diffText,
                status: mapApprovalStatus(row.status),
                command: command,
                effect: effect,
                reason: reason,
                sourceLabel: sourceLabel,
                displayText: row.display,
                pattern: row.pattern,
                workingDirectory: row.cwd,
                chatMessage: row.chatMessage,
                chatProvider: row.chatProvider,
                chatModel: row.chatModel,
                goal: row.goal,
                backgroundSessionId: row.backgroundSessionId,
                toolId: row.toolId,
                persistRuleSupported: row.persistRuleSupported ?? false,
                ruleScopeOptions: (row.ruleScopeOptions ?? []).map {
                    SBApprovalScopeOption(value: $0.value, label: $0.label, description: $0.description)
                },
                defaultRuleScope: row.defaultRuleScope,
                rawPayloadJSON: payloadJSON
            )
        }
    }

    func approve(id: String) async throws {
        try await approve(id: id, scope: "agent", persistRule: false)
    }

    func deny(id: String) async throws {
        try await deny(id: id, scope: "agent", persistRule: false)
    }

    func approve(id: String, scope: String, persistRule: Bool) async throws {
        struct Payload: Encodable {
            let scope: String
            let persistRule: Bool

            enum CodingKeys: String, CodingKey {
                case scope
                case persistRule = "persist_rule"
            }
        }
        _ = try await request(
            path: "/approvals/\(id)/approve",
            method: "POST",
            body: Payload(scope: scope, persistRule: persistRule),
            as: EmptyResponse.self
        )
    }

    func deny(id: String, scope: String, persistRule: Bool) async throws {
        struct Payload: Encodable {
            let scope: String
            let persistRule: Bool

            enum CodingKeys: String, CodingKey {
                case scope
                case persistRule = "persist_rule"
            }
        }
        _ = try await request(
            path: "/approvals/\(id)/deny",
            method: "POST",
            body: Payload(scope: scope, persistRule: persistRule),
            as: EmptyResponse.self
        )
    }

    func listAutomations() async throws -> [SBAutomation] {
        struct ItemPayload: Decodable {
            let integrationId: String
            let name: String
            let integrationType: String?
            let status: String
            let updatedAt: String?
            let source: String?
            let intervalSeconds: Int?
            let latestRunStatus: String?
            let lastSuccessAt: String?
            let lastError: String?
            let recentFailureCount: Int?
            let runCount: Int?

            enum CodingKeys: String, CodingKey {
                case integrationId = "integration_id"
                case name
                case integrationType = "integration_type"
                case status
                case updatedAt = "updated_at"
                case source
                case intervalSeconds = "interval_seconds"
                case latestRunStatus = "latest_run_status"
                case lastSuccessAt = "last_success_at"
                case lastError = "last_error"
                case recentFailureCount = "recent_failure_count"
                case runCount = "run_count"
            }
        }
        struct Envelope: Decodable { let automations: [ItemPayload] }

        let payload: Envelope = try await request(path: "/automations", method: "GET")
        return payload.automations.map { row in
            let schedule = row.intervalSeconds != nil ? "Every \(row.intervalSeconds!)s" : "Managed by CLI"
            return SBAutomation(
                id: row.integrationId,
                name: row.name,
                commandTitle: "sb automations run \(row.integrationId) --json",
                scheduleText: schedule,
                isEnabled: row.status.lowercased() == "active",
                nextRunAt: parseFlexibleDate(row.updatedAt),
                integrationType: row.integrationType,
                source: row.source,
                latestRunStatus: row.latestRunStatus,
                lastSuccessAt: parseFlexibleDate(row.lastSuccessAt),
                lastError: row.lastError,
                recentFailureCount: row.recentFailureCount,
                runCount: row.runCount
            )
        }
    }

    func automationDetail(id: String) async throws -> (SBAutomation, [SBAutomationRun]) {
        struct Payload: Decodable {
            let integrationId: String
            let name: String
            let integrationType: String?
            let status: String
            let updatedAt: String?
            let source: String?
            let intervalSeconds: Int?
            let latestRunStatus: String?
            let lastSuccessAt: String?
            let lastError: String?
            let recentFailureCount: Int?
            let runCount: Int?
            let runs: [RunPayload]?

            enum CodingKeys: String, CodingKey {
                case integrationId = "integration_id"
                case name
                case integrationType = "integration_type"
                case status
                case updatedAt = "updated_at"
                case source
                case intervalSeconds = "interval_seconds"
                case latestRunStatus = "latest_run_status"
                case lastSuccessAt = "last_success_at"
                case lastError = "last_error"
                case recentFailureCount = "recent_failure_count"
                case runCount = "run_count"
                case runs
            }
        }
        struct RunPayload: Decodable {
            let runId: String
            let integrationId: String
            let trigger: String
            let status: String
            let startedAt: String
            let endedAt: String?
            let stats: [String: JSONValue]?
            let errorText: String?

            enum CodingKeys: String, CodingKey {
                case runId = "run_id"
                case integrationId = "integration_id"
                case trigger
                case status
                case startedAt = "started_at"
                case endedAt = "ended_at"
                case stats
                case errorText = "error_text"
            }
        }

        let payload: Payload = try await request(path: "/automations/\(id)", method: "GET")
        let intervalSeconds = payload.intervalSeconds
        let automation = SBAutomation(
            id: payload.integrationId,
            name: payload.name,
            commandTitle: "sb automations run \(payload.integrationId) --json",
            scheduleText: intervalSeconds != nil ? "Every \(intervalSeconds!)s" : "Managed by CLI",
            isEnabled: payload.status.lowercased() == "active",
            nextRunAt: parseFlexibleDate(payload.updatedAt),
            integrationType: payload.integrationType,
            source: payload.source,
            latestRunStatus: payload.latestRunStatus,
            lastSuccessAt: parseFlexibleDate(payload.lastSuccessAt),
            lastError: payload.lastError,
            recentFailureCount: payload.recentFailureCount,
            runCount: payload.runCount
        )
        let runs = (payload.runs ?? []).map { row in
            SBAutomationRun(
                id: row.runId,
                automationId: row.integrationId,
                trigger: row.trigger,
                status: row.status,
                startedAt: parseFlexibleDate(row.startedAt) ?? Date(),
                endedAt: parseFlexibleDate(row.endedAt),
                statsJson: stringifyJSON(jsonObject(forObject: row.stats ?? [:])),
                errorText: row.errorText
            )
        }
        return (automation, runs)
    }

    func runAutomationNow(id: String) async throws -> SBCommandRunResult {
        struct RequestPayload: Encodable {
            let force: Bool
            let dryRun: Bool

            enum CodingKeys: String, CodingKey {
                case force
                case dryRun = "dry_run"
            }
        }

        let payload: [String: JSONValue] = try await request(
            path: "/automations/\(id)/run",
            method: "POST",
            body: RequestPayload(force: false, dryRun: false)
        )
        return SBCommandRunResult(
            command: "sb automations run \(id)",
            output: stringifyJSON(jsonObject(forObject: payload)) ?? "",
            exitCode: 0,
            startedAt: Date(),
            durationMs: 0
        )
    }

    func pauseAutomation(id: String) async throws -> SBAutomation {
        let payload: [String: JSONValue] = try await request(
            path: "/automations/\(id)/pause",
            method: "POST",
            body: EmptyBody()
        )
        return try decodeAutomation(from: payload)
    }

    func resumeAutomation(id: String) async throws -> SBAutomation {
        let payload: [String: JSONValue] = try await request(
            path: "/automations/\(id)/resume",
            method: "POST",
            body: EmptyBody()
        )
        return try decodeAutomation(from: payload)
    }

    func deleteAutomation(id: String, deleteRuns: Bool) async throws {
        struct Payload: Encodable {
            let deleteRuns: Bool

            enum CodingKeys: String, CodingKey {
                case deleteRuns = "delete_runs"
            }
        }
        _ = try await request(
            path: "/automations/\(id)",
            method: "DELETE",
            body: Payload(deleteRuns: deleteRuns),
            as: [String: JSONValue].self
        )
    }

    func listIntegrations() async throws -> [SBIntegration] {
        struct ItemPayload: Decodable {
            let integrationId: String
            let name: String
            let integrationType: String
            let status: String
            let source: String?
            let due: Bool?
            let updatedAt: String?
            let lastSuccessAt: String?
            let lastError: String?
            let latestRunStatus: String?
            let recentFailureCount: Int?
            let runCount: Int?

            enum CodingKeys: String, CodingKey {
                case integrationId = "integration_id"
                case name
                case integrationType = "integration_type"
                case status
                case source
                case due
                case updatedAt = "updated_at"
                case lastSuccessAt = "last_success_at"
                case lastError = "last_error"
                case latestRunStatus = "latest_run_status"
                case recentFailureCount = "recent_failure_count"
                case runCount = "run_count"
            }
        }
        struct Envelope: Decodable { let integrations: [ItemPayload] }

        let payload: Envelope = try await request(path: "/integrations", method: "GET")
        return payload.integrations.map {
            SBIntegration(
                id: $0.integrationId,
                name: $0.name,
                integrationType: $0.integrationType,
                status: $0.status,
                source: $0.source ?? "",
                due: $0.due ?? false,
                updatedAt: parseFlexibleDate($0.updatedAt),
                lastSuccessAt: parseFlexibleDate($0.lastSuccessAt),
                lastError: $0.lastError,
                latestRunStatus: $0.latestRunStatus,
                recentFailureCount: $0.recentFailureCount ?? 0,
                runCount: $0.runCount ?? 0
            )
        }
    }

    func integrationDetail(id: String) async throws -> (SBIntegration, [SBIntegrationRun]) {
        struct Payload: Decodable {
            let integrationId: String
            let name: String
            let integrationType: String
            let status: String
            let source: String?
            let due: Bool?
            let updatedAt: String?
            let lastSuccessAt: String?
            let lastError: String?
            let latestRunStatus: String?
            let recentFailureCount: Int?
            let runCount: Int?
            let runs: [RunPayload]?

            enum CodingKeys: String, CodingKey {
                case integrationId = "integration_id"
                case name
                case integrationType = "integration_type"
                case status
                case source
                case due
                case updatedAt = "updated_at"
                case lastSuccessAt = "last_success_at"
                case lastError = "last_error"
                case latestRunStatus = "latest_run_status"
                case recentFailureCount = "recent_failure_count"
                case runCount = "run_count"
                case runs
            }
        }
        struct RunPayload: Decodable {
            let runId: String
            let integrationId: String
            let trigger: String
            let status: String
            let startedAt: String
            let endedAt: String?
            let stats: [String: JSONValue]?
            let errorText: String?

            enum CodingKeys: String, CodingKey {
                case runId = "run_id"
                case integrationId = "integration_id"
                case trigger
                case status
                case startedAt = "started_at"
                case endedAt = "ended_at"
                case stats
                case errorText = "error_text"
            }
        }

        let payload: Payload = try await request(path: "/integrations/\(id)", method: "GET")
        let integration = SBIntegration(
            id: payload.integrationId,
            name: payload.name,
            integrationType: payload.integrationType,
            status: payload.status,
            source: payload.source ?? "",
            due: payload.due ?? false,
            updatedAt: parseFlexibleDate(payload.updatedAt),
            lastSuccessAt: parseFlexibleDate(payload.lastSuccessAt),
            lastError: payload.lastError,
            latestRunStatus: payload.latestRunStatus,
            recentFailureCount: payload.recentFailureCount ?? 0,
            runCount: payload.runCount ?? 0
        )
        let runs = (payload.runs ?? []).map { row in
            SBIntegrationRun(
                id: row.runId,
                integrationId: row.integrationId,
                trigger: row.trigger,
                status: row.status,
                startedAt: parseFlexibleDate(row.startedAt) ?? Date(),
                endedAt: parseFlexibleDate(row.endedAt),
                statsJson: stringifyJSON(jsonObject(forObject: row.stats ?? [:])),
                errorText: row.errorText
            )
        }
        return (integration, runs)
    }

    func syncIntegration(id: String) async throws -> SBCommandRunResult {
        struct RequestPayload: Encodable {
            let force: Bool
            let dryRun: Bool

            enum CodingKeys: String, CodingKey {
                case force
                case dryRun = "dry_run"
            }
        }
        let payload: [String: JSONValue] = try await request(
            path: "/integrations/\(id)/sync",
            method: "POST",
            body: RequestPayload(force: false, dryRun: false)
        )
        return SBCommandRunResult(
            command: "sb integrations sync \(id)",
            output: stringifyJSON(jsonObject(forObject: payload)) ?? "",
            exitCode: 0,
            startedAt: Date(),
            durationMs: 0
        )
    }

    func testIntegration(id: String) async throws -> SBCommandRunResult {
        struct RequestPayload: Encodable {
            let force: Bool
            let skipSync: Bool

            enum CodingKeys: String, CodingKey {
                case force
                case skipSync = "skip_sync"
            }
        }
        let payload: [String: JSONValue] = try await request(
            path: "/integrations/\(id)/test",
            method: "POST",
            body: RequestPayload(force: false, skipSync: false)
        )
        return SBCommandRunResult(
            command: "sb integrations test \(id)",
            output: stringifyJSON(jsonObject(forObject: payload)) ?? "",
            exitCode: 0,
            startedAt: Date(),
            durationMs: 0
        )
    }

    func memorySnapshot() async throws -> SBMemorySnapshot {
        struct WorkingPayload: Decodable {
            let sessionId: String?
            let memoryType: String?
            let key: String
            let content: String
            let createdAt: String?
            let updatedAt: String?

            enum CodingKeys: String, CodingKey {
                case sessionId = "session_id"
                case memoryType = "memory_type"
                case key
                case content
                case createdAt = "created_at"
                case updatedAt = "updated_at"
            }
        }
        struct EpisodePayload: Decodable {
            let episodeId: String
            let episodeType: String
            let title: String?
            let summary: String?
            let createdAt: String?
            let updatedAt: String?

            enum CodingKeys: String, CodingKey {
                case episodeId = "episode_id"
                case episodeType = "episode_type"
                case title
                case summary
                case createdAt = "created_at"
                case updatedAt = "updated_at"
            }
        }
        struct EventPayload: Decodable {
            let eventId: String
            let eventType: String
            let summary: String
            let createdAt: String?
            let updatedAt: String?

            enum CodingKeys: String, CodingKey {
                case eventId = "event_id"
                case eventType = "event_type"
                case summary
                case createdAt = "created_at"
                case updatedAt = "updated_at"
            }
        }
        struct LongTermPayload: Decodable {
            let memoryId: String
            let category: String
            let content: String
            let status: String
            let createdAt: String?
            let updatedAt: String?

            enum CodingKeys: String, CodingKey {
                case memoryId = "memory_id"
                case category
                case content
                case status
                case createdAt = "created_at"
                case updatedAt = "updated_at"
            }
        }
        struct Payload: Decodable {
            let workingMemory: [WorkingPayload]
            let episodes: [EpisodePayload]
            let episodicEvents: [EventPayload]
            let longTerm: [LongTermPayload]

            enum CodingKeys: String, CodingKey {
                case workingMemory = "working_memory"
                case episodes
                case episodicEvents = "episodic_events"
                case longTerm = "long_term"
            }
        }

        let payload: Payload = try await request(path: "/memory/entries", method: "GET")
        return SBMemorySnapshot(
            workingMemory: payload.workingMemory.map {
                SBMemoryEntry(
                    id: "\($0.sessionId ?? "session"):\($0.key)",
                    title: $0.key,
                    detail: $0.content,
                    kind: .working,
                    createdAt: parseFlexibleDate($0.createdAt),
                    updatedAt: parseFlexibleDate($0.updatedAt),
                    status: $0.memoryType,
                    metadataSummary: $0.sessionId
                )
            },
            episodes: payload.episodes.map {
                SBMemoryEntry(
                    id: $0.episodeId,
                    title: $0.title ?? $0.episodeType,
                    detail: $0.summary ?? "",
                    kind: .episode,
                    createdAt: parseFlexibleDate($0.createdAt),
                    updatedAt: parseFlexibleDate($0.updatedAt),
                    status: $0.episodeType,
                    metadataSummary: nil
                )
            },
            episodicEvents: payload.episodicEvents.map {
                SBMemoryEntry(
                    id: $0.eventId,
                    title: $0.eventType,
                    detail: $0.summary,
                    kind: .episodicEvent,
                    createdAt: parseFlexibleDate($0.createdAt),
                    updatedAt: parseFlexibleDate($0.updatedAt),
                    status: $0.eventType,
                    metadataSummary: nil
                )
            },
            longTerm: payload.longTerm.map {
                SBMemoryEntry(
                    id: $0.memoryId,
                    title: $0.category,
                    detail: $0.content,
                    kind: .longTerm,
                    createdAt: parseFlexibleDate($0.createdAt),
                    updatedAt: parseFlexibleDate($0.updatedAt),
                    status: $0.status,
                    metadataSummary: $0.category
                )
            }
        )
    }

    func forgetMemory(memoryId: String? = nil, sessionId: String? = nil, memoryType: String? = nil, key: String? = nil) async throws {
        struct Payload: Encodable {
            let memoryId: String?
            let sessionId: String?
            let memoryType: String?
            let key: String?

            enum CodingKeys: String, CodingKey {
                case memoryId = "memory_id"
                case sessionId = "session_id"
                case memoryType = "memory_type"
                case key
            }
        }
        _ = try await request(
            path: "/memory/forget",
            method: "POST",
            body: Payload(memoryId: memoryId, sessionId: sessionId, memoryType: memoryType, key: key),
            as: [String: JSONValue].self
        )
    }

    func redactMemory(memoryId: String, replacement: String = "[REDACTED]") async throws {
        struct Payload: Encodable {
            let memoryId: String
            let replacement: String

            enum CodingKeys: String, CodingKey {
                case memoryId = "memory_id"
                case replacement
            }
        }
        _ = try await request(
            path: "/memory/redact",
            method: "POST",
            body: Payload(memoryId: memoryId, replacement: replacement),
            as: [String: JSONValue].self
        )
    }

    func listModels(provider: String) async throws -> SBModelCatalog {
        struct Payload: Decodable {
            let provider: String
            let source: String?
            let models: [String]
            let error: String?
        }

        let normalized = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let safeProvider = shellEscapeSingleArgument(normalized.isEmpty ? "openai" : normalized)
        let result = try await runCommand(command: "sb models --provider \(safeProvider) --json")
        guard result.exitCode == 0 else {
            throw SBClientError.statusCode(result.exitCode, result.output)
        }
        guard let data = result.output.data(using: .utf8) else {
            throw SBClientError.decoding
        }
        do {
            let payload = try JSONDecoder.secondBrainDecoder().decode(Payload.self, from: data)
            let unique = Array(Set(payload.models)).sorted()
            return SBModelCatalog(
                provider: payload.provider,
                source: payload.source,
                models: unique,
                warning: payload.error?.trimmingCharacters(in: .whitespacesAndNewlines)
            )
        } catch {
            throw SBClientError.decoding
        }
    }

    private struct EmptyResponse: Decodable {}
    private struct EmptyBody: Encodable {}
    private struct APIErrorPayload: Decodable {
        let detail: JSONValue?
    }

    private enum JSONValue: Decodable {
        case string(String)
        case number(Double)
        case bool(Bool)
        case integer(Int)
        case object([String: JSONValue])
        case array([JSONValue])
        case null

        init(from decoder: Decoder) throws {
            let container = try decoder.singleValueContainer()
            if container.decodeNil() {
                self = .null
            } else if let value = try? container.decode(String.self) {
                self = .string(value)
            } else if let value = try? container.decode(Int.self) {
                self = .integer(value)
            } else if let value = try? container.decode(Double.self) {
                self = .number(value)
            } else if let value = try? container.decode(Bool.self) {
                self = .bool(value)
            } else if let value = try? container.decode([String: JSONValue].self) {
                self = .object(value)
            } else if let value = try? container.decode([JSONValue].self) {
                self = .array(value)
            } else {
                throw SBClientError.decoding
            }
        }
    }

    private func request<T: Decodable>(path: String, method: String) async throws -> T {
        let request = try makeRequest(path: path, method: method)
        return try await perform(request: request, as: T.self)
    }

    private func request<T: Decodable, B: Encodable>(
        path: String,
        method: String,
        body: B?,
        as type: T.Type = T.self
    ) async throws -> T {
        var request = try makeRequest(path: path, method: method)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        if let body {
            request.httpBody = try JSONEncoder.secondBrainEncoder().encode(body)
        }

        return try await perform(request: request, as: T.self)
    }

    private func perform<T: Decodable>(request: URLRequest, as type: T.Type) async throws -> T {
        let (data, http) = try await send(request: request)
        guard (200...299).contains(http.statusCode) else {
            let detail = decodeErrorDetail(from: data) ?? String(data: data, encoding: .utf8)
            throw SBClientError.statusCode(http.statusCode, detail)
        }

        if T.self == EmptyResponse.self { return EmptyResponse() as! T }

        do {
            return try JSONDecoder.secondBrainDecoder().decode(T.self, from: data)
        } catch {
            throw SBClientError.decoding
        }
    }

    private func requestAllowingClientErrorStatus<T: Decodable, B: Encodable>(
        path: String,
        method: String,
        body: B?,
        as type: T.Type = T.self
    ) async throws -> T {
        var request = try makeRequest(path: path, method: method)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let body {
            request.httpBody = try JSONEncoder.secondBrainEncoder().encode(body)
        }

        let (data, http) = try await send(request: request)
        guard (200...499).contains(http.statusCode) else {
            let detail = decodeErrorDetail(from: data) ?? String(data: data, encoding: .utf8)
            throw SBClientError.statusCode(http.statusCode, detail)
        }

        if T.self == EmptyResponse.self { return EmptyResponse() as! T }

        do {
            return try JSONDecoder.secondBrainDecoder().decode(T.self, from: data)
        } catch {
            let detail = decodeErrorDetail(from: data)
            if let detail, !detail.isEmpty {
                throw SBClientError.statusCode(http.statusCode, detail)
            }
            throw SBClientError.decoding
        }
    }

    private func makeRequest(path: String, method: String) throws -> URLRequest {
        guard let url = URL(string: path, relativeTo: baseURL) else { throw SBClientError.invalidURL }
        var request = URLRequest(url: url)
        request.httpMethod = method
        applyAuth(to: &request)
        return request
    }

    private func shellEscapeSingleArgument(_ value: String) -> String {
        if value.range(of: #"[^A-Za-z0-9._:@/\-]"#, options: .regularExpression) == nil {
            return value
        }
        return "'" + value.replacingOccurrences(of: "'", with: "'\"'\"'") + "'"
    }

    private func send(request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            if let localized = (error as NSError).localizedDescription as String? {
                throw SBClientError.transport(localized)
            }
            throw SBClientError.transport("request failed")
        }
        guard let http = response as? HTTPURLResponse else { throw SBClientError.invalidResponse }
        return (data, http)
    }

    private func decodeErrorDetail(from data: Data) -> String? {
        if let payload = try? JSONDecoder.secondBrainDecoder().decode(APIErrorPayload.self, from: data),
           let detail = stringValue(payload.detail),
           !detail.isEmpty
        {
            return detail
        }
        return nil
    }

    private func applyAuth(to request: inout URLRequest) {
        guard let authToken, !authToken.isEmpty else { return }
        request.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
    }

    private func parseISODate(_ value: String?) -> Date? {
        guard let value, !value.isEmpty else { return nil }
        return ISO8601DateFormatter().date(from: value)
    }

    private func parseFlexibleDate(_ value: String?) -> Date? {
        guard let value, !value.isEmpty else { return nil }
        if let iso = ISO8601DateFormatter().date(from: value) {
            return iso
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
        if let parsed = formatter.date(from: value) {
            return parsed
        }
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
        if let parsed = formatter.date(from: value) {
            return parsed
        }
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss.SSSSSS"
        if let parsed = formatter.date(from: value) {
            return parsed
        }
        formatter.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return formatter.date(from: value)
    }

    private func combinedTracePayloadJSON(
        toolName: String?,
        status: String?,
        toolArgsJSON: String?,
        toolResultJSON: String?
    ) -> String? {
        var payload: [String: Any] = [:]
        if let toolName = normalizedEmbeddedPayload(toolName) {
            payload["tool_name"] = toolName
        }
        if let status = normalizedEmbeddedPayload(status) {
            payload["status"] = status
        }
        if let toolArgs = decodedEmbeddedPayload(toolArgsJSON) {
            payload["tool_args"] = toolArgs
        }
        if let toolResult = decodedEmbeddedPayload(toolResultJSON) {
            payload["tool_result"] = toolResult
        }

        guard !payload.isEmpty else {
            return normalizedEmbeddedPayload(toolResultJSON) ?? normalizedEmbeddedPayload(toolArgsJSON)
        }

        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: []) else {
            return normalizedEmbeddedPayload(toolResultJSON) ?? normalizedEmbeddedPayload(toolArgsJSON)
        }
        return String(data: data, encoding: .utf8)
    }

    private func decodedEmbeddedPayload(_ value: String?) -> Any? {
        guard let normalized = normalizedEmbeddedPayload(value) else { return nil }
        guard let data = normalized.data(using: .utf8) else { return normalized }
        return (try? JSONSerialization.jsonObject(with: data)) ?? normalized
    }

    private func normalizedEmbeddedPayload(_ value: String?) -> String? {
        let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }

    private func stringValue(_ value: JSONValue?) -> String? {
        guard let value else { return nil }
        switch value {
        case .string(let text):
            return text
        case .integer(let intValue):
            return String(intValue)
        case .number(let num):
            if num.rounded() == num {
                return String(Int(num))
            }
            return String(num)
        case .bool(let flag):
            return flag ? "true" : "false"
        case .array(let values):
            let text = values.compactMap { stringValue($0) }.joined(separator: " ")
            return text.isEmpty ? nil : text
        case .object(let object):
            guard JSONSerialization.isValidJSONObject(object.compactMapValues({ jsonObject(for: $0) })) else { return nil }
            let jsonObjectValue = object.compactMapValues { jsonObject(for: $0) }
            guard let data = try? JSONSerialization.data(withJSONObject: jsonObjectValue, options: [.sortedKeys]) else { return nil }
            return String(data: data, encoding: .utf8)
        case .null:
            return nil
        }
    }

    private func decodeAutomation(from object: [String: JSONValue]) throws -> SBAutomation {
        let integrationId = stringValue(object["integration_id"]) ?? ""
        guard !integrationId.isEmpty else { throw SBClientError.decoding }
        let intervalText = stringValue(object["interval_seconds"])
        let intervalSeconds = intervalText.flatMap(Int.init)
        return SBAutomation(
            id: integrationId,
            name: stringValue(object["name"]) ?? integrationId,
            commandTitle: "sb automations run \(integrationId) --json",
            scheduleText: intervalSeconds != nil ? "Every \(intervalSeconds!)s" : "Managed by CLI",
            isEnabled: (stringValue(object["status"]) ?? "").lowercased() == "active",
            nextRunAt: parseFlexibleDate(stringValue(object["updated_at"])),
            integrationType: stringValue(object["integration_type"]),
            source: stringValue(object["source"]),
            latestRunStatus: stringValue(object["latest_run_status"]),
            lastSuccessAt: parseFlexibleDate(stringValue(object["last_success_at"])),
            lastError: stringValue(object["last_error"]),
            recentFailureCount: stringValue(object["recent_failure_count"]).flatMap(Int.init),
            runCount: stringValue(object["run_count"]).flatMap(Int.init)
        )
    }

    private func mapFlagType(
        _ value: String?,
        choices: [String]? = nil,
        isBoolFlag: Bool? = nil
    ) -> SBFlagValueType {
        if isBoolFlag == true { return .bool }
        if let choices, !choices.isEmpty { return .enumeration }
        let normalized = (value ?? "").lowercased()
        if normalized.contains("bool") { return .bool }
        if normalized.contains("int") { return .int }
        if normalized.contains("enum") || normalized.contains("choice") { return .enumeration }
        switch normalized {
        case "boolean", "bool": return .bool
        case "int", "integer": return .int
        case "enum", "choice": return .enumeration
        default: return .string
        }
    }

    private func inferOptionToken(primary: String?, fallbackName: String?) -> String? {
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

    private func jsonObject(for value: JSONValue) -> Any? {
        switch value {
        case .string(let text):
            return text
        case .integer(let intValue):
            return intValue
        case .number(let num):
            return num
        case .bool(let flag):
            return flag
        case .array(let values):
            return values.compactMap { jsonObject(for: $0) }
        case .object(let object):
            return object.compactMapValues { jsonObject(for: $0) }
        case .null:
            return NSNull()
        }
    }

    private func jsonObject(forObject value: [String: JSONValue]) -> Any {
        value.compactMapValues { jsonObject(for: $0) }
    }

    private func stringifyJSON(_ value: Any?) -> String? {
        guard let value else { return nil }
        if let string = value as? String {
            return string
        }
        if JSONSerialization.isValidJSONObject(value),
           let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]),
           let text = String(data: data, encoding: .utf8)
        {
            return text
        }
        return nil
    }

    private func mapSearchType(_ value: String) -> SBSearchResultType {
        switch value.lowercased() {
        case "docs": return .docs
        case "chats": return .chats
        case "decisions": return .decisions
        case "events": return .events
        case "runs", "traces": return .runs
        default: return .docs
        }
    }

    private func mapRunStatus(_ value: String) -> SBRunStatus {
        switch value.lowercased() {
        case "pending": return .queued
        case "queued": return .queued
        case "running": return .running
        case "blocked", "timeout", "timed_out", "error": return .failed
        case "failed": return .failed
        case "canceled", "cancelled": return .canceled
        default: return .completed
        }
    }

    private func mapChatRole(_ value: String) -> SBChatRole {
        switch value.lowercased() {
        case "user": return .user
        case "system": return .system
        default: return .assistant
        }
    }

    private func mapApprovalStatus(_ value: String) -> SBApprovalStatus {
        switch value.lowercased() {
        case "approved": return .approved
        case "denied": return .denied
        default: return .pending
        }
    }

    private func mapApprovalRisk(effect: String?) -> SBRiskLevel {
        guard let effect else { return .medium }
        switch effect.lowercased() {
        case "read_only":
            return .readOnly
        case "low":
            return .low
        case "medium":
            return .medium
        case "high", "destructive", "side_effecting":
            return .high
        default:
            return .medium
        }
    }

    private func normalizeCommandForUI(_ command: String?) -> String? {
        guard var command = command?.trimmingCharacters(in: .whitespacesAndNewlines), !command.isEmpty else {
            return nil
        }
        if command.hasPrefix("sb ") || command == "sb" {
            return command
        }
        command = command.replacingOccurrences(of: #"^\./"#, with: "", options: .regularExpression)
        return "sb \(command)"
    }
}

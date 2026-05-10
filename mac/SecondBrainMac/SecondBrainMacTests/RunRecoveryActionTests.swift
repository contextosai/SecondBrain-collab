import XCTest
@testable import SecondBrainMac

final class RunRecoveryActionTests: XCTestCase {
    func testDeriveTaskRunActionsIncludesRerunReplayStatusAndResume() {
        let run = SBRun(
            id: "trace_123",
            title: "sb tasks run tg_100 --json",
            status: .failed,
            startedAt: Date(),
            durationMs: 10,
            costUsd: nil,
            trigger: "command"
        )
        let commands = [
            SBCommand(path: ["sb", "tasks", "run"], title: "Run Task", description: "", flags: [], riskLevel: .high),
            SBCommand(path: ["sb", "tasks", "status"], title: "Task Status", description: "", flags: [], riskLevel: .readOnly),
            SBCommand(path: ["sb", "tasks", "resume"], title: "Task Resume", description: "", flags: [], riskLevel: .high),
            SBCommand(path: ["sb", "traces", "replay"], title: "Replay Trace", description: "", flags: [], riskLevel: .high),
        ]

        let actions = SBRunRecoveryAction.derive(for: run, availableCommands: commands)

        XCTAssertTrue(actions.contains(where: { $0.kind == .rerun && $0.expectedPath == "sb tasks run" }))
        XCTAssertTrue(actions.contains(where: { $0.kind == .replayTrace && $0.rawCommand == "sb traces replay trace_123" }))
        XCTAssertTrue(actions.contains(where: { $0.kind == .taskStatus && $0.rawCommand == "sb tasks status tg_100" }))
        XCTAssertTrue(actions.contains(where: { $0.kind == .taskResume && $0.rawCommand == "sb tasks resume tg_100" }))
    }

    func testDeriveAutomationRunActionsIncludeFailuresButNotTaskActions() {
        let run = SBRun(
            id: "trace_auto_1",
            title: "sb automations run --due-only",
            status: .failed,
            startedAt: Date(),
            durationMs: 10,
            costUsd: nil,
            trigger: "automation"
        )
        let commands = [
            SBCommand(path: ["sb", "automations", "run"], title: "Run Automations", description: "", flags: [], riskLevel: .high),
            SBCommand(path: ["sb", "automations", "failures"], title: "Automation Failures", description: "", flags: [], riskLevel: .readOnly),
            SBCommand(path: ["sb", "traces", "replay"], title: "Replay Trace", description: "", flags: [], riskLevel: .high),
        ]

        let actions = SBRunRecoveryAction.derive(for: run, availableCommands: commands)

        XCTAssertTrue(actions.contains(where: { $0.kind == .automationFailures }))
        XCTAssertFalse(actions.contains(where: { $0.kind == .taskStatus }))
        XCTAssertFalse(actions.contains(where: { $0.kind == .taskResume }))
    }
}

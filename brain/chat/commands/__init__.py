"""Chat slash-command infrastructure."""

from .base import CommandContext, SlashCommand, confirm_mutating_command, tokenize_slash
from .registry import CommandRegistry


def build_default_registry(ctx: CommandContext) -> CommandRegistry:
    """Create a fully-populated command registry."""
    from .core import (
        HelpCommand,
        AntahkaranaCommand,
        PackCommand,
        OpenLoopsCommand,
        AgentsCommand,
        TeamCommand,
        IngestCommand,
        ToolsCommand,
        StatusCommand,
        InstructionsCommand,
        SourcesCommand,
        DiffCommand,
        ReviewCommand,
        CompactCommand,
        CostCommand,
        ContextCommand,
        SessionCommand,
        HistoryCommand,
        SaveCommand,
        UndoCommand,
        ExitCommand,
        PermissionsCommand,
        NameCommand,
        PasteCommand,
    )
    from .config import (
        WebCommand,
        ModeCommand,
        TopkCommand,
        ThinkCommand,
        VerboseCommand,
        ProviderCommand,
        ModelsCommand,
        ModelCommand,
        AgentProfileCommand,
        VimCommand,
        ThemeCommand,
        SettingsCommand,
        DirectoryCommand,
    )
    from .providers import ProvidersCommand
    from .work import WorkCommand
    from .workforce import WorkforceCommand
    from .tasks import TasksCommand
    from .meeting_flow import MeetingFlowCommand
    from .a2a import A2ACommand
    from .mcp import MCPCommand
    from .decisions import DecisionsCommand
    from .traces import TracesCommand
    from .brief import BriefCommand, PrototypeCommand
    from .reindex import ReindexCommand
    from .flow import (
        BuildAdkCommand,
        RegistryCommand,
        ReleaseFlowCommand,
        RegistryRolloutCommand,
        IncidentFlowCommand,
        FailedRunFixCommand,
        DelegateFlowCommand,
        WeeklyOpsFlowCommand,
    )
    from .integrations import (
        IntegrationsCommand,
        IntegrationSyncCommand,
        IntegrationTestCommand,
        IntegrationSyncAllCommand,
        AutomationRunsCommand,
        AutomationFailuresCommand,
        AutomationPauseCommand,
        AutomationResumeCommand,
        AutomationRemoveCommand,
        AutomationCleanupCommand,
        AutomationDoctorCommand,
        AutomationFixCommand,
        AutomationFixesCommand,
        AutomationStatusCommand,
        AutomationsCommand,
    )
    from .memory import MemoryCommand
    from .workflow_automations import WorkflowAutomationsCommand
    from .travel import TravelCommand
    from .brain import BrainCommand
    from .agent_builder import AgentCommand
    from .agentic_cmds import (
        PlanCommand,
        ApplyCommand,
        RunCommand,
        WhyCommand,
        ContextInspectCommand,
        TraceInspectCommand,
        EvalCommand,
    )
    from .skills import SkillsCommand
    from .voice import VoiceCommand
    from .file_cmd import FileCommand
    from .diag import DiagCommand
    from .health import HealthCommand
    from .user_commands import load_user_commands
    from .init_cmd import InitCommand
    from .core import CopyCommand

    registry = CommandRegistry()
    for cmd_class in (
        HelpCommand,
        AntahkaranaCommand,
        PackCommand,
        OpenLoopsCommand,
        AgentsCommand,
        TeamCommand,
        IngestCommand,
        ToolsCommand,
        StatusCommand,
        InstructionsCommand,
        SourcesCommand,
        DiffCommand,
        ReviewCommand,
        CompactCommand,
        CostCommand,
        ContextCommand,
        SessionCommand,
        HistoryCommand,
        SaveCommand,
        CopyCommand,
        UndoCommand,
        ExitCommand,
        PermissionsCommand,
        NameCommand,
        ProvidersCommand,
        WebCommand,
        ModeCommand,
        TopkCommand,
        ThinkCommand,
        VerboseCommand,
        ProviderCommand,
        ModelsCommand,
        ModelCommand,
        AgentProfileCommand,
        VimCommand,
        ThemeCommand,
        SettingsCommand,
        DirectoryCommand,
        InitCommand,
        WorkCommand,
        WorkforceCommand,
        TasksCommand,
        MeetingFlowCommand,
        A2ACommand,
        MCPCommand,
        DecisionsCommand,
        TracesCommand,
        BriefCommand,
        PrototypeCommand,
        ReindexCommand,
        BuildAdkCommand,
        RegistryCommand,
        ReleaseFlowCommand,
        RegistryRolloutCommand,
        IncidentFlowCommand,
        FailedRunFixCommand,
        DelegateFlowCommand,
        WeeklyOpsFlowCommand,
        IntegrationsCommand,
        IntegrationSyncCommand,
        IntegrationTestCommand,
        IntegrationSyncAllCommand,
        AutomationRunsCommand,
        AutomationFailuresCommand,
        AutomationPauseCommand,
        AutomationResumeCommand,
        AutomationRemoveCommand,
        AutomationCleanupCommand,
        AutomationDoctorCommand,
        AutomationFixCommand,
        AutomationFixesCommand,
        AutomationStatusCommand,
        AutomationsCommand,
        MemoryCommand,
        WorkflowAutomationsCommand,
        TravelCommand,
        BrainCommand,
        AgentCommand,
        PlanCommand,
        ApplyCommand,
        RunCommand,
        WhyCommand,
        ContextInspectCommand,
        TraceInspectCommand,
        EvalCommand,
        SkillsCommand,
        VoiceCommand,
        PasteCommand,
        FileCommand,
        DiagCommand,
        HealthCommand,
    ):
        registry.register(cmd_class(ctx))

    # Register user-defined commands from TOML files
    try:
        for user_cmd in load_user_commands(ctx.settings):
            registry.register(user_cmd)
    except Exception:
        pass

    return registry


__all__ = [
    "CommandContext",
    "CommandRegistry",
    "SlashCommand",
    "build_default_registry",
    "confirm_mutating_command",
    "tokenize_slash",
]

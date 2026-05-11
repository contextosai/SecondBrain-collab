"""Chat slash-command infrastructure."""

from .base import CommandContext, SlashCommand, confirm_mutating_command, tokenize_slash
from .registry import CommandRegistry


def build_default_registry(ctx: CommandContext) -> CommandRegistry:
    """Create a fully-populated command registry."""
    from .a2a import A2ACommand
    from .agent_builder import AgentCommand
    from .agentic_cmds import (
        ApplyCommand,
        ContextInspectCommand,
        EvalCommand,
        PlanCommand,
        RunCommand,
        TraceInspectCommand,
        WhyCommand,
    )
    from .brain import BrainCommand
    from .brief import BriefCommand, PrototypeCommand
    from .config import (
        AgentProfileCommand,
        DirectoryCommand,
        ModeCommand,
        ModelCommand,
        ModelsCommand,
        ProviderCommand,
        SettingsCommand,
        ThemeCommand,
        ThinkCommand,
        TopkCommand,
        VerboseCommand,
        VimCommand,
        WebCommand,
    )
    from .core import (
        AgentsCommand,
        AntahkaranaCommand,
        CompactCommand,
        ContextCommand,
        CopyCommand,
        CostCommand,
        DiffCommand,
        ExitCommand,
        HelpCommand,
        HistoryCommand,
        IngestCommand,
        InstructionsCommand,
        NameCommand,
        OpenLoopsCommand,
        PackCommand,
        PasteCommand,
        PermissionsCommand,
        ReviewCommand,
        SaveCommand,
        SessionCommand,
        SourcesCommand,
        StatusCommand,
        TeamCommand,
        ToolsCommand,
        UndoCommand,
    )
    from .decisions import DecisionsCommand
    from .diag import DiagCommand
    from .file_cmd import FileCommand
    from .flow import (
        BuildAdkCommand,
        DelegateFlowCommand,
        FailedRunFixCommand,
        IncidentFlowCommand,
        RegistryCommand,
        RegistryRolloutCommand,
        ReleaseFlowCommand,
        WeeklyOpsFlowCommand,
    )
    from .health import HealthCommand
    from .init_cmd import InitCommand
    from .integrations import (
        AutomationCleanupCommand,
        AutomationDoctorCommand,
        AutomationFailuresCommand,
        AutomationFixCommand,
        AutomationFixesCommand,
        AutomationPauseCommand,
        AutomationRemoveCommand,
        AutomationResumeCommand,
        AutomationRunsCommand,
        AutomationsCommand,
        AutomationStatusCommand,
        IntegrationsCommand,
        IntegrationSyncAllCommand,
        IntegrationSyncCommand,
        IntegrationTestCommand,
    )
    from .mcp import MCPCommand
    from .meeting_flow import MeetingFlowCommand
    from .memory import MemoryCommand
    from .providers import ProvidersCommand
    from .reindex import ReindexCommand
    from .skills import SkillsCommand
    from .tasks import TasksCommand
    from .traces import TracesCommand
    from .travel import TravelCommand
    from .user_commands import load_user_commands
    from .voice import VoiceCommand
    from .work import WorkCommand
    from .workflow_automations import WorkflowAutomationsCommand
    from .workforce import WorkforceCommand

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

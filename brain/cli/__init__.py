"""SecondBrain CLI - Local-first knowledge management."""
# ruff: noqa: E402

import os
import sys
from pathlib import Path
from textwrap import dedent


def _bootstrap_env() -> None:
    """Load local env files when running CLI directly (python -m brain.cli)."""
    try:
        from dotenv import load_dotenv
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return

    repo_root = Path(__file__).resolve().parents[2]
    keys_env_default = Path.home() / ".config" / "secondbrain" / "keys.env"
    keys_env_file = Path(os.environ.get("SB_KEYS_ENV_FILE", str(keys_env_default))).expanduser()
    env_files = (
        repo_root / ".env",
        repo_root / ".env.local",
        keys_env_file,
    )
    for env_file in env_files:
        if env_file.is_file():
            load_dotenv(env_file, override=False)

    # After .env files, load any additional keys stored in the OS keychain
    # (keys not already set by .env take their value from the keychain).
    try:
        from brain.secrets.keyring_store import inject_into_env

        inject_into_env(overwrite=False)
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass  # keyring optional — never crash startup


_bootstrap_env()

# Suppress embedding/model progress noise (e.g. "Loading weights")
if os.environ.get("SB_VERBOSE_EMBEDDINGS", "").lower() not in {"1", "true", "yes"}:
    # Hugging Face uses the plural form; keep singular for backward compatibility.
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    os.environ["HF_HUB_DISABLE_PROGRESS_BAR"] = "1"
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import typer

from brain.autotune import cli as _autotune_cli
from brain.cli import a2a as _a2a
from brain.cli import actions_cmd as _actions_cmd
from brain.cli import agent_cmd as _agent_cmd
from brain.cli import agent_enhancements_cmd as _agent_enhancements_cmd
from brain.cli import agent_harness_cmd as _agent_harness_cmd
from brain.cli import agentic_cmd as _agentic_cmd
from brain.cli import agents as _agents
from brain.cli import antahkarana_cmd as _antahkarana_cmd
from brain.cli import apple_cmd as _apple_cmd
from brain.cli import approvals_cmd as _approvals_cmd
from brain.cli import governance_cmd as _governance_cmd
from brain.cli import asana_cmd as _asana_cmd
from brain.cli import ask as _ask
from brain.cli import autodata_cmd as _autodata_cmd
from brain.cli import sql_cmd as _sql_cmd
from brain.cli import session_log_cmd as _session_log_cmd
from brain.cli import autogenesis_cmd as _autogenesis_cmd
from brain.cli import automations as _automations
from brain.cli import backup_cmd as _backup_cmd
from brain.cli import bench_cmd as _bench_cmd
from brain.cli import boot_cmd as _boot_cmd
from brain.cli import brain_cmds as _brain_cmds

# Register commands from sub-modules.
from brain.cli import brief_cmd as _brief_cmd
from brain.cli import cache_cmd as _cache_cmd
from brain.cli import capture_cmd as _capture_cmd
from brain.cli import capabilities as _capabilities
from brain.cli import chat as _chat
from brain.cli import code as _code
from brain.cli import codebase_cmd as _codebase_cmd
from brain.cli import commitments as _commitments
from brain.cli import company_brain as _company_brain
from brain.cli import compress_cmd as _compress_cmd
from brain.cli import concierge_cmd as _concierge_cmd
from brain.cli import config_cmd as _config_cmd
from brain.cli import connectors as _connectors
from brain.cli import context as _context
from brain.cli import daily_cmd as _daily_cmd
from brain.cli import data_agent_cmd as _data_agent_cmd
from brain.cli import dataset_profile_cmd as _dataset_profile_cmd
from brain.cli import decide_cmd as _decide_cmd
from brain.cli import decision_records as _decision_records
from brain.cli import decisions as _decisions
from brain.cli import dev as _dev
from brain.cli import dify_cmd as _dify_cmd
from brain.cli import discord_cmd as _discord_cmd
from brain.cli import docs_cmd as _docs_cmd
from brain.cli import doctor as _doctor
from brain.cli import drafts_cmd as _drafts_cmd
from brain.cli import embeddings_cmd as _embeddings_cmd
from brain.cli import env_cmd as _env_cmd
from brain.cli import eval_cmds as _eval_cmds
from brain.cli import eval_patterns_cmd as _eval_patterns_cmd
from brain.cli import experiment_cmds as _experiment_cmds
from brain.cli import gateway as _gateway
from brain.cli import gcal_cmd as _gcal_cmd
from brain.cli import gmail_cmd as _gmail_cmd
from brain.cli import graph as _graph
from brain.cli import grounded_cmd as _grounded_cmd
from brain.cli import habits_cmd as _habits_cmd
from brain.cli import harness_cmd as _harness_cmd
from brain.cli import heartbeat_cmd as _heartbeat_cmd
from brain.cli import home as _home
from brain.cli import hooks_cmd as _hooks_cmd
from brain.cli import identity as _identity
from brain.cli import improve as _improve
from brain.cli import inbox_cmd as _inbox_cmd
from brain.cli import indriya_cmd as _indriya_cmd
from brain.cli import ingest as _ingest
from brain.cli import integrations as _integrations
from brain.cli import kernel_cmd as _kernel_cmd
from brain.cli import keys_cmd as _keys_cmd
from brain.cli import knowledge as _knowledge
from brain.cli import linear_cmd as _linear_cmd
from brain.cli import listen as _listen_cmd
from brain.cli import marketer as _marketer
from brain.cli import mcp as _mcp
from brain.cli import meet_cmd as _meet_cmd
from brain.cli import meeting_cmd as _meeting_cmd
from brain.cli import memory as _memory
from brain.cli import music as _music
from brain.cli import n8n_cmd as _n8n_cmd
from brain.cli import obsidian_cmd as _obsidian_cmd
from brain.cli import ollama_cmd as _ollama_cmd
from brain.cli import onboard as _onboard
from brain.cli import ontology as _ontology
from brain.cli import digest_cmd as _digest_cmd
from brain.cli import open_loops as _open_loops
from brain.cli import operator_identity as _operator_identity
from brain.cli import ops_cmd as _ops_cmd
from brain.cli import outcome_cmd as _outcome_cmd
from brain.cli import pack as _pack
from brain.cli import parity_cmd as _parity_cmd
from brain.cli import plugins as _plugins
from brain.cli import policy_cmd as _policy_cmd
from brain.cli import privacy_cmd as _privacy_cmd
from brain.cli import proactivity_cmd as _proactivity_cmd
from brain.cli import profile_cmd as _profile_cmd
from brain.cli import project as _project_cmd
from brain.cli import projects as _projects
from brain.cli import prompt_cmds as _prompt_cmds
from brain.cli import providers_cmd as _providers_cmd
from brain.cli import quality as _quality
from brain.cli import quota_cmd as _quota_cmd
from brain.cli import reflect_cmd as _reflect_cmd
from brain.cli import registry as _registry
from brain.cli import reindex as _reindex
from brain.cli import report_cmd as _report_cmd
from brain.cli import research as _research
from brain.cli import research_brief as _research_brief
from brain.cli import route_cmd as _route_cmd
from brain.cli import routines as _routines
from brain.cli import routines_templates_cmd as _routines_templates_cmd
from brain.cli import run_pattern as _run_pattern
from brain.cli import runtime_guard_cmd as _runtime_guard_cmd
from brain.cli import sdk_cmd as _sdk_cmd
from brain.cli import security as _security
from brain.cli import serve as _serve
from brain.cli import serve_token as _serve_token
from brain.cli import sessions as _sessions
from brain.cli import simulate as _simulate
from brain.cli import skills as _skills
from brain.cli import slack_cmd as _slack_cmd
from brain.cli import social_cmd as _social_cmd
from brain.cli import snapshot_cmd as _snapshot_cmd
from brain.cli import stack_cmd as _stack_cmd
from brain.cli import superpowers_cmd as _superpowers_cmd
from brain.cli import tasks as _tasks
from brain.cli import teams_cmd as _teams_cmd
from brain.cli import today_cmd as _today_cmd
from brain.cli import tools as _tools
from brain.cli import traces as _traces
from brain.cli import travel as _travel
from brain.cli import ui_schema as _ui_schema
from brain.cli import vault_cmd as _vault_cmd
from brain.cli import voice as _voice
from brain.cli import week_cmd as _week_cmd
from brain.cli import wiki_cmd as _wiki_cmd
from brain.cli import workflow as _workflow
from brain.cli import workforce as _workforce

app = typer.Typer(
    name="sb",
    help=dedent(
        """\
        SecondBrain - Personal operating system for trusted memory and action

        Start here:
          sb onboard
          sb home
          sb doctor
          sb capture note "Remember this"
          sb today
          sb inbox brief
          sb meeting prep
        """
    ),
)


@app.callback(invoke_without_command=True)
def _main_callback(
    ctx: typer.Context,
    json_mode: bool = typer.Option(False, "--json", help="Emit JSON output (no Rich formatting)"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress non-essential output"),
) -> None:
    """Route bare ``sb`` to the welcome screen or the chat REPL."""
    # Stash global output flags for sub-commands.
    ctx.ensure_object(dict)
    ctx.obj["json_mode"] = json_mode
    ctx.obj["quiet"] = quiet

    if ctx.invoked_subcommand is not None:
        return

    from rich.console import Console

    from brain.cli._welcome import detect_first_run, show_returning_banner, show_welcome_screen

    console = Console()
    if sys.stdin.isatty() and not json_mode:
        _home.launch_home(interactive=True)
        raise typer.Exit()
    if detect_first_run():
        show_welcome_screen(console)
    else:
        show_returning_banner(console)


@app.command("index")
def index_alias(
    json_out: bool = typer.Option(False, "--json", help="Output JSON"),
) -> None:
    """Alias for `sb context index` (optional offline index build)."""
    _context.run_context_index(json_out=json_out)


# Sub-app Typers
graph_app = typer.Typer(help="Context graph operations.")
decisions_app = typer.Typer(help="Decision catalog operations.")
tasks_app = typer.Typer(help="Task planning and execution.")
policy_app = typer.Typer(
    cls=_policy_cmd.PolicyAliasGroup,
    help="Policy simulation, task-graph policy preview, and governance diagnostics.",
)
agents_app = typer.Typer(help="Agent profile operations.")
identity_app = typer.Typer(help="Semantic identity and lineage operations.")
agent_identity_app = typer.Typer(help="Operator controls for local agent identity.")
ontology_app = typer.Typer(help="Ontology and glossary operations.")
schema_app = typer.Typer(help="Schema registry operations.")
security_app = typer.Typer(help="Security and consent operations.")
connectors_app = typer.Typer(help="Connector, backfill, and replay operations.")
code_app = typer.Typer(help="Code analysis and generation operations.")
projects_app = typer.Typer(help="Project management operations.")
outcome_app = typer.Typer(help="Outcome Factory — turn context into compounding outcomes.")
research_app = typer.Typer(help="Research and synthesis operations.")
routines_app = typer.Typer(
    help="Recurring automations (routines): schedules, API triggers, and GitHub webhooks."
)
workflow_app = typer.Typer(help="Workflow automation operations.")
workforce_app = typer.Typer(help="AI workforce orchestration operations.")
gateway_app = typer.Typer(help="Gateway runtime operations.")
doctor_app = typer.Typer(help="Environment health and repair operations.")
skills_app = typer.Typer(help="Local skill-pack discovery operations.")
docs_app = typer.Typer(help="Auto-generated reference docs for CLI, providers, and decisions.")
plugins_app = typer.Typer(help="Plugin manifest and capability operations.")
capabilities_app = typer.Typer(help="Unified capability bundles and inventory.")
company_brain_app = typer.Typer(
    help="Company Brain - compile operating knowledge into executable agent skill drafts."
)
sessions_app = typer.Typer(
    help="Chat, durable background session, and recurring scout automation operations."
)
context_app = typer.Typer(help="Codified-context registry and drift operations.")
knowledge_app = typer.Typer(help="Promoted knowledge inspection operations.")
mcp_app = typer.Typer(help="MCP registry, discovery, and execution operations.")
traces_app = typer.Typer(help="Decision trace inspection and replay.")
a2a_app = typer.Typer(help="A2A bus and agent-card operations.")
apple_app = typer.Typer(help="Local Apple Mail/Calendar/Reminders integration operations.")
registry_app = typer.Typer(help="Layered registry snapshot operations.")
integrations_app = typer.Typer(help="Integration registry and sync automation operations.")
automations_app = typer.Typer(help="Automation operations over integration-backed jobs.")
memory_app = typer.Typer(help="Persistent memory subsystem operations.")
config_app = typer.Typer(help="Configuration management operations.")
brain_intelligence_app = typer.Typer(help="Intelligence subsystem operations.")
travel_app = typer.Typer(help="Cognitive travel planning operations.")
concierge_app = typer.Typer(
    help="Travel Concierge — memory-aware planner with adaptive replanning."
)
marketer_app = typer.Typer(help="marketer — end-to-end campaign planning agent.")
dev_app = typer.Typer(help="Developer workflow operations.")
dataset_app = typer.Typer(help="Versioned dataset management.")
experiment_app = typer.Typer(help="Experiment tracking and comparison.")
prompts_app = typer.Typer(help="Prompt management, tagging, and replay.")
agentic_app = typer.Typer(help="Agentic Runtime — Planner→Executor→Critic loop.")
eval_app = typer.Typer(help="Evaluation operations.")
env_app = typer.Typer(help="RL-style local environment episodes and fixtures.")
data_agent_app = typer.Typer(
    help="Data Agent — advanced grounded answers with explicit plan/debug output."
)
harness_app = typer.Typer(
    help="Harness Router — unified interface for Claude Code, Codex, and Gemini CLI with auto-selection."  # noqa: E501
)
keys_app = typer.Typer(
    help="Keys — OS keychain management for provider API keys (store, retrieve, delete)."
)
claude_app = typer.Typer(
    help="Claude Code CLI bridge — run claude inline or as a durable background session."
)
codex_app = typer.Typer(
    help="Codex CLI bridge — run codex inline or as a durable background session."
)
superpowers_app = typer.Typer(
    help="Superpowers — manage durable Claude/Codex bridge sessions and related state."
)
workspace_context_app = typer.Typer(
    help="Workspace context — standing instructions auto-prepended to every bridge call."
)
workspace_app = typer.Typer(
    help="Multi-tenant workspace registry — workspaces and bearer tokens (Phase 3)."
)
notifications_app = typer.Typer(
    help="Typed notifications — first-party SB inbox (session completions, decisions, autopilot runs)."  # noqa: E501
)
daemon_app = typer.Typer(
    help="SB daemon — long-running background worker (sweeper, task queue, harness refresh)."
)
grounded_app = typer.Typer(
    help="Grounded reasoning — KARL-inspired closed-corpus QA, eval, and synthesis."
)
autodata_app = typer.Typer(
    help="AutoData — agentic self-instruct that creates high-quality QA datasets from grounded sources."  # noqa: E501
)
sql_app = typer.Typer(
    help="SQL runner — safety-guarded read-only execution against SQLite domain DBs (AST verify + timeout)."  # noqa: E501
)
autotune_app = typer.Typer(
    help="Constrained autotuning for prompts, retrieval, routers, and planners."
)
providers_app = typer.Typer(help="LLM provider health and diagnostics.")
bench_app = typer.Typer(help="Latency benchmarking for providers and retrieval.")
antahkarana_app = typer.Typer(
    help=(
        "Antahkarana Stack — Vedic-inspired runtime responsibilities, "
        "layer status, and cognitive loop."
    )
)
codebase_app = typer.Typer(
    help="Codebase sensor — index, search, and promote local source files into the brain."
)
project_app = typer.Typer(
    help="Project mode — long-horizon coding-agent scaffolding (.sb/ + features.json + progress.md)."  # noqa: E501
)
indriya_app = typer.Typer(
    help="Indriya — operational local-first source runtime and control plane."
)
notion_app = typer.Typer(help="Notion — bidirectional workspace sync, webhooks, and writeback.")
simulate_app = typer.Typer(help="Synthetic simulation suites and offline conversation replay.")
wiki_app = typer.Typer(help="LLM Wiki — persistent, compounding personal knowledge base.")
report_app = typer.Typer(help="Generate stakeholder reports from data files.")
n8n_app = typer.Typer(help="n8n workflow automation — invoke governed workflows as tools.")
dify_app = typer.Typer(help="Dify AI apps — invoke external AI flows as governed tools.")
ollama_app = typer.Typer(help="Ollama provider and embedding backend diagnostics.")
embeddings_app = typer.Typer(
    help="Embedding providers — list, probe, benchmark across Voyage/OpenAI/Cohere/Jina/local."
)
stack_app = typer.Typer(help="Optional integration stack health checks.")
privacy_app = typer.Typer(help="Privacy and trust audit commands.")
runtime_guard_app = typer.Typer(help="Governed runtime tool-contract operations.")

app.add_typer(graph_app, name="graph")
app.add_typer(decisions_app, name="decisions")
app.add_typer(tasks_app, name="tasks")
app.add_typer(policy_app, name="policy")
app.add_typer(agents_app, name="agents")
app.add_typer(identity_app, name="identity")
app.add_typer(agent_identity_app, name="agent-identity")
app.add_typer(ontology_app, name="ontology")
app.add_typer(schema_app, name="schema")
app.add_typer(security_app, name="security")
app.add_typer(connectors_app, name="connectors")
app.add_typer(code_app, name="code")
app.add_typer(projects_app, name="projects")
app.add_typer(outcome_app, name="outcome")
app.add_typer(research_app, name="research")
app.add_typer(workflow_app, name="workflow")
app.add_typer(workforce_app, name="workforce")
app.add_typer(routines_app, name="routines")
app.add_typer(gateway_app, name="gateway")
app.add_typer(doctor_app, name="doctor")
app.add_typer(skills_app, name="skills")
app.add_typer(docs_app, name="docs")
app.add_typer(plugins_app, name="plugins")
app.add_typer(capabilities_app, name="capabilities")
app.add_typer(company_brain_app, name="company-brain")
app.add_typer(sessions_app, name="sessions")
app.add_typer(context_app, name="context")
app.add_typer(knowledge_app, name="knowledge")
app.add_typer(mcp_app, name="mcp")
app.add_typer(traces_app, name="traces")
app.add_typer(a2a_app, name="a2a")
app.add_typer(apple_app, name="apple")
app.add_typer(registry_app, name="registry")
app.add_typer(integrations_app, name="integrations")
app.add_typer(automations_app, name="automations")
app.add_typer(memory_app, name="memory")
app.add_typer(config_app, name="config")
app.add_typer(brain_intelligence_app, name="brain")
app.add_typer(travel_app, name="travel")
app.add_typer(concierge_app, name="concierge")
app.add_typer(marketer_app, name="marketer")
app.add_typer(dev_app, name="dev")
app.add_typer(dataset_app, name="dataset")
app.add_typer(experiment_app, name="experiment")
app.add_typer(prompts_app, name="prompts")
app.add_typer(agentic_app, name="agentic")
app.add_typer(eval_app, name="eval")
app.add_typer(env_app, name="env")
app.add_typer(data_agent_app, name="data-agent")
app.add_typer(harness_app, name="harness")
app.add_typer(keys_app, name="keys")
app.add_typer(claude_app, name="claude")
app.add_typer(codex_app, name="codex")
app.add_typer(superpowers_app, name="superpowers")
app.add_typer(workspace_context_app, name="workspace-context")
app.add_typer(workspace_app, name="workspace")
app.add_typer(notifications_app, name="notifications")
app.add_typer(daemon_app, name="daemon")
app.add_typer(grounded_app, name="grounded")
app.add_typer(autodata_app, name="autodata")
app.add_typer(sql_app, name="sql")
app.add_typer(autotune_app, name="autotune")
app.add_typer(providers_app, name="providers")
app.add_typer(bench_app, name="bench")
app.add_typer(antahkarana_app, name="antahkarana")
app.add_typer(codebase_app, name="codebase")
app.add_typer(project_app, name="project")
app.add_typer(indriya_app, name="indriya")
app.add_typer(notion_app, name="notion")
app.add_typer(simulate_app, name="simulate")
app.add_typer(wiki_app, name="wiki")
app.add_typer(report_app, name="report")
app.add_typer(n8n_app, name="n8n")
app.add_typer(dify_app, name="dify")
app.add_typer(ollama_app, name="ollama")
app.add_typer(stack_app, name="stack")
app.add_typer(privacy_app, name="privacy")
app.add_typer(runtime_guard_app, name="runtime-guard")
agp_app = typer.Typer(
    help="Autogenesis Protocol — RSPL resources, SEPL self-evolution loop, and AutoTune bridge."
)
app.add_typer(agp_app, name="agp")
bridge_app = typer.Typer(
    help="File-based multi-channel task bridge — submit, inspect, complete tasks across channels."
)
app.add_typer(bridge_app, name="bridge")
friction_app = typer.Typer(
    help="Friction detector — scan for accumulating issues (stale tasks, old open loops, gaps)."
)
app.add_typer(friction_app, name="friction")
sentinel_app = typer.Typer(
    help="Workspace sentinels — pause / dnd / presenter signals that gate autonomous work."
)
app.add_typer(sentinel_app, name="sentinel")
host_app = typer.Typer(help="Per-machine identity (machine_id, label) for fleet coordination.")
app.add_typer(host_app, name="host")
maintenance_app = typer.Typer(
    help="Maintenance runtime — manual ticks + config for the periodic housekeeping loop."
)
app.add_typer(maintenance_app, name="maintenance")
activity_app = typer.Typer(
    help="Owner-activity tracker — record / inspect last interaction per channel."
)
app.add_typer(activity_app, name="activity")
questions_app = typer.Typer(
    help="Pending questions — deferred Q&A queue for the operator (ask, answer, cancel)."
)
app.add_typer(questions_app, name="questions")

_home.register(app)
_onboard.register(app)
_actions_cmd.register(app)
_indriya_cmd.register(indriya_app)
_agents.register(agents_app)
_skills.register(skills_app)
_docs_cmd.register(docs_app)
_plugins.register(plugins_app)
_capabilities.register(capabilities_app)
_company_brain.register(company_brain_app)
_sessions.register(sessions_app)
_context.register(context_app)
_knowledge.register(knowledge_app)
_mcp.register(mcp_app)
_a2a.register(a2a_app)
_apple_cmd.register(apple_app)
_registry.register(registry_app)
_integrations.register(integrations_app)
_automations.register(automations_app)
_memory.register(memory_app)
_ingest.register(app)
_ask.register(app)
_pack.register(app)
_brief_cmd.register(app)
_today_cmd.register(app)
_week_cmd.register(app)
_decide_cmd.register(app)
_reflect_cmd.register(app)
_chat.register(app)
_improve.register(app)
_open_loops.register(app)
_digest_cmd.register(app)
_graph.register(graph_app)
_decisions.register(decisions_app)
_decision_records.register(decisions_app)
_tasks.register(tasks_app, app, policy_app=policy_app)
_agent_harness_cmd.register(app, traces_app=traces_app)
_traces.register(traces_app)
_traces.register_trace_alias(app)
_identity.register(identity_app)
_operator_identity.register(agent_identity_app)
_ontology.register(ontology_app, schema_app)
_security.register(security_app)
_connectors.register(connectors_app)
_tools.register(app)
_eval_cmds.register(app, eval_app)
_eval_patterns_cmd.register(eval_app)
_env_cmd.register(env_app)
_code.register(code_app)
_projects.register(projects_app)
_outcome_cmd.register(outcome_app)
_outcome_cmd.register_top_level(app)
_commitments.register(app)
_research.register(research_app)
_research_brief.register(app)
_workflow.register(workflow_app)
_workforce.register(workforce_app)
_routines.register(routines_app)
_gateway.register(gateway_app)
_reindex.register(app)
_doctor.register(doctor_app)
_config_cmd.register(config_app)
_brain_cmds.register(brain_intelligence_app)
_travel.register(travel_app)
_concierge_cmd.register(concierge_app)
_marketer.register(marketer_app)
_dev.register(dev_app)
_experiment_cmds.register_dataset(dataset_app)
_dataset_profile_cmd.register(dataset_app)
_experiment_cmds.register_experiment(experiment_app)
_report_cmd.register(report_app)
_agent_cmd.register(app)
_agent_enhancements_cmd.register(app)
_prompt_cmds.register(prompts_app)
_agentic_cmd.register(agentic_app)
_snapshot_cmd.register(app)
_simulate.register(simulate_app)
_backup_cmd.register(app)
_data_agent_cmd.register(data_agent_app)
_embeddings_cmd.register(embeddings_app)
app.add_typer(embeddings_app, name="embeddings")
_harness_cmd.register(harness_app)
_keys_cmd.register(keys_app)
_superpowers_cmd.register_claude(claude_app)
_superpowers_cmd.register_codex(codex_app)
_superpowers_cmd.register_superpowers(superpowers_app)
from brain.cli import workspace_context_cmd as _workspace_context_cmd  # noqa: E402

_workspace_context_cmd.register(workspace_context_app)
from brain.cli import workspace as _workspace_cmd  # noqa: E402

_workspace_cmd.register(workspace_app)
from brain.cli import notifications_cmd as _notifications_cmd  # noqa: E402

_notifications_cmd.register(notifications_app)
from brain.cli import daemon_cmd as _daemon_cmd  # noqa: E402

_daemon_cmd.register(daemon_app)
from brain.cli import bridge_cmd as _bridge_cmd  # noqa: E402

_bridge_cmd.register(bridge_app)
from brain.cli import friction_cmd as _friction_cmd  # noqa: E402

_friction_cmd.register(friction_app)
from brain.cli import sentinel_cmd as _sentinel_cmd  # noqa: E402

_sentinel_cmd.register(sentinel_app)
from brain.cli import identity_host_cmd as _identity_host_cmd  # noqa: E402

_identity_host_cmd.register(host_app)
from brain.cli import maintenance_cmd as _maintenance_cmd  # noqa: E402

_maintenance_cmd.register(maintenance_app)
from brain.cli import activity_cmd as _activity_cmd  # noqa: E402

_activity_cmd.register(activity_app)
from brain.cli import questions_cmd as _questions_cmd  # noqa: E402

_questions_cmd.register(questions_app)
_grounded_cmd.register(grounded_app)
_autodata_cmd.register(autodata_app)
_sql_cmd.register(sql_app)
_autotune_cli.register(autotune_app)
_providers_cmd.register(providers_app)
_bench_cmd.register(bench_app)
_antahkarana_cmd.register(antahkarana_app)
_codebase_cmd.register(codebase_app)
_project_cmd.register(project_app)
_autogenesis_cmd.register(agp_app)
_ui_schema.register(app)
_serve.register(app)
_serve_token.register(app)
_voice.register(app)
_run_pattern.register(app)
_meeting_cmd.register(app)
_kernel_cmd.register(app)
_session_log_cmd.register(app)
_listen_cmd.register(app)
_capture_cmd.register(app)
_meet_cmd.register(app)
_music.register(app)
_route_cmd.register(app)
_boot_cmd.register(app)
_parity_cmd.register(app)
_wiki_cmd.register(wiki_app)
_daily_cmd.register(app)
_quality.register(app)
_quota_cmd.register(app)
_policy_cmd.register(policy_app)
_approvals_cmd.register(app)
_governance_cmd.register(app)
_compress_cmd.register(app)
_profile_cmd.register(app)
_proactivity_cmd.register(app)
_habits_cmd.register(app)
_drafts_cmd.register(app)
_inbox_cmd.register(app)
_ops_cmd.register(app)
_gmail_cmd.register(app)
_gcal_cmd.register(app)
_slack_cmd.register(app)
_social_cmd.register(app)
_teams_cmd.register(app)
_hooks_cmd.register(app)
_heartbeat_cmd.register(app)
_linear_cmd.register(app)
_asana_cmd.register(app)
_discord_cmd.register(app)
_obsidian_cmd.register(app)
_privacy_cmd.register(app, privacy_app)
_runtime_guard_cmd.register(runtime_guard_app)

from brain.connectors.notion import commands as _notion_cmds  # noqa: E402

_notion_cmds.register(notion_app)
_n8n_cmd.register(n8n_app)
_dify_cmd.register(dify_app)
_ollama_cmd.register(ollama_app)
_stack_cmd.register(stack_app)
_vault_cmd.register(app)  # vault sub-typer registered inside vault_cmd.register()
_cache_cmd.register(app)
app.add_typer(_sdk_cmd.app, name="sdk")
_routines_templates_cmd.register(routines_app)


def main() -> int | None:
    """Stable console-script entrypoint for the `sb` command."""
    return app()


if __name__ == "__main__":
    raise SystemExit(main())

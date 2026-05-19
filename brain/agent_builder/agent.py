"""AgentBuilderAgent — orchestrates the full build pipeline.

Calls:
  AgentBuilderWizard  →  interview user
  AgentScaffolder     →  write files to disk
  AgentRegistry       →  persist manifest + prompt pack
  AgentCardRegistry   →  register A2AAgentCard for discovery
  EventLog            →  audit trail
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel

from brain.a2a.agent_card import AgentCardRegistry
from brain.a2a.models import A2AAgentCard

from .auto_builder import AutoBuildResult
from .models import AgentManifest, OwnershipSpec
from .registry import AgentRegistry
from .scaffolder import AgentScaffolder, ScaffoldResult
from .validation import AgentValidationError, validate_agent_registration
from .wizard import AgentBuilderWizard, WizardResult


class AgentBuilderAgent:
    """High-level controller that drives the /agent build wizard end-to-end."""

    def __init__(
        self,
        *,
        db_path: Path,
        agents_dir: Path,
        console: Console,
        event_log: Any | None = None,
    ) -> None:
        self.db_path = db_path
        self.agents_dir = agents_dir
        self.console = console
        self.event_log = event_log
        self._registry = AgentRegistry(db_path=db_path)
        self._card_registry = AgentCardRegistry(db_path=db_path)
        self._scaffolder = AgentScaffolder(agents_dir=agents_dir)

    # ------------------------------------------------------------------
    # Primary entry point
    # ------------------------------------------------------------------

    def build(self, *, force: bool = False) -> AgentManifest | None:
        """Run the full wizard → scaffold → register pipeline.

        Returns the created AgentManifest, or None if cancelled.
        """
        wizard = AgentBuilderWizard(console=self.console)
        result: WizardResult | None = wizard.run()
        if result is None:
            return None

        manifest, _ = self._build_from_wizard_result(result, force=force)
        return manifest

    def build_from_auto(
        self,
        auto_result: AutoBuildResult,
        *,
        force: bool = False,
    ) -> AgentManifest:
        """Run the scaffold → register pipeline from an AutoBuildResult.

        Args:
            auto_result: Result from AutoAgentBuilder.expand().
            force: If True, overwrite existing files.

        Returns:
            The created AgentManifest.
        """
        wizard_result = WizardResult(
            manifest=auto_result.manifest,
            prompt_pack=auto_result.prompt_pack,
            prompt_contents=auto_result.prompt_contents,
        )
        manifest, _ = self._build_from_wizard_result(wizard_result, force=force)
        return manifest

    # ------------------------------------------------------------------
    # Private pipeline helper
    # ------------------------------------------------------------------

    def _build_from_wizard_result(
        self,
        result: WizardResult,
        *,
        force: bool = False,
    ) -> tuple[AgentManifest, ScaffoldResult]:
        """Shared post-wizard pipeline: scaffold → register → A2A card → log → summary."""
        manifest = self._ensure_new_manifest_ownership(result.manifest)
        prompt_pack = result.prompt_pack
        validation = validate_agent_registration(
            manifest,
            prompt_pack,
            prompt_contents=result.prompt_contents,
            registry=self._registry,
        )
        if not validation.ok:
            self._print_validation_errors(validation.errors)
            raise AgentValidationError(validation)

        # 1. Write files to disk
        scaffold_result = self._scaffolder.scaffold(
            manifest,
            prompt_pack,
            result.prompt_contents,
            force=force,
        )

        # 2. Persist in registry
        self._registry.register_agent(manifest, prompt_pack)

        # 3. Sync to A2A agent card store
        card = A2AAgentCard.local(
            agent_id=manifest.id,
            name=manifest.name,
            version=manifest.version,
            description=manifest.description,
            endpoint=f"internal://a2a/{manifest.slug}",
            capability_labels=manifest.capabilities.intents + manifest.capabilities.tags,
            agent_urn=manifest.agent_urn,
            metadata={
                "identity": {
                    "localSlug": manifest.slug,
                },
            },
        )
        self._card_registry.upsert(card)

        # 4. Audit log
        self._log_created(manifest, scaffold_result)

        # 5. Print summary
        self._print_summary(manifest, scaffold_result)

        return manifest, scaffold_result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _ensure_new_manifest_ownership(manifest: AgentManifest) -> AgentManifest:
        if manifest.ownership is not None:
            return manifest
        owner_id = (manifest.author or "").strip() or "local-operator"
        return manifest.model_copy(
            update={
                "ownership": OwnershipSpec(
                    owner_id=owner_id,
                    created_by=owner_id,
                )
            }
        )

    def _log_created(
        self,
        manifest: AgentManifest,
        scaffold: ScaffoldResult,
    ) -> None:
        if self.event_log is None:
            return
        try:
            inputs = {
                "agent_id": manifest.id,
                "agent_urn": manifest.agent_urn,
                "agent_name": manifest.name,
                "slug": manifest.slug,
                "version": manifest.version,
                "intents": manifest.capabilities.intents,
                "tags": manifest.capabilities.tags,
                "files_written": [str(p) for p in scaffold.written_files],
            }
            self.event_log.log_event(
                event_type="agent_created",
                actor="agent_builder",
                inputs=inputs,
                outputs={"status": "registered"},
                status="completed",
                latency_ms=0,
                metadata={"agent_urn": manifest.agent_urn},
            )
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass

    def _print_summary(
        self,
        manifest: AgentManifest,
        scaffold: ScaffoldResult,
    ) -> None:
        console = self.console
        mcp_info = ", ".join(s.server_name for s in manifest.tools.mcp_servers) or "(none)"
        requires_mcp = bool(manifest.tools.mcp_servers)

        lines = [
            f"[bold green]Agent created:[/bold green] {manifest.name}",
            f"[dim]ID:[/dim]       {manifest.id}",
            f"[dim]Slug:[/dim]     {manifest.slug}",
            f"[dim]Version:[/dim]  {manifest.version}",
            f"[dim]Intents:[/dim]  {', '.join(manifest.capabilities.intents) or '(none)'}",
            f"[dim]Tags:[/dim]     {', '.join(manifest.capabilities.tags) or '(none)'}",
            f"[dim]MCP:[/dim]      {mcp_info}",
            "",
            f"[dim]Files written:[/dim] {len(scaffold.written_files)}",
            f"[dim]Agent dir:[/dim]   {scaffold.agent_dir}",
        ]
        if requires_mcp:
            lines.append(
                "\n[yellow]Note:[/yellow] This agent requires MCP servers. "
                "Run [bold]sb mcp list[/bold] to verify they are configured."
            )
        lines += [
            "",
            "[bold]To invoke:[/bold]",
            f"  sb chat → [bold]/agent run {manifest.slug}[/bold]",
            f"  or: [bold]/agent info {manifest.slug}[/bold] to inspect",
        ]
        console.print(
            Panel(
                "\n".join(lines),
                title="[bold cyan]Agent Builder[/bold cyan]",
                border_style="green",
            )
        )

    def _print_validation_errors(self, errors) -> None:  # noqa: ANN001
        lines = [f"[red]{issue.field}[/red] ({issue.code}): {issue.message}" for issue in errors]
        self.console.print(
            Panel(
                "\n".join(lines),
                title="[bold red]Agent validation failed[/bold red]",
                border_style="red",
            )
        )

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        console: Console,
        event_log: Any | None = None,
    ) -> "AgentBuilderAgent":
        agents_dir = Path(settings.paths.state_dir) / "agents"
        return cls(
            db_path=settings.paths.db_path,
            agents_dir=agents_dir,
            console=console,
            event_log=event_log,
        )

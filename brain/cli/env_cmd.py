"""``sb env`` — local environment episode commands."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from brain.config import get_settings
from brain.environments import (
    Action,
    CounterEnvironment,
    EnvironmentStore,
    EnvironmentTaskManifest,
    EpisodeRecord,
    StepRecord,
    WorkspaceEnvironment,
    export_episode,
    get_fixture_environment,
    list_fixture_specs,
    load_environment_manifest,
    replay_episode,
    replay_reset_options,
)
from brain.runtime import LocalSessionEnv


def _json(payload: dict) -> None:
    typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))


def _record_payload(record: EpisodeRecord) -> dict:
    return record.model_dump(mode="json", by_alias=True)


def _store() -> EnvironmentStore:
    settings = get_settings()
    return EnvironmentStore(Path(settings.paths.db_path))


def _new_environment(
    env_id: str,
    *,
    max_steps: int | None = None,
    workspace_root: Path | None = None,
    target_path: str = "answer.txt",
    expected_text: str = "ready\n",
):
    if env_id == "counter" and max_steps is not None:
        return CounterEnvironment(max_steps=max_steps)
    if env_id == "workspace":
        return WorkspaceEnvironment(
            env=LocalSessionEnv(workspace_root) if workspace_root is not None else None,
            target_path=target_path,
            expected_text=expected_text,
            max_steps=max_steps or 8,
        )
    return get_fixture_environment(env_id)


def register(env_app: typer.Typer) -> None:
    @env_app.command("list")
    def env_list(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List built-in local environment fixtures."""
        specs = [spec.model_dump(mode="json", by_alias=True) for spec in list_fixture_specs()]
        if json_out:
            _json({"environments": specs})
            return
        for spec in specs:
            typer.echo(f"{spec['env_id']}\t{spec['name']}\t{spec.get('description', '')}")

    @env_app.command("run")
    def env_run(
        env_id: str = typer.Argument("counter", help="Environment id to run"),
        start: int = typer.Option(0, "--start", help="Initial counter value"),
        target: int = typer.Option(3, "--target", help="Target counter value"),
        amount: int = typer.Option(1, "--amount", min=1, help="Increment amount per step"),
        max_steps: int | None = typer.Option(None, "--max-steps", min=1, help="Step budget"),
        target_path: str = typer.Option(
            "answer.txt", "--target-path", help="Workspace target file path"
        ),
        answer: str = typer.Option(
            "ready\n", "--answer", help="Workspace answer text to write and submit"
        ),
        workspace_root: Path | None = typer.Option(
            None, "--workspace-root", help="Optional local root for workspace env actions"
        ),
        task_file: Path | None = typer.Option(
            None,
            "--task-file",
            help="JSON/YAML environment task manifest. When set, manifest env_id wins.",
        ),
        no_store: bool = typer.Option(False, "--no-store", help="Do not persist the episode"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run a deterministic fixture episode and optionally persist it."""
        manifest: EnvironmentTaskManifest | None = None
        if task_file is not None:
            try:
                manifest = load_environment_manifest(task_file)
            except (FileNotFoundError, ValueError) as exc:
                typer.echo(str(exc), err=True)
                raise typer.Exit(1)
            env_id = manifest.env_id

        initial_options = _reset_options(
            env_id=env_id,
            start=start,
            target=target,
            target_path=target_path,
            answer=answer,
            manifest=manifest,
        )
        try:
            env = _new_environment(
                env_id,
                max_steps=max_steps,
                workspace_root=workspace_root,
                target_path=str(initial_options.get("target_path", target_path)),
                expected_text=str(initial_options.get("expected_text", answer)),
            )
            initial = env.reset(options=initial_options)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1)

        store = None if no_store else _store()
        task = manifest.task if manifest and manifest.task is not None else env.spec.default_task
        if task is not None:
            task = task.model_copy(
                update={
                    "initial_values": dict(initial_options),
                    "max_steps": max_steps or task.max_steps,
                }
            )
        metadata = {
            "source": "cli",
            "fixture": True,
            **(manifest.metadata if manifest else {}),
        }
        metadata["reset_options"] = dict(initial_options)
        if task_file is not None:
            metadata["task_file"] = str(task_file)
        episode = (
            store.start_episode(
                env_id=env.env_id,
                initial_observation=initial,
                task=task,
                metadata=metadata,
            )
            if store is not None
            else EpisodeRecord(
                env_id=env.env_id,
                episode_id=initial.state.episode_id,
                task=task,
                initial_observation=initial,
                final_state=initial.state,
                metadata=metadata,
            )
        )

        action_plan = (
            list(manifest.actions)
            if manifest and manifest.actions
            else _demo_actions(
                env_id,
                amount=amount,
                target_path=str(initial_options.get("target_path", target_path)),
                answer=str(initial_options.get("expected_text", answer)),
            )
        )
        steps: list[StepRecord] = []
        for action in action_plan:
            if env.done:
                break
            try:
                result = env.step(action)
            except ValueError as exc:
                typer.echo(str(exc), err=True)
                raise typer.Exit(1)
            step_record = (
                store.record_step(episode_id=str(episode.episode_id), action=action, result=result)
                if store is not None and episode.episode_id
                else StepRecord.from_result(action, result)
            )
            steps.append(step_record)
        if not env.done:
            typer.echo(f"Demo action plan did not finish environment: {env_id}", err=True)
            raise typer.Exit(1)

        final = (
            store.get_episode(str(episode.episode_id))
            if store is not None and episode.episode_id
            else episode.model_copy(
                update={
                    "status": "completed" if env.state().terminated else "truncated",
                    "steps": steps,
                    "final_state": env.state(),
                    "total_reward": steps[-1].reward.total if steps else 0.0,
                    "normalized_reward": steps[-1].reward.normalized if steps else 0.0,
                }
            )
        )
        if final is None:
            typer.echo("Episode was not persisted.", err=True)
            raise typer.Exit(1)

        if json_out:
            _json({"episode": _record_payload(final)})
            return

        typer.echo(
            f"{final.episode_id} {final.status} "
            f"steps={len(final.steps)} score={final.normalized_reward:.4f}"
        )

    @env_app.command("episodes")
    def env_episodes(
        env_id: str | None = typer.Option(None, "--env-id", help="Filter by environment id"),
        status: str | None = typer.Option(None, "--status", help="Filter by episode status"),
        limit: int = typer.Option(20, "--limit", min=1, help="Maximum rows to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List persisted environment episodes."""
        episodes = _store().list_episodes(env_id=env_id, status=status, limit=limit)
        payload = [_record_payload(episode) for episode in episodes]
        if json_out:
            _json({"episodes": payload})
            return
        for episode in episodes:
            typer.echo(
                f"{episode.episode_id} {episode.env_id} {episode.status} "
                f"score={episode.normalized_reward:.4f}"
            )

    @env_app.command("show")
    def env_show(
        episode_id: str = typer.Argument(..., help="Episode id to inspect"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one persisted environment episode with steps."""
        episode = _store().get_episode(episode_id)
        if episode is None:
            typer.echo(f"Unknown environment episode: {episode_id}", err=True)
            raise typer.Exit(1)
        if json_out:
            _json({"episode": _record_payload(episode)})
            return
        typer.echo(
            f"{episode.episode_id} {episode.env_id} {episode.status} "
            f"steps={len(episode.steps)} score={episode.normalized_reward:.4f}"
        )

    @env_app.command("replay")
    def env_replay(
        episode_id: str = typer.Argument(..., help="Persisted episode id to replay"),
        workspace_root: Path | None = typer.Option(
            None,
            "--workspace-root",
            help="Optional local root for replaying workspace env actions",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Replay a persisted episode into a fresh local environment."""
        episode = _store().get_episode(episode_id)
        if episode is None:
            typer.echo(f"Unknown environment episode: {episode_id}", err=True)
            raise typer.Exit(1)

        reset_options = replay_reset_options(episode)
        try:
            env = _new_environment(
                episode.env_id,
                max_steps=episode.task.max_steps if episode.task else None,
                workspace_root=workspace_root,
                target_path=str(reset_options.get("target_path", "answer.txt")),
                expected_text=str(reset_options.get("expected_text", "ready\n")),
            )
            replay = replay_episode(episode, env, reset_options=reset_options)
        except (RuntimeError, ValueError) as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1)

        payload = replay.model_dump(mode="json", by_alias=True)
        if json_out:
            _json({"replay": payload})
        else:
            typer.echo(
                f"{episode.episode_id} replay "
                f"matched={str(replay.matched).lower()} "
                f"steps={replay.steps_replayed} "
                f"score={replay.replay_normalized_reward:.4f}"
            )
            for mismatch in replay.mismatches[:10]:
                typer.echo(f"- {mismatch}", err=True)
        if not replay.matched:
            raise typer.Exit(2)

    @env_app.command("export")
    def env_export(
        episode_id: str = typer.Argument(..., help="Episode id to export"),
        export_format: str = typer.Option(
            "openenv-json",
            "--format",
            help="Export format: episode, steps-jsonl, or openenv-json",
        ),
        output: Path | None = typer.Option(None, "--output", "-o", help="Write export to a file"),
    ) -> None:
        """Export one persisted environment episode for replay or trainer ingestion."""
        if export_format not in {"episode", "steps-jsonl", "openenv-json"}:
            typer.echo(
                "Unsupported format. Use: episode, steps-jsonl, or openenv-json",
                err=True,
            )
            raise typer.Exit(1)
        episode = _store().get_episode(episode_id)
        if episode is None:
            typer.echo(f"Unknown environment episode: {episode_id}", err=True)
            raise typer.Exit(1)
        payload = export_episode(episode, format=export_format) + "\n"
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(payload, encoding="utf-8")
            typer.echo(str(output))
            return
        typer.echo(payload, nl=False)


def _demo_actions(
    env_id: str,
    *,
    amount: int,
    target_path: str,
    answer: str,
) -> list[Action]:
    if env_id == "counter":
        return [Action(type="increment", actor="cli", payload={"amount": amount})] * 100
    if env_id == "workspace":
        return [
            Action(
                type="write_file",
                actor="cli",
                payload={"path": target_path, "content": answer},
            ),
            Action(type="submit", actor="cli"),
        ]
    raise ValueError(f"unknown fixture environment: {env_id}")


def _reset_options(
    *,
    env_id: str,
    start: int,
    target: int,
    target_path: str,
    answer: str,
    manifest: EnvironmentTaskManifest | None,
) -> dict:
    if manifest is not None:
        options = dict(manifest.reset_options)
        if manifest.verifiers:
            options["verifiers"] = [
                verifier.model_dump(mode="json", by_alias=True) for verifier in manifest.verifiers
            ]
        return options
    if env_id == "counter":
        return {"start": start, "target": target}
    return {"target_path": target_path, "expected_text": answer}

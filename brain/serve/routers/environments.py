"""Environment control-plane routes."""

from __future__ import annotations

from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from brain.environments import (
    Action,
    BaseEnvironment,
    CounterEnvironment,
    EnvironmentStore,
    EpisodeRecord,
    WorkspaceEnvironment,
    get_fixture_environment,
    list_fixture_specs,
    replay_episode,
    replay_reset_options,
)
from brain.serve.auth import require_auth
from brain.serve.services import ServeServices


class EnvironmentEpisodeCreateRequest(BaseModel):
    options: dict[str, Any] = Field(default_factory=dict)
    max_steps: int | None = Field(default=None, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EnvironmentStepRequest(BaseModel):
    action: Action


_ACTIVE_LOCK = Lock()
_ACTIVE_ENVIRONMENTS: dict[str, BaseEnvironment] = {}


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter(prefix="/environments", tags=["environments"])

    def _store() -> EnvironmentStore:
        return EnvironmentStore(services.settings.paths.db_path)

    @router.get("")
    def list_environments(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {
            "environments": [
                spec.model_dump(mode="json", by_alias=True) for spec in list_fixture_specs()
            ]
        }

    @router.get("/episodes")
    def list_episodes(
        request: Request,
        env_id: str | None = Query(None),
        status: str | None = Query(None),
        limit: int = Query(50, ge=1, le=500),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {
            "episodes": [
                episode.model_dump(mode="json", by_alias=True)
                for episode in _store().list_episodes(
                    env_id=env_id,
                    status=status,
                    limit=limit,
                )
            ]
        }

    @router.post("/{env_id}/episodes")
    def create_episode(
        request: Request,
        env_id: str,
        body: EnvironmentEpisodeCreateRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        env = _new_environment(env_id, max_steps=body.max_steps, options=body.options)
        try:
            initial = env.reset(options=body.options)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        task = env.spec.default_task
        if task is not None:
            task = task.model_copy(
                update={
                    "initial_values": dict(body.options),
                    "max_steps": body.max_steps or task.max_steps,
                }
            )
        metadata = {"source": "serve", **body.metadata}
        metadata["reset_options"] = dict(body.options)
        episode = _store().start_episode(
            env_id=env.env_id,
            initial_observation=initial,
            task=task,
            metadata=metadata,
        )
        with _ACTIVE_LOCK:
            if episode.episode_id:
                _ACTIVE_ENVIRONMENTS[episode.episode_id] = env
        return {"episode": episode.model_dump(mode="json", by_alias=True)}

    @router.get("/{env_id}/episodes/{episode_id}")
    def get_episode(request: Request, env_id: str, episode_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        episode = _require_episode(_store(), episode_id=episode_id, env_id=env_id)
        return {"episode": episode.model_dump(mode="json", by_alias=True)}

    @router.get("/{env_id}/episodes/{episode_id}/state")
    def get_state(request: Request, env_id: str, episode_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        episode = _require_episode(_store(), episode_id=episode_id, env_id=env_id)
        with _ACTIVE_LOCK:
            env = _ACTIVE_ENVIRONMENTS.get(episode_id)
        state = env.state() if env is not None else episode.final_state
        if state is None:
            raise HTTPException(status_code=404, detail="Environment state not found.")
        return {"state": state.model_dump(mode="json", by_alias=True)}

    @router.post("/{env_id}/episodes/{episode_id}/replay")
    def replay_stored_episode(
        request: Request,
        env_id: str,
        episode_id: str,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        episode = _require_episode(_store(), episode_id=episode_id, env_id=env_id)
        reset_options = replay_reset_options(episode)
        env = _new_environment(
            env_id,
            max_steps=episode.task.max_steps if episode.task else None,
            options=reset_options,
        )
        try:
            replay = replay_episode(episode, env, reset_options=reset_options)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"replay": replay.model_dump(mode="json", by_alias=True)}

    @router.post("/{env_id}/episodes/{episode_id}/step")
    def step_episode(
        request: Request,
        env_id: str,
        episode_id: str,
        body: EnvironmentStepRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        _require_episode(_store(), episode_id=episode_id, env_id=env_id)
        with _ACTIVE_LOCK:
            env = _ACTIVE_ENVIRONMENTS.get(episode_id)
        if env is None:
            raise HTTPException(
                status_code=409,
                detail="Environment episode is not active in this process.",
            )
        if env.env_id != env_id:
            raise HTTPException(status_code=404, detail="Environment episode not found.")
        try:
            result = env.step(body.action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        step = _store().record_step(episode_id=episode_id, action=body.action, result=result)
        if result.done:
            with _ACTIVE_LOCK:
                _ACTIVE_ENVIRONMENTS.pop(episode_id, None)
        return {
            "step": step.model_dump(mode="json", by_alias=True),
            "result": result.model_dump(mode="json", by_alias=True),
        }

    return router


def _new_environment(
    env_id: str,
    *,
    max_steps: int | None,
    options: dict[str, Any],
) -> BaseEnvironment:
    if env_id == "counter":
        return CounterEnvironment(max_steps=max_steps or 5)
    if env_id == "workspace":
        return WorkspaceEnvironment(
            target_path=str(options.get("target_path", "answer.txt")),
            expected_text=str(options.get("expected_text", "ready\n")),
            max_steps=max_steps or 8,
        )
    try:
        return get_fixture_environment(env_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _require_episode(store: EnvironmentStore, *, episode_id: str, env_id: str) -> EpisodeRecord:
    episode = store.get_episode(episode_id)
    if episode is None or episode.env_id != env_id:
        raise HTTPException(status_code=404, detail="Environment episode not found.")
    return episode


__all__ = ["build_router"]

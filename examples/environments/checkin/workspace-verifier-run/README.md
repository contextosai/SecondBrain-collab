# Workspace Verifier Run Check-In

This folder captures one complete `workspace` environment episode so
collaborators can inspect the shape of a real run without rerunning the CLI.

## What Ran

```bash
SB_STATE_DIR=/private/tmp/sb-env-checkin-20260513 \
  .venv/bin/python -m brain.cli env run \
  --task-file examples/environments/checkin/workspace-verifier-run/task.yaml \
  --json
```

The run used the in-memory workspace environment, wrote `answer.txt`, and then
submitted the episode against four declarative verifiers:

- `file_exists`
- `file_equals`
- `file_contains`
- `file_matches_regex`

Result:

- Episode id: `workspace-eefc71800f2e`
- Status: `completed`
- Steps: `2`
- Total reward: `4.0`
- Normalized reward: `1.0`
- Replay matched: `true`

## Files

- `task.yaml` is the manifest that generated the run.
- `episode.json` is the native persisted `EpisodeRecord`.
- `openenv-rollout.json` is the OpenEnv-shaped rollout export.
- `steps.jsonl` is one trainer-friendly transition per environment step.
  `status` and `step_status` describe that row's step state;
  `episode_status` preserves the final episode state.
- `replay-result.json` is the result of replaying the stored actions into a
  fresh environment instance.

## Reproduce

```bash
SB_STATE_DIR=/private/tmp/sb-env-checkin-20260513 \
  .venv/bin/python -m brain.cli env run \
  --task-file examples/environments/checkin/workspace-verifier-run/task.yaml \
  --json

SB_STATE_DIR=/private/tmp/sb-env-checkin-20260513 \
  .venv/bin/python -m brain.cli env export <episode_id> \
  --format episode \
  --output examples/environments/checkin/workspace-verifier-run/episode.json

SB_STATE_DIR=/private/tmp/sb-env-checkin-20260513 \
  .venv/bin/python -m brain.cli env export <episode_id> \
  --format openenv-json \
  --output examples/environments/checkin/workspace-verifier-run/openenv-rollout.json

SB_STATE_DIR=/private/tmp/sb-env-checkin-20260513 \
  .venv/bin/python -m brain.cli env export <episode_id> \
  --format steps-jsonl \
  --output examples/environments/checkin/workspace-verifier-run/steps.jsonl

SB_STATE_DIR=/private/tmp/sb-env-checkin-20260513 \
  .venv/bin/python -m brain.cli env replay <episode_id> \
  --json > examples/environments/checkin/workspace-verifier-run/replay-result.json
```

# SecondBrain SDK — 60-Minute Integration Guide

> This guide is for SDK and HTTP integration work. If you are contributing to the repo itself, start with the contributor quickstart and the repo-level `CONTRIBUTING.md`.

This guide walks through integrating the SecondBrain SDK into a local Python project from scratch.

## Prerequisites

- Python 3.11+
- SecondBrain repo cloned at `~/code/SecondBrain`
- At least one markdown file in `vault/`

## Step 1 — Install (5 min)

```bash
cd ~/code/SecondBrain
pip install -e .
```

If you are contributing inside this repository rather than integrating the SDK into another project, install `pip install -e ".[dev]"` instead.

Verify:

```bash
python -c "from brain.sdk import SecondBrain, __version__; print(__version__)"
```

## Step 2 — Configure (5 min)

Set env vars (or use `~/.config/secondbrain/config.yaml`):

```bash
export SB_VAULT_DIR=~/notes          # directory with your markdown files
export SB_STATE_DIR=~/.secondbrain   # where SQLite DB + Chroma live
```

Run the health check:

```bash
sb doctor
```

Expected output:
```
[OK]   Python version  3.12.x
[OK]   Vault directory  ~/notes (42 files)
[OK]   SDK importable
[OK]   Version consistency
[OK]   Snapshot schema contract  …/contracts/snapshot/v1/snapshot.schema.json
```

## Step 3 — Ingest Your Vault (10 min)

```bash
sb ingest ~/notes
```

## Step 4 — Your First Snapshot (5 min)

```python
from brain.sdk import SecondBrain

sb = SecondBrain.local()
snap = sb.snapshot()
print(snap.meta.schema_version)        # "v1"
print(len(snap.payload.recent_events.events))  # N recent events
```

## Step 5 — Ask a Question (5 min)

```python
answer = sb.ask("What are my open decisions?", top_k=5)
print(answer)
```

## Step 6 — Validate and Persist a Snapshot (10 min)

```python
errors = sb.schema.validate(snap)
assert errors == [], errors

# Save to file
with open("snapshot.json", "w") as f:
    f.write(snap.to_json())

# Load back
from brain.sdk import Snapshot
restored = Snapshot.from_json(open("snapshot.json").read())
assert restored.meta.snapshot_id == snap.meta.snapshot_id
```

## Step 7 — HTTP Mode (10 min)

Start the daemon in one terminal:

```bash
sb serve --port 8000
```

Connect from your code:

```python
from brain.sdk import SecondBrain

sb = SecondBrain.connect("http://localhost:8000")
snap = sb.snapshot(include="light")
```

Or use the raw HTTP endpoint directly:

```bash
curl -s -X POST http://localhost:8000/snapshot \
  -H "Content-Type: application/json" \
  -d '{"preset": "light"}' | python -m json.tool
```

## Step 8 — Subscribe to Schema Changes (5 min)

Pin your consumer to a specific schema version:

```python
snap = sb.snapshot(schema_version="v1")

# Upcast an old archived snapshot to latest:
old_json = open("archive/2025-snap.json").read()
new_dict = sb.schema.upcast(old_json, to_version="latest")
```

## Troubleshooting

| Problem | Fix |
|---|---|
| `SBNotInitializedError: Database not found` | Run `sb ingest vault/` first |
| `SBConnectionError: Cannot reach daemon` | Run `sb serve --port 8000` |
| `SBVersionError: schema_version not supported` | Check `sb.schema.supported()` |
| Empty snapshot sections | Some stores need data — `sb ingest` to populate vault |

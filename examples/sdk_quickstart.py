#!/usr/bin/env python
"""
SecondBrain SDK — quickstart.

Run:
    python examples/sdk_quickstart.py

Prerequisites:
    sb ingest vault/      (index your vault first)
    pip install -e .      (install the package)

Set SB_TRACE=1 to see SDK debug logs.
"""

from __future__ import annotations

from brain.sdk import SecondBrain, __version__

print(f"SecondBrain SDK v{__version__}")

sb = SecondBrain.local()  # auto-detects vault + DB from config / env
snap = sb.snapshot(include="default")  # returns Snapshot with memory, events, context
print(snap.to_json())

# Validate against schema contract:
errors = sb.schema.validate(snap)
if errors:
    print("Validation errors:", errors)
else:
    print(
        f"\n[ok] schema v{snap.meta.schema_version} valid "
        f"(snapshot_id: {snap.meta.snapshot_id[:16]}...)"
    )

# Optional: simple hybrid-retrieval Q&A
# answer = sb.ask("What are my open decisions?")
# print(answer)

# Optional: grounded multi-step reasoning
# traj = sb.grounded_answer("What are the open decisions about the API?")
# print(traj.final_answer)
# print(f"{traj.search_count()} retrieval steps, {len(traj.citations)} citations")

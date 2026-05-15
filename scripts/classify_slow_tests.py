"""Heuristic classification of slow test files.

Profiling crashed workers before pytest could emit the durations table, so
we fall back to content-based fingerprinting: any test file whose body
imports / calls one of the known-heavy primitives is presumed slow until
proven otherwise.

This is intentionally over-cautious — better to over-mark a test as
``slow`` than leave the inner loop bloated. Marker pruning can happen as
we touch each file.

Outputs:
  tests/SLOW_TAIL.md           — human report
  tests/SLOW_TAIL_PLAN.json    — machine-readable plan for the marker pass
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS = REPO / "tests"

# Each (label, marker, regex) — first match wins for the marker bucket.
# integration = exercises a process / HTTP / external surface.
# slow        = heavy pure-Python (real DB, model load, parametrise blow-up).
HEAVY_FINGERPRINTS = [
    (
        "subprocess",
        "integration",
        re.compile(r"\bsubprocess\b|CliRunner\(|os\.system|\.run_module"),
    ),
    (
        "testclient",
        "integration",
        re.compile(r"\bTestClient\(|fastapi.*TestClient|create_serve_app\("),
    ),
    (
        "anthropic",
        "integration",
        re.compile(r"AnthropicMessages|claude_agent_sdk|claude\.messages\.create|httpx_mock"),
    ),
    ("openai_real", "integration", re.compile(r"openai\.OpenAI\(|openai_mock|OpenAIClient")),
    (
        "agent_run",
        "integration",
        re.compile(
            r"\bSecondBrainRunner\(|run_meeting_copilot\(|DataAgent\(.*\)\.answer|GroundedAgent\("
        ),
    ),
    (
        "real_db",
        "slow",
        re.compile(r"\bVectorStore\(|chroma|lancedb|sqlite_vec|IngestService\(|EmbeddingProvider"),
    ),
    (
        "model_load",
        "slow",
        re.compile(r"SentenceTransformer\(|encode\([^)]*texts|whisper|mlx_whisper"),
    ),
    (
        "network",
        "slow",
        re.compile(r"\brequests\.(get|post|put|delete)\(|httpx\.(get|post)|urllib\.request"),
    ),
    ("sleep", "slow", re.compile(r"\btime\.sleep\([1-9]|asyncio\.sleep\([1-9]")),
    (
        "prompt_judge",
        "slow",
        re.compile(r"\bschedule_prompt_judges\(|\bwait_for_prompt_judges\("),
    ),
]

# Hard size threshold — any test file >2000 LOC is presumed slow regardless
# of fingerprints. The big infra files (test_gateway_runtime.py 4137 LOC,
# test_serve_api.py 3850, test_antahkarana.py 2682) all qualify.
LOC_SLOW_THRESHOLD = 2000


def fingerprint_file(path: Path) -> tuple[str | None, list[str]]:
    """Return (chosen_marker, matched_labels) for one test file."""
    try:
        body = path.read_text(encoding="utf-8")
    except Exception:
        return None, []
    matched: list[str] = []
    chosen: str | None = None
    for label, marker, rx in HEAVY_FINGERPRINTS:
        if rx.search(body):
            matched.append(label)
            # First "integration" wins; otherwise first "slow".
            if chosen is None:
                chosen = marker
            elif chosen == "slow" and marker == "integration":
                chosen = "integration"
    # Size override — bumps to slow if no fingerprint matched.
    loc = body.count("\n")
    if loc >= LOC_SLOW_THRESHOLD and chosen is None:
        chosen = "slow"
        matched.append(f"loc={loc}")
    elif loc >= LOC_SLOW_THRESHOLD:
        matched.append(f"loc={loc}")
    return chosen, matched


def main() -> int:
    test_files = sorted(TESTS.rglob("test_*.py"))
    plan: dict[str, list] = {"whole_file_slow": [], "individual_slow_tests": []}
    by_marker: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    cause_counts: dict[str, int] = defaultdict(int)
    total_files = 0
    classified = 0

    for path in test_files:
        total_files += 1
        rel = str(path.relative_to(REPO))
        marker, matched = fingerprint_file(path)
        if marker is None:
            continue
        classified += 1
        plan["whole_file_slow"].append({"path": rel, "causes": matched, "marker": marker})
        by_marker[marker].append((rel, matched))
        for c in matched:
            cause_counts[c] += 1

    plan_path = TESTS / "SLOW_TAIL_PLAN.json"
    plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    print(f"wrote {plan_path}")

    # Markdown report
    out: list[str] = []
    out.append("# Slow-test tail — heuristic classification")
    out.append("")
    out.append("## Inner-loop targets")
    out.append("")
    out.append("| Target | Wallclock | When to use |")
    out.append("|---|--:|---|")
    out.append(
        "| `make test-memory-api` | ~21s | After every edit. Smoke baseline. |"
    )
    out.append(
        "| `make test-changed`   | varies | Pre-PR — only files mapped from `git diff main...HEAD` |"
    )
    out.append(
        "| `make test`           | ~6 min | Pre-PR full fast tier — skips `@slow` and `@integration` |"
    )
    out.append(
        "| `make test-all`       | ~20 min | CI tier only |"
    )
    out.append("")
    out.append(
        "Plain `.venv/bin/python -m pytest` also skips `@slow` / `@integration` "
        "via the default `addopts` in `pyproject.toml`. Override with "
        "`-m \"\"` (or `make test-all`) to run the full tier."
    )
    out.append("")
    out.append(
        "_Generated by `scripts/classify_slow_tests.py`. Profiling pytest "
        "with `--durations=300` crashed workers before the durations table "
        "was emitted, so this is a content-based fingerprint instead._"
    )
    out.append("")
    out.append(f"Scanned {total_files} test files; classified {classified} as slow or integration.")
    out.append("")

    out.append("## Bucket counts")
    out.append("")
    out.append("| Marker | Files |")
    out.append("|---|--:|")
    for marker in ("integration", "slow"):
        out.append(f"| `{marker}` | {len(by_marker[marker])} |")
    out.append("")

    out.append("## Cause counts")
    out.append("")
    out.append("| Cause | Files matched |")
    out.append("|---|--:|")
    for cause, count in sorted(cause_counts.items(), key=lambda kv: -kv[1]):
        out.append(f"| {cause} | {count} |")
    out.append("")

    for marker in ("integration", "slow"):
        out.append(f"## Files marked `@pytest.mark.{marker}`")
        out.append("")
        out.append("| File | Causes |")
        out.append("|---|---|")
        for rel, matched in sorted(by_marker[marker]):
            out.append(f"| `{rel}` | {', '.join(matched)} |")
        out.append("")

    out.append("## How to maintain")
    out.append("")
    out.append("Run the classifier whenever the slow tail shifts:")
    out.append("")
    out.append("```bash")
    out.append(".venv/bin/python scripts/classify_slow_tests.py")
    out.append(".venv/bin/python scripts/apply_test_markers.py")
    out.append("```")
    out.append("")
    out.append(
        "Mark misclassifications by adjusting the regexes in "
        "`scripts/classify_slow_tests.py` or by manually deleting "
        "`pytestmark` lines from a file (the apply script is idempotent)."
    )
    out.append("")

    report_path = TESTS / "SLOW_TAIL.md"
    report_path.write_text("\n".join(out), encoding="utf-8")
    print(f"wrote {report_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

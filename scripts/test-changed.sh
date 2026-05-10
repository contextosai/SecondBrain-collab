#!/usr/bin/env bash
# scripts/test-changed.sh — run only the tests likely affected by the current diff.
#
# Heuristics:
#   * Changed test files run as-is.
#   * Changed brain/<pkg>/<mod>.py maps to tests/<pkg>/test_*.py and
#     tests/test_<mod>.py wherever they exist.
#   * Falls back to a no-op when nothing matches.
#
# Usage:
#   scripts/test-changed.sh                # diff against main
#   scripts/test-changed.sh origin/main    # diff against another base
#   scripts/test-changed.sh HEAD~3         # last 3 commits

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$REPO_ROOT"

BASE="${1:-main}"

# Use three-dot syntax when comparing to a branch (covers merge commits);
# fall back to two-dot when the base is a commit reference.
if git rev-parse --verify --quiet "${BASE}" >/dev/null; then
  if git show-ref --verify --quiet "refs/heads/${BASE}" || git show-ref --verify --quiet "refs/remotes/${BASE}"; then
    DIFF_RANGE="${BASE}...HEAD"
  else
    DIFF_RANGE="${BASE}"
  fi
else
  echo "Unknown ref: ${BASE}" >&2
  exit 1
fi

# Include working-tree changes too — uncommitted edits shouldn't surprise you.
# Bash 3 (macOS default) lacks `mapfile`; use a temp file + while-read loop.
changed_list=$(mktemp)
trap 'rm -f "$changed_list"' EXIT
{
  git diff --name-only "$DIFF_RANGE"
  git diff --name-only           # unstaged
  git diff --name-only --cached  # staged
} | sort -u > "$changed_list"

# Bash 3 also lacks associative arrays — use a tmp file as a set.
picked_list=$(mktemp)
trap 'rm -f "$changed_list" "$picked_list"' EXIT

while IFS= read -r f; do
  [[ -z "$f" ]] && continue
  case "$f" in
    tests/*.py|tests/*/*.py|tests/*/*/*.py)
      echo "$f" >> "$picked_list"
      ;;
    brain/*.py)
      base="$(basename "$f" .py)"
      for c in "tests/test_${base}.py" tests/test_${base}_*.py; do
        [[ -f "$c" ]] && echo "$c" >> "$picked_list"
      done
      ;;
    brain/*/*.py|brain/*/*/*.py)
      base="$(basename "$f" .py)"
      pkg="$(dirname "$f" | sed 's|^brain/||')"
      for c in "tests/${pkg}/test_${base}.py" tests/${pkg}/test_${base}_*.py; do
        [[ -f "$c" ]] && echo "$c" >> "$picked_list"
      done
      if [[ -d "tests/${pkg}" ]]; then
        find "tests/${pkg}" -maxdepth 1 -name "test_*.py" >> "$picked_list" 2>/dev/null || true
      fi
      [[ -f "tests/test_${base}.py" ]] && echo "tests/test_${base}.py" >> "$picked_list"
      ;;
  esac
done < "$changed_list"

# Dedupe
sort -u "$picked_list" -o "$picked_list"

if [[ ! -s "$picked_list" ]]; then
  echo "No test files mapped from the current diff (base=${BASE})."
  exit 0
fi

count=$(wc -l < "$picked_list" | tr -d ' ')
echo "Running ${count} test file(s) mapped from diff against ${BASE}:"
sed 's/^/  /' "$picked_list"
echo

# Bash 3-safe: read into a positional array via while-loop.
files_str=$(tr '\n' ' ' < "$picked_list")
exec .venv/bin/python -m pytest --override-ini="addopts=-q --tb=short -n auto --timeout=60 --timeout-method=thread" $files_str

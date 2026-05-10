#!/bin/bash
# SecondBrain status line for Claude Code.
# Outputs a compact status string showing vault health at a glance.
# Configured via settings.json: { "statusLine": { "command": "..." } }

REPO_DIR="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
VAULT_DIR="${REPO_DIR}/vault"

# Count vault markdown files
if [ -d "$VAULT_DIR" ]; then
  VAULT_COUNT=$(find "$VAULT_DIR" -name "*.md" 2>/dev/null | wc -l | tr -d ' ')
else
  VAULT_COUNT="?"
fi

# Count open loops (fast grep, no sb startup overhead)
if [ -d "$VAULT_DIR" ]; then
  LOOPS=$(grep -r "TODO:\|OPENLOOP:" "$VAULT_DIR" --include="*.md" -l 2>/dev/null | wc -l | tr -d ' ')
else
  LOOPS="?"
fi

# Git branch
BRANCH=$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "?")

# Format: vault:N  loops:N  branch
echo "sb vault:${VAULT_COUNT}  loops:${LOOPS}  ${BRANCH}"

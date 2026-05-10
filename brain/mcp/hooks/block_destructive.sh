#!/bin/bash
# PreToolUse hook: block destructive shell commands per SecondBrain policy.
# Exit 2 causes Claude Code to block the tool call; stderr is shown to Claude.
echo "Blocked by SecondBrain policy: destructive file removal is not allowed." >&2
exit 2

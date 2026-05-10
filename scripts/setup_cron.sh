#!/usr/bin/env bash
# Setup daily context index cron job for SecondBrain.
#
# Usage:
#   bash scripts/setup_cron.sh           # Install daily at 2:30 AM
#   bash scripts/setup_cron.sh --remove  # Remove the cron entry
#   bash scripts/setup_cron.sh --dry-run # Print what would be added
#
# Alternatively: copy com.secondbrain.context-index.plist to ~/Library/LaunchAgents/
# and run: launchctl load ~/Library/LaunchAgents/com.secondbrain.context-index.plist

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_DIR}/.venv/bin/python"
CRON_TAG="# SecondBrain context-index"
CRON_JOB="30 2 * * * cd '${REPO_DIR}' && '${PYTHON}' -m brain.cli context index >> '${REPO_DIR}/logs/context_index.log' 2>&1  ${CRON_TAG}"

DRY_RUN=false
REMOVE=false

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=true ;;
        --remove)  REMOVE=true ;;
    esac
done

mkdir -p "${REPO_DIR}/logs"

if $REMOVE; then
    echo "Removing SecondBrain cron entries..."
    (crontab -l 2>/dev/null | grep -v "${CRON_TAG}") | crontab -
    echo "Done. Run 'crontab -l' to verify."
    exit 0
fi

if $DRY_RUN; then
    echo "Would add cron entry:"
    echo "  ${CRON_JOB}"
    exit 0
fi

# Add if not already present
if crontab -l 2>/dev/null | grep -q "${CRON_TAG}"; then
    echo "Cron entry already exists. Run with --remove first to update."
    crontab -l | grep "${CRON_TAG}"
    exit 0
fi

(crontab -l 2>/dev/null; echo "${CRON_JOB}") | crontab -
echo "Cron entry added: daily at 02:30 AM"
echo "Logs: ${REPO_DIR}/logs/context_index.log"
echo ""
echo "Manual trigger: cd '${REPO_DIR}' && python -m brain.cli context index"
echo "macOS alternative: see scripts/com.secondbrain.context-index.plist"

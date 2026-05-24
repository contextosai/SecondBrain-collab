#!/usr/bin/env bash
# SecondBrain dream cron wrapper.
#
# Runs a 7-day-lookback dream cycle and appends JSON results to logs/dream.log.
# Intended for crontab or launchd. Safe to run while sessions are active —
# the dreamer composes over MemoryStore without mutating live transcripts.
#
# Example crontab line (daily at 03:00 local time):
#   0 3 * * * /opt/SecondBrain/scripts/sb-dream-cron.sh
#
# Override the lookback (first arg) and/or pass free-text steering
# instructions (second arg, quoted):
#   sb-dream-cron.sh 30
#   sb-dream-cron.sh 7 "Focus on coding-style preferences; ignore one-off debugging notes."

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LOG_DIR="${REPO_ROOT}/logs"
LOG_FILE="${LOG_DIR}/dream.log"
SB="${REPO_ROOT}/.venv/bin/sb"
LOOKBACK="${1:-7}"
INSTRUCTIONS="${2:-}"

mkdir -p "${LOG_DIR}"

if [[ ! -x "${SB}" ]]; then
  echo "{\"error\": \"sb not found at ${SB}\", \"timestamp\": \"$(date -u +%FT%TZ)\"}" >> "${LOG_FILE}"
  exit 1
fi

dream_args=(brain dream --lookback-days "${LOOKBACK}" --json)
if [[ -n "${INSTRUCTIONS}" ]]; then
  dream_args+=(--instructions "${INSTRUCTIONS}")
fi

{
  echo "--- $(date -u +%FT%TZ) lookback=${LOOKBACK} instructions=${INSTRUCTIONS:-<none>} ---"
  "${SB}" "${dream_args[@]}" || \
    echo "{\"error\": \"dream cycle failed\", \"exit\": $?}"
} >> "${LOG_FILE}" 2>&1

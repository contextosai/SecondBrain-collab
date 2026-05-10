#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SB="${ROOT_DIR}/scripts/sb"
FIXTURES_DIR="${ROOT_DIR}/.e2e/fixtures"

log() {
  printf '[e2e] %s\n' "$*"
}

fail() {
  printf '[e2e][FAIL] %s\n' "$*" >&2
  exit 1
}

require_contains() {
  local file="$1"
  local pattern="$2"
  if ! rg -q -- "$pattern" "$file"; then
    printf '[e2e][FAIL] expected pattern not found: %s\n' "$pattern" >&2
    printf '[e2e][FAIL] in file: %s\n' "$file" >&2
    exit 1
  fi
}

if [[ ! -x "${ROOT_DIR}/.venv/bin/python" ]]; then
  fail "Missing virtualenv python at ${ROOT_DIR}/.venv/bin/python"
fi

"${ROOT_DIR}/.venv/bin/python" -c "import brain, typer, rich" >/dev/null

TMP_ROOT="${SB_E2E_TMPDIR:-$(mktemp -d "${TMPDIR:-/tmp}/secondbrain-e2e.XXXXXX")}" 
KEEP_TMP="${SB_E2E_KEEP_TMP:-0}"
if [[ "${KEEP_TMP}" != "1" ]]; then
  trap 'rm -rf "${TMP_ROOT}"' EXIT
fi

export HOME="${TMP_ROOT}/home"
export SB_STATE_DIR="${TMP_ROOT}/state"
export SB_VAULT_DIR="${TMP_ROOT}/vault"
export SB_CONFIG="${TMP_ROOT}/config.yaml"
export SB_KEYS_ENV_FILE="${TMP_ROOT}/keys.env"
mkdir -p "${HOME}" "${SB_STATE_DIR}" "${SB_VAULT_DIR}"

cp "${FIXTURES_DIR}/meeting_transcript.md" "${SB_VAULT_DIR}/"
cp "${FIXTURES_DIR}/travel_prefs.md" "${SB_VAULT_DIR}/"
cp "${FIXTURES_DIR}/product_brief.md" "${SB_VAULT_DIR}/"

log "workspace isolated under ${TMP_ROOT}"

log "CLI shape smoke"
"${SB}" --help >"${TMP_ROOT}/help.txt"
if "${SB}" --version >"${TMP_ROOT}/version.txt" 2>/dev/null; then
  log "version command available"
else
  log "version command not supported; continuing"
fi

log "ingest fixtures"
"${SB}" ingest "${SB_VAULT_DIR}/meeting_transcript.md" >"${TMP_ROOT}/ingest_meeting.txt"
"${SB}" ingest "${SB_VAULT_DIR}/travel_prefs.md" >"${TMP_ROOT}/ingest_travel.txt"
"${SB}" ingest "${SB_VAULT_DIR}/product_brief.md" >"${TMP_ROOT}/ingest_product.txt"

log "query deadlines via CLI"
"${SB}" ask "List explicit deadline dates from the meeting transcript." >"${TMP_ROOT}/ask_deadline.txt"
require_contains "${TMP_ROOT}/ask_deadline.txt" "2026-03-15|2026-03-20"

log "extract structured meeting decisions with local engine"
"${SB}" decisions meeting "${SB_VAULT_DIR}/meeting_transcript.md" \
  --engine local \
  --meeting-date 2026-02-14 \
  >"${TMP_ROOT}/decisions_meeting.txt"
require_contains "${TMP_ROOT}/decisions_meeting.txt" "Extracted:"
require_contains "${TMP_ROOT}/decisions_meeting.txt" "[0-9]+ decisions, 2 actions, 2 open questions"

DECISION_ARTIFACT="$(ls -1t "${SB_VAULT_DIR}"/03_decisions/meeting_*.md 2>/dev/null | head -n1 || true)"
if [[ -z "${DECISION_ARTIFACT}" || ! -f "${DECISION_ARTIFACT}" ]]; then
  fail "Could not resolve decision artifact path from decisions meeting output"
fi

log "build Decision Catalog JSON record from extracted artifact"
DECISION_JSON="${SB_VAULT_DIR}/03_decisions/decision_catalog_record.json"
"${ROOT_DIR}/.venv/bin/python" - <<'PY' "${DECISION_ARTIFACT}" "${DECISION_JSON}"
from __future__ import annotations
import json
import re
import sys
from pathlib import Path

artifact = Path(sys.argv[1])
out = Path(sys.argv[2])
text = artifact.read_text(encoding="utf-8")

m = re.search(r"\*\*DECISION \[(?P<date>\d{4}-\d{2}-\d{2})\]\*\*: (?P<decision>.+)", text)
if not m:
    raise SystemExit("No decision line found")

owner_match = re.search(r"^owner:\s*(.+)$", text, re.MULTILINE)
owner = owner_match.group(1).strip() if owner_match else "unassigned"

record = {
    "id": "dec_demo_001",
    "title": "Onboarding v2 rollout decision",
    "context": "Weekly Product & Ops Sync",
    "decision": m.group("decision").strip(),
    "alternatives": ["big-bang rollout", "feature-flag internal-only"],
    "owner": owner,
    "date": m.group("date"),
    "impact": "Reduced rollout risk and faster issue detection",
}
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(record, indent=2), encoding="utf-8")
PY
require_contains "${DECISION_JSON}" '"owner":'
require_contains "${DECISION_JSON}" '"date": "2026-02-14"'

log "chat REPL smoke (non-interactive, local provider)"
SESSION_ONE="e2e_magic_1"
cat <<'EOF_CHAT' | "${SB}" chat --provider local --model local-echo --web off --session "${SESSION_ONE}" >"${TMP_ROOT}/chat_1.txt"
From the meeting transcript, list Decisions (with owner + deadline). Output JSON with keys: decisions[].
/pack
Create a Decision Catalog record JSON (id, title, context, decision, alternatives, owner, date, impact).
/pack
Given my travel_prefs doc, propose a 2-day plan with veg-friendly food suggestions.
/pack
What were the deadlines mentioned earlier?
/pack
/exit
EOF_CHAT

require_contains "${TMP_ROOT}/chat_1.txt" "Local provider mode is active"
require_contains "${TMP_ROOT}/chat_1.txt" "2026-03-15|2026-03-20"
require_contains "${TMP_ROOT}/chat_1.txt" "Rahul|Ava"
require_contains "${TMP_ROOT}/chat_1.txt" "vegetarian"

log "export/import session + resume"
"${SB}" chat --export "${TMP_ROOT}/session.jsonl" --session "${SESSION_ONE}" >"${TMP_ROOT}/export.txt"
"${SB}" chat --import "${TMP_ROOT}/session.jsonl" --session e2e_magic_2 >"${TMP_ROOT}/import.txt"

cat <<'EOF_RESUME' | "${SB}" chat --provider local --model local-echo --web off --session e2e_magic_2 >"${TMP_ROOT}/chat_2.txt"
/status
Summarize the decisions we discussed previously.
/pack
/exit
EOF_RESUME

require_contains "${TMP_ROOT}/chat_2.txt" "Resumed with"
require_contains "${TMP_ROOT}/chat_2.txt" "2026-03-15|2026-03-20"

log "run synthetic conversation simulations"
"${SB}" simulate conversations run general_chat --pack smoke --surface both --json >"${TMP_ROOT}/simulate_general_chat.json"
require_contains "${TMP_ROOT}/simulate_general_chat.json" '"suite_name": "general_chat"'
require_contains "${TMP_ROOT}/simulate_general_chat.json" '"surface": "chat"'
require_contains "${TMP_ROOT}/simulate_general_chat.json" '"surface": "autotune"'
if [[ ! -f "${TMP_ROOT}/out/simulations/general_chat/reports/latest.json" ]]; then
  fail "Missing synthetic simulation report at ${TMP_ROOT}/out/simulations/general_chat/reports/latest.json"
fi

log "e2e smoke passed"
log "tmp root: ${TMP_ROOT}"

#!/usr/bin/env bash
# Demo script for the marketer agent.
# Usage: scripts/demo_marketer.sh

set -euo pipefail

SB="${SB:-sb}"

echo "============================================================"
echo " sb marketer — Demo Script"
echo "============================================================"
echo ""

echo "--- Demo 1/3: Price Drop Alert ---"
$SB marketer plan \
  "Alert users who searched BOM-DEL in the last 7 days about a 20% price drop on flights. Send push immediately, then email after 1h." \
  --dry-run

echo ""
echo "--- Demo 2/3: Experiences Add-On ---"
$SB marketer plan \
  "Upsell experiences add-on to users who booked a hotel in the last 2 weeks. Show in-app banner immediately, then push after 24h. KPI: attach rate." \
  --dry-run

echo ""
echo "--- Demo 3/3: Payment Rescue ---"
$SB marketer plan \
  "Recover users who abandoned payment checkout in the last 2 hours. Push immediately, email after 1h. Exclude already-converted users." \
  --dry-run

echo ""
echo "--- Evaluation ---"
$SB marketer eval \
  "Price drop alert for BOM-DEL flights searchers." \
  --simulate

echo ""
echo "============================================================"
echo " Done. See .secondbrain/runs/marketer/ for outputs."
echo "============================================================"

#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT_PATH="$ROOT_DIR/mac/SecondBrainMac/SecondBrainMac.xcodeproj"
SCHEME="SecondBrainMac"
DERIVED_DATA_PATH="${SB_MAC_DERIVED_DATA_PATH:-/tmp/SecondBrainMacDerivedData}"
BUILD_HOME="${SB_MAC_BUILD_HOME:-$HOME}"
XCODE_FILTER="$ROOT_DIR/scripts/ui/filter_xcode_output.py"

if ! command -v xcodebuild >/dev/null 2>&1; then
  echo "xcodebuild is required. Install Xcode and Command Line Tools."
  exit 1
fi

echo "Building $SCHEME from $PROJECT_PATH"
echo "Using derived data: $DERIVED_DATA_PATH"
set +e
HOME="$BUILD_HOME" xcodebuild \
  -project "$PROJECT_PATH" \
  -scheme "$SCHEME" \
  -configuration Debug \
  -derivedDataPath "$DERIVED_DATA_PATH" \
  build 2>&1 | python3 "$XCODE_FILTER"
status=${PIPESTATUS[0]}
set -e
exit "$status"

# SecondBrain for Mac — Dev Setup

## Prerequisites
- macOS with Xcode installed (Xcode 15+ recommended)
- Command Line Tools (`xcode-select --install`)
- Node.js 20+ for the browser command-center UI under `serve-ui/`

## Project Location
- Xcode project: `mac/SecondBrainMac/SecondBrainMac.xcodeproj`
- App target: `SecondBrainMac`
- Test target: `SecondBrainMacTests`
- Browser command center source: `serve-ui/`
- Browser build output served by `sb serve`: `brain/serve/static/`

## Browser Command Center
Install and run the local browser UI:

```bash
cd serve-ui
npm install
npm run dev
```

Build the production bundle that `sb serve` serves from `/`:

```bash
cd serve-ui
npm run build
```

Run frontend tests:

```bash
cd serve-ui
npm test
```

Session-scoped conversation improvement is available from the chat session header in the browser UI. That action uses dedicated daemon routes so improvement streaming stays separate from normal `/chat/send` traffic:

- `POST /improvement/conversations/session/run`
- `GET /improvement/conversations/reports/{batch_id}`

## Build and Run (Xcode)
1. Open `mac/SecondBrainMac/SecondBrainMac.xcodeproj` in Xcode.
2. Select scheme `SecondBrainMac`.
3. Run on `My Mac`.
4. The app now opens into the Agent workspace, with `Terminal` as the Codex-style parity surface for raw and structured CLI execution.
5. In `LIVE` mode, the mac app embeds the `serve-ui` workspace for the main operator surfaces, including Settings/Diagnostics. Native mac controls stay limited to shell chrome, daemon recovery, and context-pack editing surfaces that still require native file workflows.
6. Persisted context packs now have a shared read-only browser route at `/context-packs`; pack creation, import/export, and editing still stay in the native mac section for now.

## Build from CLI
- Direct:
```bash
xcodebuild -project mac/SecondBrainMac/SecondBrainMac.xcodeproj -scheme SecondBrainMac -configuration Debug build
```
- Helper script:
```bash
scripts/ui/build_mac.sh
```
  - Optional overrides:
```bash
SB_MAC_DERIVED_DATA_PATH=/tmp/SecondBrainMacDerivedData SB_MAC_BUILD_HOME="$HOME" scripts/ui/build_mac.sh
```

## Run Tests
```bash
HOME=/tmp xcodebuild -project mac/SecondBrainMac/SecondBrainMac.xcodeproj -scheme SecondBrainMac -configuration Debug -derivedDataPath /tmp/SecondBrainMacDerivedData test
```
If your environment blocks `com.apple.testmanagerd` (sandboxed shells/CI hardening), the test bundle may build but test execution can fail at launch.

## MOCK vs LIVE Mode
- Default mode: `MOCK`
- LIVE mode env vars:
```bash
export SB_UI_MODE=live
export SB_DAEMON_URL=http://127.0.0.1:8765
export SB_DAEMON_TOKEN=<token-from-serve_auth.json>
export SB_DAEMON_PYTHON_PATH=/opt/SecondBrain/.venv/bin/python
```
- If the LIVE mode daemon is unreachable, the UI shows a warning banner and keeps native recovery controls visible; it does not replace the shared workspace with mock operator data.
- When LIVE mode is reachable, the app loads the browser workspace from the daemon inside the mac shell and injects the daemon token into the embedded web session automatically.
- If `sb serve` is running with auth enabled (default), provide `SB_DAEMON_TOKEN` or use the Settings button to load token from `serve_auth.json`.
- Start/stop reliability notes:
  - `Start daemon` first checks whether a reachable daemon is already running.
  - If `/health` responds but auth fails, the UI will not force-kill that process; it surfaces an auth/token error and keeps fallback data active.
  - If the configured port is occupied by a non-daemon process, the UI attempts a reclaim and shows the exact failure detail when it cannot reclaim.
  - `Stop daemon` reports cleanup failures explicitly (for example, permission-denied on process signals).
- Command Runner parity fallback:
  - If daemon is unreachable in LIVE mode, Command Runner now executes via local CLI fallback (`sb ...` or `.venv/bin/python -m brain.cli ...`) in the selected workspace.
  - CLI schema is loaded from `brain/ui_schema/cli_schema.json` when available, with `sb ui-schema` as fallback.

## Daemon URL and Runtime Config
- Settings screen fields:
  - Workspace path (default `/opt/SecondBrain`)
  - UI mode (MOCK/LIVE)
  - Chat runtime provider/model (request-level overrides sent to `/chat/send`)
  - `.env` overrides:
    - `OPENAI_API_KEY`
    - `SB_OPENAI_MODEL`
    - `SB_OPENAI_API_REGION`
    - `SB_OPENAI_API_BASE`
    - `GOOGLE_API_KEY`
    - `SB_GEMINI_MODEL`
    - `SB_GEMINI_SEARCH_MODEL`
    - `ANTHROPIC_API_KEY`
    - `SB_ANTHROPIC_MODEL`
    - `HF_TOKEN`
    - `SB_TELEGRAM_BOT_TOKEN`
  - Daemon URL
  - Python path (optional, used when starting daemon from UI)
- Runtime env vars:
  - `SB_UI_MODE`
  - `SB_DAEMON_URL`
  - `SB_DAEMON_TOKEN`
  - `SB_DAEMON_PYTHON_PATH` (optional interpreter override for daemon start)
  - `SB_DAEMON_START_CMD` (optional; used by daemon controller scaffold)
  - `SB_CHAT_PROVIDER` (default chat provider selection for UI)
  - `SB_CHAT_MODEL` (default chat model selection for UI)
  - provider/integration keys used by CLI+daemon (`OPENAI_API_KEY`, `GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, provider-specific API keys, `SB_<PROVIDER>_MODEL`, `SB_<PROVIDER>_API_BASE`, `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID`, `SB_OPENAI_MAX_RETRIES`, `HF_TOKEN`, `SB_TELEGRAM_BOT_TOKEN`)

## Local App Data
- Application Support directory:
  - `~/Library/Application Support/SecondBrainMac/`
- Current scaffold behavior:
  - In-memory mock data for feature content
  - `UserDefaults` persistence for mode/daemon URL/workspace path
  - Context pack export stubs write JSON files to the Application Support directory

## Deep Links
- URL scheme: `secondbrain://open?type=<type>&id=<id>`
- Supported `type`: `session`, `run`, `approval`, `pack`, `search`

## CI Note (minimal)
- A basic CI macOS job can run:
```bash
scripts/ui/build_mac.sh
xcodebuild -project mac/SecondBrainMac/SecondBrainMac.xcodeproj -scheme SecondBrainMac -configuration Debug test
```
- If CI image lacks simulator/private frameworks, ensure Xcode is fully initialized (`xcodebuild -runFirstLaunch`) on the runner image.

## Live Smoke Check (manual)
Use this to quickly verify daemon auth + endpoints independent of the UI:

```bash
token="$(python3 -c "import json, pathlib; print(json.loads(pathlib.Path('/opt/SecondBrain/brain/state/serve_auth.json').read_text()).get('token',''))")"
curl -s http://127.0.0.1:8765/health
curl -s -H "Authorization: Bearer $token" http://127.0.0.1:8765/version
curl -s -H "Authorization: Bearer $token" "http://127.0.0.1:8765/chat/sessions?limit=1"
```

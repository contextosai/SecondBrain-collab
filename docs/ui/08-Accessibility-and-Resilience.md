# Accessibility and Resilience

## 1) Accessibility Requirements
## VoiceOver
- Every interactive element must expose explicit labels and hints.
- Timeline cards announce phase, timestamp, and status in one phrase.
- Approval actions announce side effect summary before button label.

## Dynamic Type
- Support macOS text scaling without truncating critical controls.
- Log/trace panes use mono font but remain zoom-compatible.

## Contrast and Color
- Use semantic colors only; never rely on color alone for status.
- Status badges include icon + text (“Failed”, “Pending”, etc.).

## Keyboard-Only Navigation
- All sections fully operable without pointer input.
- Split view panes have deterministic focus order.
- Context menus have keyboard alternatives.

## Reduced Motion
- Respect OS reduced-motion preference; replace animated transitions with fades.

## 2) Resilience Requirements
## Daemon Offline Behavior
- App stays open and functional in read-only/local UI mode.
- Show persistent non-blocking banner: “Daemon offline — reconnect to run commands.”
- Allow users to queue command drafts/presets while offline.

## Crash / Relaunch Recovery
- Restore:
  - last selected section
  - selected entity (if still available)
  - last command text
  - active run drawer state (including “reconnect” affordance)

## Long-Running Run Recovery
- Runs list reads persisted state from daemon on relaunch.
- “Reconnect” action attaches to live stream when possible.
- If reconnect not possible, show last persisted logs and terminal status.

## Timeout and Partial Failure Handling
- Per-request timeout surfaced with retry.
- Partial data rendering allowed (e.g., run exists, trace partial).
- Errors isolated per card/pane to avoid whole-screen blocking failures.

## 3) Data Integrity and Trust UX
- Approval decisions include immutable timestamp and actor context.
- Every side-effecting run links to trace + approval provenance.
- Schema mismatch warning is explicit and actionable.

## 4) Testable Accessibility Acceptance
- VoiceOver reads primary list rows and key actions correctly.
- All primary actions are keyboard reachable.
- Contrast checks pass for light and dark mode status states.

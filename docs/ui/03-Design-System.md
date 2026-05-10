# Design System

## 1) Platform Foundation
- Platform: macOS 13+
- Framework: SwiftUI
- UX guidance: Apple Human Interface Guidelines (desktop-first behavior, menu/keyboard parity)

## 2) Tokens
## 2.1 Spacing (4pt Grid)
- `space-1`: 4
- `space-2`: 8
- `space-3`: 12
- `space-4`: 16
- `space-5`: 20
- `space-6`: 24
- `space-8`: 32
- `space-10`: 40

Rules:
- Card inner padding: 16/20
- Section-to-section vertical rhythm: 24
- Dense table/list rows: 8-12 vertical padding

## 2.2 Typography (SF Pro)
- Title XL: 28/34, semibold
- Title L: 22/28, semibold
- Title M: 17/22, semibold
- Body: 14/20, regular
- Caption: 12/16, regular/medium
- Mono: SF Mono 12/16 for command IDs, logs, traces

## 2.3 Semantic Color Roles
Use semantic colors only:
- `surface/background`, `surface/elevated`
- `text/primary`, `text/secondary`, `text/tertiary`
- `state/success`, `state/warning`, `state/error`, `state/info`
- `status/running`, `status/pending`, `status/completed`, `status/failed`

Dark mode rules:
- No hardcoded hex in component code.
- Ensure status colors pass contrast targets in both schemes.

## 3) Component Inventory
1. Sidebar item
- icon + label + badge count
- selected, hover, keyboard-focus states

2. Toolbar buttons
- primary (filled), secondary (borderless), destructive

3. Search field
- scope chip support + clear button + loading indicator

4. List row types
- Session row: title, last message preview, timestamp, tags
- Run row: status dot, run id, duration, trigger, cost/latency
- Approval row: severity, source, action summary, age

5. Chips
- tag chip, context chip, source chip, risk chip

6. Timeline event card
- timestamp, phase label, payload preview, expand/collapse

7. Diff viewer container
- split/inline modes
- file selector + change summary

8. Toast / banner / alert
- non-blocking info/warn/error banners
- action affordance for recovery

9. Empty state panel
- title, short explanation, primary CTA, optional secondary CTA

10. Run drawer
- progress/status, elapsed clock, cancel control, log tail

## 4) Layout Patterns
- Primary: `NavigationSplitView` with list/detail/inspector.
- Minimum width targets:
  - List pane: 260
  - Detail pane: 640+
  - Inspector pane: 300

## 5) Motion
- Duration: 120-220ms for view transitions.
- Use subtle opacity/position transitions.
- Avoid decorative motion; motion must communicate state change.

## 6) Iconography (SF Symbols)
- Home: `house`
- Chat: `bubble.left.and.bubble.right`
- Search: `magnifyingglass`
- Packs: `square.stack`
- Runs: `timeline.selection`
- Approvals: `checkmark.shield`
- Automations: `clock.arrow.circlepath`
- Settings: `gearshape`
- Command Runner: `terminal`

## 7) HIG Alignment Notes
- Respect desktop conventions: menu bar commands, multi-select lists, context menus.
- Keep destructive actions explicit and reversible when possible.
- Maintain predictable keyboard focus and tab order.

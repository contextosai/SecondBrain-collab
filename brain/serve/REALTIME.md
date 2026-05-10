# Realtime — WebSocket hub for serve-ui

Push-based event delivery from `brain/serve` to `serve-ui` and any other
connected client. Replaces the polling-only model on the Operations
page; other pages can opt in incrementally by subscribing to event
types relevant to them.

---

## Architecture

```
   subsystems                  WSHub                    WS clients
   ──────────                  ─────                    ──────────
   Daemon supervisor  ─emit─▶                    ┌─▶  serve-ui   (Operations)
   NotificationStore  ─emit─▶  in-process queue ─┤
   DecisionStore      ─emit─▶  per-subscriber    └─▶  future MCP / mac shell
   BackgroundSession  ─emit─▶  filter+heartbeat
                              30s app-heartbeat
```

* **One in-process broadcaster** — no Redis relay, no fan-out across
  hosts. SB is single-user; one process serves the whole picture.
* **Thread-safe emit** — synchronous emitters (SQLite stores, daemon
  workers) call `WSHub.emit()` from any thread. Hub schedules the
  broadcast on its asyncio loop via `run_coroutine_threadsafe`.
* **Per-subscriber filtering** — clients pass `?events=a,b,c` on the
  WS upgrade; the hub only enqueues matching events for that client.
* **Bounded queue per subscriber** (default 512) — overflow drops the
  oldest event so a slow client can't backpressure the daemon.
* **App-level heartbeat every 30 s** — the browser WS API does not
  expose ping/pong frames to JS, so the hub publishes a
  `hub.heartbeat` event every 30 s to give clients something steady to
  watchdog against (see "Three-layer cache-staleness defense" below).

---

## API

### WS upgrade

`GET /ws?token=<bearer>&events=<csv>`

* `token` — bearer auth (also accepts `Authorization: Bearer …` header).
  When the server runs without an auth token, this is optional.
* `events` — optional comma-separated event-type filter. Omit for all.

### Frame format

Server-to-client only. Each frame is one JSON object:

```json
{
  "event_id": "ev_abc123",
  "event_type": "session.completed",
  "timestamp": 1714000000.123,
  "payload": { "session_id": "bg_..." }
}
```

### Event taxonomy

Defined in `brain/serve/ws_hub.py` `EventType`:

| Event | Emitter | Payload keys |
|-------|---------|--------------|
| `hub.welcome` | hub | `sid`, `heartbeat_seconds`, `filter` |
| `hub.heartbeat` | hub (every 30 s) | `subscribers` |
| `daemon.tick` | daemon supervisor | `tick_number`, `tick_count`, `workers` |
| `session.created` | `BackgroundSessionStore.create` | `session_id`, `engine`, `goal` |
| `session.status` | `BackgroundSessionStore.update` (status change) | `session_id`, `status` |
| `session.completed` / `failed` | same, terminal | `session_id`, `status` |
| `session.swept` | daemon SweeperWorker (`notify=True`) | `session_id`, `stale_for_seconds` |
| `notification.new` | `NotificationStore.emit` | `notification_id`, `type`, `severity`, `recipient_*`, `subject` |
| `notification.read` / `archived` | same | `notification_id` |
| `decision.emitted` | `RuntimeDecisionStore.emit` | `record_id`, `decision_key`, `actor_*`, `confidence` |
| `task.*` | (reserved — wire when LocalTaskQueue exposes hooks) | — |

Emitters are best-effort — a hub failure never crashes the calling
subsystem.

---

## Three-layer cache-staleness defense (client side)

The WS API in browsers cannot detect "half-open" sockets (alive in
`readyState` but TCP dead under NAT/sleep). Without compensation, a
silent connection drop strands the cache. The serve-ui WS client
applies all three layers from the umbrella-doc memo:

1. **Visibility-change invalidator** (`document.addEventListener
   ("visibilitychange")`) — on every return-to-visible, fires
   `onResume` so the app can invalidate caches and (if the socket isn't
   open) force-reconnect immediately.
2. **TanStack Query freshness** — pages set `staleTime` and
   `refetchOnWindowFocus` per their needs.
3. **App-level heartbeat watchdog** — the client tracks
   `lastMessageAt`; if no message in `heartbeatTimeoutMs` (default 60
   s), it `socket.close()`s. The normal `onclose → reconnect` path then
   fires `onReconnect`, which invalidates everything.

Backed by `serve-ui/src/lib/ws-client.ts` +
`serve-ui/src/lib/ws-provider.tsx`. Single connection per app via a
top-level `<WsProvider>` and a `useWsEvents({ types, onEvent })` hook.

---

## /api/ops/snapshot

Aggregator endpoint the realtime Operations page hits once on mount,
then re-fetches whenever the WS layer signals an event of interest
(`daemon.tick`, `session.*`, `notification.*`, `decision.emitted`,
`task.*`). Returns daemon status, task-queue counts, recent
background sessions, recent notifications, and recent decisions in a
single payload so the dashboard doesn't fan out to six endpoints on
every refresh.

---

## How emitters survive offline servers

Hub initialisation happens inside the FastAPI lifespan. Emitter call
sites that fire before the server starts (CLI commands, daemon
processes, tests) call `hub.emit()` which silently no-ops when the
loop isn't bound. This means subsystems can always emit unconditionally
without a server-presence check — production gets push, CLI tooling
keeps working, tests need no special setup.

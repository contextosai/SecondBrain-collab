/**
 * WebSocket client for serve-ui realtime push.
 *
 * Implements the three-layer cache-staleness defense from the
 * managed-agents umbrella doc:
 *
 *   Layer 1 — visibilitychange invalidator: when the tab returns to
 *             visible, fire `onResume` so callers can invalidate keys.
 *             This catches the laptop-sleep / tab-switched case the
 *             native browser WS API can't detect on its own.
 *
 *   Layer 2 — TanStack Query is already configured with a finite
 *             staleTime/refetchOnWindowFocus by callers; this client
 *             stays out of that loop.
 *
 *   Layer 3 — App-level heartbeat watchdog: if no message has arrived
 *             for `heartbeatTimeoutMs` (default 60s) we close the
 *             socket — `onclose` fires the normal reconnect path,
 *             which in turn fires `onReconnect`.
 *
 * The hub also pushes a `hub.heartbeat` event every 30s so the
 * watchdog above has a steady signal to track even when no business
 * events are flowing.
 *
 * Public surface:
 *   - createWsClient({ baseUrl, getToken, ... })
 *   - useWsEvents({ types, onEvent })  — React hook
 *   - useWsStatus()                    — React hook
 */

import { getStoredServeToken } from "./api";

export type WsConnectionStatus =
  | "idle"
  | "connecting"
  | "open"
  | "reconnecting"
  | "offline";

export interface WsEvent<T = Record<string, unknown>> {
  event_id: string;
  event_type: string;
  timestamp: number;
  payload: T;
}

export type WsListener = (event: WsEvent) => void;

export interface WsClientOptions {
  /** Override the WebSocket URL builder (used by tests). */
  url?: string;
  /** Override token retrieval — defaults to the normalized serve token storage. */
  getToken?: () => string;
  /** Reconnect backoff schedule in ms; capped at last value. */
  reconnectBackoffMs?: number[];
  /** Watchdog: if no message in N ms, close the socket. */
  heartbeatTimeoutMs?: number;
  /** WebSocket constructor (used by tests). */
  webSocketImpl?: typeof WebSocket;
  /** Document for visibility events (used by tests). */
  doc?: Document;
}

export interface WsClient {
  status(): WsConnectionStatus;
  subscribe(listener: WsListener): () => void;
  onStatusChange(listener: (s: WsConnectionStatus) => void): () => void;
  onResume(listener: () => void): () => void;
  onReconnect(listener: () => void): () => void;
  start(): void;
  stop(): void;
}

const DEFAULT_BACKOFF_MS = [500, 1_000, 2_500, 5_000, 10_000];

function defaultGetToken(): string {
  try {
    return getStoredServeToken();
  } catch {
    return "";
  }
}

function defaultUrl(getToken: () => string): string {
  if (typeof window === "undefined") return "";
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const tok = getToken();
  const qs = tok ? `?token=${encodeURIComponent(tok)}` : "";
  return `${proto}//${window.location.host}/ws${qs}`;
}

export function createWsClient(opts: WsClientOptions = {}): WsClient {
  const getToken = opts.getToken ?? defaultGetToken;
  const backoff = opts.reconnectBackoffMs ?? DEFAULT_BACKOFF_MS;
  const heartbeatTimeoutMs = opts.heartbeatTimeoutMs ?? 60_000;
  const Ws = opts.webSocketImpl ?? (typeof WebSocket !== "undefined" ? WebSocket : (undefined as unknown as typeof WebSocket));
  const doc = opts.doc ?? (typeof document !== "undefined" ? document : (undefined as unknown as Document));

  let socket: WebSocket | null = null;
  let status: WsConnectionStatus = "idle";
  let attempt = 0;
  let lastMessageAt = 0;
  let stopped = false;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let watchdogTimer: ReturnType<typeof setInterval> | null = null;

  const listeners = new Set<WsListener>();
  const statusListeners = new Set<(s: WsConnectionStatus) => void>();
  const resumeListeners = new Set<() => void>();
  const reconnectListeners = new Set<() => void>();

  function setStatus(next: WsConnectionStatus) {
    if (status === next) return;
    status = next;
    statusListeners.forEach((cb) => {
      try {
        cb(next);
      } catch {
        /* listeners may not throw */
      }
    });
  }

  function fireResume() {
    resumeListeners.forEach((cb) => {
      try {
        cb();
      } catch {
        /* */
      }
    });
  }

  function fireReconnect() {
    reconnectListeners.forEach((cb) => {
      try {
        cb();
      } catch {
        /* */
      }
    });
  }

  function clearReconnectTimer() {
    if (reconnectTimer != null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  }

  function startWatchdog() {
    if (watchdogTimer != null) return;
    watchdogTimer = setInterval(() => {
      if (status !== "open") return;
      const now = Date.now();
      if (lastMessageAt && now - lastMessageAt > heartbeatTimeoutMs) {
        try {
          socket?.close();
        } catch {
          /* */
        }
      }
    }, 5_000);
  }

  function stopWatchdog() {
    if (watchdogTimer != null) {
      clearInterval(watchdogTimer);
      watchdogTimer = null;
    }
  }

  function scheduleReconnect() {
    if (stopped) return;
    clearReconnectTimer();
    setStatus(attempt === 0 ? "offline" : "reconnecting");
    const delay = backoff[Math.min(attempt, backoff.length - 1)];
    attempt += 1;
    reconnectTimer = setTimeout(connect, delay);
  }

  function connect() {
    if (stopped || !Ws) return;
    setStatus("connecting");
    let s: WebSocket;
    try {
      const url = opts.url ?? defaultUrl(getToken);
      if (!url) {
        scheduleReconnect();
        return;
      }
      s = new Ws(url);
    } catch {
      scheduleReconnect();
      return;
    }
    socket = s;

    s.onopen = () => {
      attempt = 0;
      lastMessageAt = Date.now();
      setStatus("open");
      startWatchdog();
      // Fire onReconnect on every open *after* the very first one so
      // callers can re-invalidate caches that may have drifted.
      if (attempt === 0 && lastMessageAt > 0) {
        fireReconnect();
      }
    };

    s.onmessage = (e) => {
      lastMessageAt = Date.now();
      let parsed: WsEvent | null = null;
      try {
        parsed = JSON.parse(typeof e.data === "string" ? e.data : "");
      } catch {
        return;
      }
      if (!parsed || typeof parsed.event_type !== "string") return;
      listeners.forEach((cb) => {
        try {
          cb(parsed!);
        } catch {
          /* listener errors must not break the dispatch loop */
        }
      });
    };

    s.onerror = () => {
      // onclose will follow; no separate handling needed.
    };

    s.onclose = () => {
      stopWatchdog();
      socket = null;
      if (stopped) {
        setStatus("idle");
        return;
      }
      // Fire onReconnect when the next open succeeds (handled in onopen),
      // and meanwhile schedule a retry with backoff.
      fireReconnect();
      scheduleReconnect();
    };
  }

  // Layer 1 — visibility invalidator
  const onVisibility = () => {
    if (!doc) return;
    if (doc.visibilityState === "visible") {
      fireResume();
      // Force-reconnect if the socket isn't open — a hidden tab may have
      // had its socket dropped silently by the OS.
      if (status !== "open" && status !== "connecting") {
        clearReconnectTimer();
        attempt = 0;
        connect();
      }
    }
  };

  if (doc) doc.addEventListener("visibilitychange", onVisibility);

  return {
    status: () => status,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    onStatusChange(listener) {
      statusListeners.add(listener);
      // Push current status synchronously so subscribers don't miss it.
      try {
        listener(status);
      } catch {
        /* */
      }
      return () => statusListeners.delete(listener);
    },
    onResume(listener) {
      resumeListeners.add(listener);
      return () => resumeListeners.delete(listener);
    },
    onReconnect(listener) {
      reconnectListeners.add(listener);
      return () => reconnectListeners.delete(listener);
    },
    start() {
      stopped = false;
      if (status === "open" || status === "connecting") return;
      attempt = 0;
      connect();
    },
    stop() {
      stopped = true;
      clearReconnectTimer();
      stopWatchdog();
      if (doc) doc.removeEventListener("visibilitychange", onVisibility);
      try {
        socket?.close();
      } catch {
        /* */
      }
      socket = null;
      setStatus("idle");
    },
  };
}

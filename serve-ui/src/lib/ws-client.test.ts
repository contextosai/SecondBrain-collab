/**
 * Tests for createWsClient — focuses on:
 *   - status transitions (idle → connecting → open → reconnecting → open)
 *   - JSON dispatch + listener subscribe/unsubscribe
 *   - filter-less listener fires on every event
 *   - reconnect after onclose with backoff schedule
 *   - visibilitychange fires onResume + reconnects when not open
 *   - heartbeat watchdog closes the socket when no message arrives
 */

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { createWsClient } from "./ws-client";
import type { WsConnectionStatus, WsEvent } from "./ws-client";

class FakeSocket {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: FakeSocket[] = [];

  url: string;
  readyState = 0; // CONNECTING
  onopen: ((e: Event) => void) | null = null;
  onclose: ((e: CloseEvent) => void) | null = null;
  onerror: ((e: Event) => void) | null = null;
  onmessage: ((e: MessageEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeSocket.instances.push(this);
  }

  open() {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  recv(payload: WsEvent | object) {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent);
  }

  close() {
    if (this.readyState === FakeSocket.CLOSED) return;
    this.readyState = FakeSocket.CLOSED;
    this.onclose?.({} as CloseEvent);
  }
}

class FakeDoc {
  visibilityState: "visible" | "hidden" = "visible";
  private listeners = new Map<string, Set<(e: Event) => void>>();
  addEventListener(name: string, cb: (e: Event) => void) {
    if (!this.listeners.has(name)) this.listeners.set(name, new Set());
    this.listeners.get(name)!.add(cb);
  }
  removeEventListener(name: string, cb: (e: Event) => void) {
    this.listeners.get(name)?.delete(cb);
  }
  dispatch(name: string) {
    this.listeners.get(name)?.forEach((cb) => cb(new Event(name)));
  }
}

describe("createWsClient", () => {
  beforeEach(() => {
    FakeSocket.instances = [];
    window.localStorage.clear();
    window.sessionStorage.clear();
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  function build(opts: Partial<Parameters<typeof createWsClient>[0]> = {}) {
    const doc = new FakeDoc();
    const client = createWsClient({
      url: "ws://test/ws?token=t",
      reconnectBackoffMs: [10, 20, 30],
      heartbeatTimeoutMs: 1_000,
      webSocketImpl: FakeSocket as unknown as typeof WebSocket,
      doc: doc as unknown as Document,
      ...opts,
    });
    return { client, doc };
  }

  it("transitions through connecting → open on socket open", () => {
    const { client } = build();
    const states: WsConnectionStatus[] = [];
    client.onStatusChange((s) => states.push(s));
    client.start();
    expect(client.status()).toBe("connecting");

    const sock = FakeSocket.instances[0];
    sock.open();
    expect(client.status()).toBe("open");
    expect(states).toContain("connecting");
    expect(states).toContain("open");
  });

  it("dispatches JSON events to listeners", () => {
    const { client } = build();
    const seen: string[] = [];
    client.subscribe((e) => seen.push(e.event_type));
    client.start();
    const sock = FakeSocket.instances[0];
    sock.open();
    sock.recv({ event_id: "1", event_type: "a.b", timestamp: 1, payload: {} });
    sock.recv({ event_id: "2", event_type: "c.d", timestamp: 2, payload: {} });
    expect(seen).toEqual(["a.b", "c.d"]);
  });

  it("uses the session-scoped serve token in the default URL", () => {
    window.sessionStorage.setItem("sb_token", "session-token");
    const { client } = build({ url: undefined });

    client.start();

    expect(FakeSocket.instances[0].url).toContain("token=session-token");
    client.stop();
  });

  it("normalizes a copied JSON token in the default URL", () => {
    window.localStorage.setItem("sb_token", '{"token": "json-token"}');
    const { client } = build({ url: undefined });

    client.start();

    expect(FakeSocket.instances[0].url).toContain("token=json-token");
    expect(window.sessionStorage.getItem("sb_token")).toBe("json-token");
    expect(window.localStorage.getItem("sb_token")).toBeNull();
    client.stop();
  });

  it("ignores malformed messages", () => {
    const { client } = build();
    const seen: string[] = [];
    client.subscribe((e) => seen.push(e.event_type));
    client.start();
    const sock = FakeSocket.instances[0];
    sock.open();
    sock.onmessage?.({ data: "not-json" } as MessageEvent);
    sock.onmessage?.({ data: JSON.stringify({ no_event_type: true }) } as MessageEvent);
    expect(seen).toEqual([]);
  });

  it("schedules reconnect after onclose with backoff", () => {
    const { client } = build();
    client.start();
    const sock = FakeSocket.instances[0];
    sock.open();
    expect(client.status()).toBe("open");

    sock.close();
    // First close → status enters a non-open state (offline on attempt=0,
    // reconnecting after that). The contract that matters: it's not "open".
    expect(client.status()).not.toBe("open");

    vi.advanceTimersByTime(15);
    // A new socket should now exist (after the first backoff tick of 10ms).
    expect(FakeSocket.instances.length).toBe(2);
  });

  it("visibilitychange to visible fires onResume", () => {
    const { client, doc } = build();
    let resumed = 0;
    client.onResume(() => (resumed += 1));
    client.start();
    const sock = FakeSocket.instances[0];
    sock.open();
    doc.dispatch("visibilitychange");
    expect(resumed).toBeGreaterThanOrEqual(1);
  });

  it("watchdog closes socket when no messages arrive", () => {
    const { client } = build();
    client.start();
    const sock = FakeSocket.instances[0];
    sock.open();
    expect(client.status()).toBe("open");

    // Advance past heartbeat timeout (1000ms) — watchdog ticks every 5s.
    // Force one tick of the 5s interval to evaluate.
    vi.advanceTimersByTime(6_000);
    // Socket should have been closed by the watchdog and a reconnect
    // initiated. End state could be reconnecting/connecting depending on
    // backoff fire timing.
    expect(sock.readyState).toBe(FakeSocket.CLOSED);
    expect(client.status()).not.toBe("open");
    // A second connection attempt was scheduled.
    expect(FakeSocket.instances.length).toBeGreaterThanOrEqual(2);
  });

  it("stop() clears state and prevents reconnect", () => {
    const { client } = build();
    client.start();
    const sock = FakeSocket.instances[0];
    sock.open();
    client.stop();
    expect(client.status()).toBe("idle");
    sock.close();
    vi.advanceTimersByTime(1_000);
    // No new socket created.
    expect(FakeSocket.instances.length).toBe(1);
  });

  it("subscribe returns an unsubscribe handle", () => {
    const { client } = build();
    const seen: string[] = [];
    const off = client.subscribe((e) => seen.push(e.event_type));
    client.start();
    const sock = FakeSocket.instances[0];
    sock.open();
    sock.recv({ event_id: "1", event_type: "x", timestamp: 1, payload: {} });
    off();
    sock.recv({ event_id: "2", event_type: "y", timestamp: 2, payload: {} });
    expect(seen).toEqual(["x"]);
  });
});

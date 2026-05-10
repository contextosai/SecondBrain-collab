/**
 * Test helper: a no-op WsClient drop-in.
 *
 * Lets page-level tests render components that call `useWsEvents()` /
 * `useWsStatus()` without spinning up a real WebSocket connection.
 */

import type { WsClient } from "../lib/ws-client";

export function noopWsClient(): WsClient {
  return {
    status: () => "open",
    subscribe: () => () => {},
    onStatusChange: (cb) => {
      cb("open");
      return () => {};
    },
    onResume: () => () => {},
    onReconnect: () => () => {},
    start: () => {},
    stop: () => {},
  };
}

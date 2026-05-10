/**
 * React provider + hooks for the singleton WS client.
 *
 * One <WsProvider> at the app root creates a single client. Pages and
 * components consume it via useWsEvents() / useWsStatus() and never
 * instantiate their own — that's how we guarantee just one socket.
 */

import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  createWsClient,
  type WsClient,
  type WsConnectionStatus,
  type WsEvent,
  type WsListener,
  type WsClientOptions,
} from "./ws-client";

interface WsContextValue {
  client: WsClient;
}

const WsContext = createContext<WsContextValue | null>(null);

interface WsProviderProps {
  children: ReactNode;
  /** Test seam: inject a pre-configured client. */
  client?: WsClient;
  /** Test seam: pass options to the default client factory. */
  clientOptions?: WsClientOptions;
  /**
   * Query-cache invalidation behaviour for visibility-resume / reconnect.
   * When true, callers don't need to wire their own — we invalidate
   * everything. The Operations page uses targeted invalidations instead
   * so it can be set to false at the app level if needed.
   */
  invalidateAllOnResume?: boolean;
}

export function WsProvider({
  children,
  client: injected,
  clientOptions,
  invalidateAllOnResume = true,
}: WsProviderProps) {
  const qc = useQueryClient();
  const clientRef = useRef<WsClient | null>(null);
  if (clientRef.current === null) {
    clientRef.current = injected ?? createWsClient(clientOptions);
  }
  const client = clientRef.current;

  useEffect(() => {
    client.start();
    return () => {
      client.stop();
      clientRef.current = null;
    };
  }, [client]);

  useEffect(() => {
    if (!invalidateAllOnResume) return;
    const offResume = client.onResume(() => {
      qc.invalidateQueries();
    });
    const offReconnect = client.onReconnect(() => {
      qc.invalidateQueries();
    });
    return () => {
      offResume();
      offReconnect();
    };
  }, [client, qc, invalidateAllOnResume]);

  const value = useMemo<WsContextValue>(() => ({ client }), [client]);
  return <WsContext.Provider value={value}>{children}</WsContext.Provider>;
}

function useWsClient(): WsClient {
  const ctx = useContext(WsContext);
  if (ctx === null) {
    throw new Error("useWsClient must be used inside <WsProvider>");
  }
  return ctx.client;
}

export function useWsStatus(): WsConnectionStatus {
  const client = useWsClient();
  const [status, setStatus] = useState<WsConnectionStatus>(() => client.status());
  useEffect(() => client.onStatusChange(setStatus), [client]);
  return status;
}

interface UseWsEventsOptions {
  /** If provided, only events whose type is in this list fire onEvent. */
  types?: string[];
  onEvent: WsListener;
}

export function useWsEvents({ types, onEvent }: UseWsEventsOptions): void {
  const client = useWsClient();
  const cbRef = useRef(onEvent);
  useEffect(() => {
    cbRef.current = onEvent;
  }, [onEvent]);
  const filterRef = useRef<Set<string> | null>(null);
  useEffect(() => {
    filterRef.current = types && types.length ? new Set(types) : null;
  }, [types]);
  useEffect(() => {
    return client.subscribe((event: WsEvent) => {
      const filter = filterRef.current;
      if (filter && !filter.has(event.event_type)) return;
      cbRef.current(event);
    });
  }, [client]);
}

/**
 * Tiny topbar pill that shows the WS connection status.
 *
 * Pulled out as its own component so the App shell stays slim and
 * tests can render the badge in isolation.
 */

import { useWsStatus } from "../lib/ws-provider";

const LABEL: Record<string, string> = {
  idle: "offline",
  connecting: "connecting",
  open: "live",
  reconnecting: "reconnecting…",
  offline: "offline",
};

export function ConnectionBadge() {
  const status = useWsStatus();
  const label = LABEL[status] ?? status;
  const cls =
    status === "open"
      ? "conn-badge conn-badge-live"
      : status === "connecting" || status === "reconnecting"
      ? "conn-badge conn-badge-pending"
      : "conn-badge conn-badge-offline";
  return (
    <span
      className={cls}
      title={`Realtime status: ${label}`}
      aria-label={`Realtime ${label}`}
    >
      <span className="conn-dot" aria-hidden />
      <span className="conn-label">{label}</span>
    </span>
  );
}

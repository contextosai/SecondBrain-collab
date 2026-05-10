/**
 * Bell icon + unread count badge that opens the notifications drawer.
 *
 * Lives in the topbar. Subscribes to `notification.*` events so the
 * unread count is always live — even before the user opens the drawer.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";

import { apiFetch } from "../lib/api";
import { useWsEvents } from "../lib/ws-provider";
import { useUiStore } from "../stores/ui-store";

interface NotificationsSummary {
  counts: {
    total: number;
    unread: number;
    action_required: number;
    archived: number;
  };
}

export const NOTIFICATIONS_LIST_KEY = ["notifications-list"];

export function NotificationsBell() {
  const qc = useQueryClient();
  const toggle = useUiStore((s) => s.toggleNotificationsDrawer);

  const summaryQ = useQuery<NotificationsSummary>({
    queryKey: NOTIFICATIONS_LIST_KEY,
    queryFn: () =>
      apiFetch<NotificationsSummary>("/api/notifications?limit=50"),
    // No refetchInterval — WS does the work.
  });

  useWsEvents({
    types: ["notification.new", "notification.read", "notification.archived"],
    onEvent: () => {
      qc.invalidateQueries({ queryKey: NOTIFICATIONS_LIST_KEY });
    },
  });

  const unread = summaryQ.data?.counts?.unread ?? 0;
  const actionRequired = summaryQ.data?.counts?.action_required ?? 0;

  const indicator =
    actionRequired > 0
      ? { count: actionRequired, cls: "bell-indicator bell-indicator-alert" }
      : unread > 0
      ? { count: unread, cls: "bell-indicator" }
      : null;

  return (
    <button
      type="button"
      className="bell-btn"
      onClick={toggle}
      aria-label={
        unread > 0 ? `Notifications (${unread} unread)` : "Notifications"
      }
      title={
        actionRequired > 0
          ? `${actionRequired} needing action`
          : unread > 0
          ? `${unread} unread`
          : "No new notifications"
      }
    >
      <span className="bell-glyph" aria-hidden>
        {/* Minimal bell glyph via CSS mask-less unicode */}
        ◉
      </span>
      {indicator && (
        <span className={indicator.cls}>
          {indicator.count > 99 ? "99+" : indicator.count}
        </span>
      )}
    </button>
  );
}

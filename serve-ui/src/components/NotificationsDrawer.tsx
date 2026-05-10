/**
 * Slide-in notifications drawer pinned to the right edge.
 *
 * Data-fetch: shares the `NOTIFICATIONS_LIST_KEY` query with the
 * topbar bell so there's one canonical list. WS events invalidate
 * it — same listener lives on the bell.
 *
 * Interactions:
 *   - click row → mark read
 *   - archive button → archive
 *   - "mark all read" button in the header
 *   - click outside or press Esc → close (when not pinned)
 */

import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { apiFetch } from "../lib/api";
import { useUiStore } from "../stores/ui-store";
import { NOTIFICATIONS_LIST_KEY } from "./NotificationsBell";

interface NotificationItem {
  notification_id: string;
  recipient_type: "user" | "agent";
  recipient_id: string;
  type: string;
  severity: "info" | "attention" | "action_required";
  subject: string;
  body: string;
  subject_type: string;
  subject_id: string;
  read: boolean;
  archived: boolean;
  created_at: string;
}

interface NotificationsResponse {
  counts: { total: number; unread: number; action_required: number; archived: number };
  items: NotificationItem[];
}

async function postAction(path: string): Promise<void> {
  await apiFetch(path, { method: "POST" });
}

export function NotificationsDrawer() {
  const open = useUiStore((s) => s.notificationsDrawerOpen);
  const close = useUiStore((s) => s.closeNotificationsDrawer);
  const qc = useQueryClient();
  const [severityFilter, setSeverityFilter] = useState<"all" | NotificationItem["severity"]>("all");
  const [readFilter, setReadFilter] = useState<"active" | "unread" | "all">("active");

  const q = useQuery<NotificationsResponse>({
    queryKey: NOTIFICATIONS_LIST_KEY,
    queryFn: () =>
      apiFetch<NotificationsResponse>("/api/notifications?limit=50"),
    enabled: open,
  });

  // Close on Escape
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, close]);

  const sorted = useMemo(() => {
    const items = q.data?.items ?? [];
    // action_required first, then attention, then info; within each, unread
    // first, then by created_at desc.
    const sevRank = { action_required: 0, attention: 1, info: 2 };
    return [...items]
      .filter((n) => readFilter === "all" || !n.archived)
      .filter((n) => readFilter !== "unread" || !n.read)
      .filter((n) => severityFilter === "all" || n.severity === severityFilter)
      .sort((a, b) => {
        if (sevRank[a.severity] !== sevRank[b.severity]) {
          return sevRank[a.severity] - sevRank[b.severity];
        }
        if (a.read !== b.read) return a.read ? 1 : -1;
        return b.created_at.localeCompare(a.created_at);
      });
  }, [q.data, readFilter, severityFilter]);

  if (!open) return null;

  async function markRead(id: string) {
    try {
      await postAction(`/api/notifications/${id}/read`);
    } catch {
      /* already read or missing */
    }
    qc.invalidateQueries({ queryKey: NOTIFICATIONS_LIST_KEY });
  }

  async function archive(id: string) {
    try {
      await postAction(`/api/notifications/${id}/archive`);
    } catch {
      /* already archived */
    }
    qc.invalidateQueries({ queryKey: NOTIFICATIONS_LIST_KEY });
  }

  async function markAllRead() {
    try {
      await postAction("/api/notifications/read-all");
    } catch {
      /* */
    }
    qc.invalidateQueries({ queryKey: NOTIFICATIONS_LIST_KEY });
  }

  return (
    <>
      <div className="drawer-overlay" onClick={close} aria-hidden />
      <aside
        className="notifications-drawer"
        role="complementary"
        aria-label="Notifications"
      >
        <header className="notifications-drawer-head">
          <div>
            <div className="notifications-drawer-title">Notifications</div>
            <div className="notifications-drawer-sub small dim">
              {q.data?.counts?.unread ?? 0} unread ·{" "}
              {q.data?.counts?.action_required ?? 0} action-required
            </div>
          </div>
          <div className="notifications-drawer-actions">
            <button className="btn btn-ghost btn-sm" onClick={markAllRead}>
              Mark all read
            </button>
            <button
              className="btn btn-ghost btn-sm"
              onClick={close}
              aria-label="Close"
            >
              ✕
            </button>
          </div>
        </header>
        <div className="notifications-drawer-body">
          <div className="notifications-filter-row">
            {(["active", "unread", "all"] as const).map(value => (
              <button
                key={value}
                className={readFilter === value ? "active" : ""}
                onClick={() => setReadFilter(value)}
              >
                {value}
              </button>
            ))}
          </div>
          <div className="notifications-filter-row">
            {(["all", "action_required", "attention", "info"] as const).map(value => (
              <button
                key={value}
                className={severityFilter === value ? "active" : ""}
                onClick={() => setSeverityFilter(value)}
              >
                {value === "action_required" ? "action" : value}
              </button>
            ))}
          </div>
          {q.isLoading && (
            <div className="empty small">Loading notifications…</div>
          )}
          {!q.isLoading && sorted.length === 0 && (
            <div className="empty small">
              <span className="empty-icon" aria-hidden>
                ○
              </span>
              No notifications.
            </div>
          )}
          <ul className="ops-feed">
            {sorted.map((n) => (
              <li
                key={n.notification_id}
                className={`ops-feed-item sev-${n.severity} ${n.read ? "is-read" : ""}`}
                onClick={() => !n.read && markRead(n.notification_id)}
                role="button"
                tabIndex={0}
              >
                <div className="ops-feed-meta">
                  <span className="mono small">{n.type}</span>
                  <span className="small dim">{formatTime(n.created_at)}</span>
                </div>
                <div className="ops-feed-title">
                  {n.subject || n.type}
                  {!n.read && <span className="ops-feed-dot" aria-hidden />}
                </div>
                {n.body && <div className="ops-feed-body small">{n.body}</div>}
                <div className="ops-feed-row-actions">
                  {subjectHref(n) && (
                    <Link
                      className="btn btn-ghost btn-sm"
                      to={subjectHref(n)!}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (!n.read) markRead(n.notification_id);
                      }}
                    >
                      Open subject
                    </Link>
                  )}
                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={(e) => {
                      e.stopPropagation();
                      archive(n.notification_id);
                    }}
                  >
                    Archive
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </div>
      </aside>
    </>
  );
}

function subjectHref(n: NotificationItem): string | null {
  if (!n.subject_id) return null;
  if (n.subject_type === "approval") {
    return `/work?tab=approvals&id=${encodeURIComponent(n.subject_id)}`;
  }
  if (n.subject_type === "background_session" || n.subject_type === "session") {
    return `/agents?session=${encodeURIComponent(n.subject_id)}`;
  }
  if (n.subject_type === "decision") {
    const ref = n.subject_id.includes(":") ? n.subject_id : `runtime:${n.subject_id}`;
    return `/work?tab=decisions&id=${encodeURIComponent(ref)}`;
  }
  if (n.subject_type === "task") {
    return `/work?tab=tasks&id=${encodeURIComponent(n.subject_id)}`;
  }
  if (n.subject_type === "project") {
    return `/work?tab=projects&id=${encodeURIComponent(n.subject_id)}`;
  }
  return null;
}

function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
  const today = new Date();
  const sameDay =
    d.getFullYear() === today.getFullYear() &&
    d.getMonth() === today.getMonth() &&
    d.getDate() === today.getDate();
  return sameDay
    ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric" }) +
        " " +
        d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

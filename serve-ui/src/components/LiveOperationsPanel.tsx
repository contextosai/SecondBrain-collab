/**
 * Live Operations panel — realtime daemon / task-queue / sessions /
 * notifications / decisions feed.
 *
 * Data model:
 *   - One initial GET /api/ops/snapshot on mount
 *   - WebSocket subscription invalidates the snapshot key whenever an
 *     event of interest arrives — TanStack Query then refetches
 *   - No refetchInterval — push only
 *
 * Falls back gracefully if the realtime channel is offline: the snapshot
 * is still readable on a manual refresh, and the connection badge in
 * the topbar communicates the degraded state.
 */

import { useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { apiFetch } from "../lib/api";
import { useWsEvents } from "../lib/ws-provider";
import { StatusBadge } from "./StatusBadge";

const SNAPSHOT_KEY = ["ops-snapshot"];

interface DaemonState {
  pid: number;
  started_at: number;
  last_tick_at: number;
  tick_count: number;
  tick_seconds: number;
  workers: Record<
    string,
    {
      name: string;
      ticks_run: number;
      errors: number;
      last_error: string;
      last_duration_ms: number;
      last_payload: Record<string, unknown>;
    }
  >;
  runtime_status: "not_started" | "running" | "stale" | "stopped";
  pid_alive: boolean;
  stale_for_seconds: number;
}

interface TaskQueueState {
  counts: Record<string, number>;
  error?: string;
}

interface SessionItem {
  session_id: string;
  engine: string;
  runner_kind: string;
  status: string;
  title: string;
  goal: string;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  ended_at: string | null;
  last_error: string;
}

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

interface DecisionRow {
  record_id: string;
  decision_key: string;
  status: string;
  actor_type: string;
  actor_id: string;
  timestamp: string;
  confidence: number;
}

interface OpsSnapshot {
  daemon: DaemonState;
  task_queue: TaskQueueState;
  background_sessions: { count: number; items: SessionItem[]; error?: string };
  notifications: {
    counts: { total: number; unread: number; action_required: number; archived: number };
    items: NotificationItem[];
    error?: string;
  };
  decisions: {
    by_actor: Array<{ actor_type: string; actor_id: string; count: number }>;
    items: DecisionRow[];
    error?: string;
  };
}

const REALTIME_EVENTS = [
  "daemon.tick",
  "daemon.started",
  "daemon.stopped",
  "session.created",
  "session.status",
  "session.completed",
  "session.failed",
  "session.swept",
  "notification.new",
  "notification.read",
  "notification.archived",
  "decision.emitted",
  "task.enqueued",
  "task.claimed",
  "task.completed",
  "task.failed",
];

export function LiveOperationsPanel() {
  const qc = useQueryClient();
  const snap = useQuery<OpsSnapshot>({
    queryKey: SNAPSHOT_KEY,
    queryFn: () => apiFetch<OpsSnapshot>("/api/ops/snapshot"),
    staleTime: 60_000,
    // No refetchInterval — push-only. Visibility + WS reconnect both
    // invalidate via the WsProvider.
  });

  useWsEvents({
    types: REALTIME_EVENTS,
    onEvent: () => {
      qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
    },
  });

  if (snap.isLoading) {
    return (
      <div className="empty">
        <span className="empty-icon">●</span>
        Loading live snapshot…
      </div>
    );
  }
  if (snap.error || !snap.data) {
    return (
      <div className="empty">
        <span className="empty-icon">!</span>
        Failed to load /api/ops/snapshot. Is the server running?
      </div>
    );
  }

  const data = snap.data;
  return (
    <div className="ops-live">
      <div className="ops-live-grid">
        <DaemonCard state={data.daemon} />
        <TaskQueueCard state={data.task_queue} />
      </div>
      <div className="ops-live-grid">
        <NotificationsCard notif={data.notifications} />
        <DecisionsCard decisions={data.decisions} />
      </div>
      <SessionsCard sessions={data.background_sessions} />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Daemon
// ---------------------------------------------------------------------------

function DaemonCard({ state }: { state: DaemonState }) {
  const statusBadge = state.runtime_status;
  const tickAge = state.last_tick_at
    ? `${state.stale_for_seconds.toFixed(1)}s ago`
    : "—";
  const workers = useMemo(
    () => Object.values(state.workers || {}),
    [state.workers],
  );

  return (
    <div className="card ops-pane">
      <div className="card-header">
        <h3>Daemon</h3>
        <StatusBadge value={statusBadge} />
      </div>
      <div className="card-body">
        <dl className="kv">
          <KV label="pid">{state.pid || "—"}</KV>
          <KV label="alive">{state.pid_alive ? "yes" : "no"}</KV>
          <KV label="ticks">{state.tick_count}</KV>
          <KV label="tick interval">{state.tick_seconds}s</KV>
          <KV label="last tick">{tickAge}</KV>
        </dl>
        {workers.length > 0 ? (
          <table className="ops-table">
            <thead>
              <tr>
                <th>worker</th>
                <th>ticks</th>
                <th>errors</th>
                <th>last (ms)</th>
                <th>last payload</th>
              </tr>
            </thead>
            <tbody>
              {workers.map((w) => (
                <tr key={w.name}>
                  <td className="mono">{w.name}</td>
                  <td>{w.ticks_run}</td>
                  <td>
                    {w.errors > 0 ? (
                      <span className="badge badge-failed">{w.errors}</span>
                    ) : (
                      0
                    )}
                  </td>
                  <td>{w.last_duration_ms.toFixed(1)}</td>
                  <td className="mono small">
                    {Object.keys(w.last_payload || {}).length
                      ? JSON.stringify(w.last_payload).slice(0, 80)
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <div className="empty small">No workers reporting yet.</div>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Task queue
// ---------------------------------------------------------------------------

function TaskQueueCard({ state }: { state: TaskQueueState }) {
  const counts = state.counts || {};
  const total =
    (counts.queued || 0) +
    (counts.claimed || 0) +
    (counts.running || 0);
  return (
    <div className="card ops-pane">
      <div className="card-header">
        <h3>Task Queue</h3>
        <span className="badge badge-info">{total} active</span>
      </div>
      <div className="card-body">
        <div className="ops-counts">
          <Stat label="queued" value={counts.queued || 0} />
          <Stat label="claimed" value={counts.claimed || 0} />
          <Stat label="running" value={counts.running || 0} />
          <Stat label="completed" value={counts.completed || 0} muted />
          <Stat label="failed" value={counts.failed || 0} alert />
          <Stat label="cancelled" value={counts.cancelled || 0} muted />
        </div>
        {state.error && <div className="error small">{state.error}</div>}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Notifications
// ---------------------------------------------------------------------------

function NotificationsCard({ notif }: { notif: OpsSnapshot["notifications"] }) {
  const items = (notif.items || []).filter((n) => !n.archived).slice(0, 8);
  return (
    <div className="card ops-pane">
      <div className="card-header">
        <h3>Notifications</h3>
        <span className="badge badge-info">{notif.counts?.unread || 0} unread</span>
      </div>
      <div className="card-body">
        {items.length === 0 ? (
          <div className="empty small">No active notifications.</div>
        ) : (
          <ul className="ops-feed">
            {items.map((n) => (
              <li key={n.notification_id} className={`ops-feed-item sev-${n.severity}`}>
                <div className="ops-feed-meta">
                  <span className="mono small">{n.type}</span>
                  <span className="small dim">{formatTime(n.created_at)}</span>
                </div>
                <div className="ops-feed-title">{n.subject || n.type}</div>
                {n.body && <div className="ops-feed-body small">{n.body}</div>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Decisions
// ---------------------------------------------------------------------------

function DecisionsCard({ decisions }: { decisions: OpsSnapshot["decisions"] }) {
  const items = decisions.items || [];
  return (
    <div className="card ops-pane">
      <div className="card-header">
        <h3>Decisions</h3>
        <span className="badge badge-info">{items.length} recent</span>
      </div>
      <div className="card-body">
        {items.length === 0 ? (
          <div className="empty small">No decisions yet.</div>
        ) : (
          <ul className="ops-feed">
            {items.slice(0, 8).map((d) => (
              <li key={d.record_id} className="ops-feed-item">
                <div className="ops-feed-meta">
                  <span className="mono small">{d.decision_key}</span>
                  <span className="small dim">{formatTime(d.timestamp)}</span>
                </div>
                <div className="ops-feed-title small">
                  <span className={`actor actor-${d.actor_type}`}>
                    {d.actor_type}
                    {d.actor_id ? `/${d.actor_id}` : ""}
                  </span>
                  {" — "}
                  {d.status}
                  {d.confidence < 1 && ` (conf ${d.confidence.toFixed(2)})`}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Background sessions live list
// ---------------------------------------------------------------------------

function SessionsCard({
  sessions,
}: {
  sessions: OpsSnapshot["background_sessions"];
}) {
  const items = sessions.items || [];
  return (
    <div className="card ops-pane">
      <div className="card-header">
        <h3>Background Sessions</h3>
        <span className="badge badge-info">{sessions.count}</span>
      </div>
      <div className="card-body">
        {items.length === 0 ? (
          <div className="empty small">No background sessions.</div>
        ) : (
          <table className="ops-table">
            <thead>
              <tr>
                <th>session</th>
                <th>engine</th>
                <th>status</th>
                <th>title</th>
                <th>updated</th>
              </tr>
            </thead>
            <tbody>
              {items.slice(0, 12).map((s) => (
                <tr key={s.session_id}>
                  <td className="mono small">{s.session_id.slice(0, 14)}</td>
                  <td>{s.engine}</td>
                  <td>
                    <StatusBadge value={s.status} />
                  </td>
                  <td className="truncate" title={s.title || s.goal}>
                    {s.title || s.goal.slice(0, 60)}
                  </td>
                  <td className="small dim">{formatTime(s.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tiny helpers
// ---------------------------------------------------------------------------

function KV({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </>
  );
}

function Stat({
  label,
  value,
  muted = false,
  alert = false,
}: {
  label: string;
  value: number;
  muted?: boolean;
  alert?: boolean;
}) {
  return (
    <div
      className={`ops-stat ${muted ? "muted" : ""} ${alert && value > 0 ? "alert" : ""}`}
    >
      <div className="ops-stat-value">{value}</div>
      <div className="ops-stat-label">{label}</div>
    </div>
  );
}

function formatTime(value: string | number | null): string {
  if (!value) return "—";
  let date: Date;
  if (typeof value === "number") {
    date = new Date(value * (value < 1e12 ? 1000 : 1));
  } else {
    date = new Date(value);
  }
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

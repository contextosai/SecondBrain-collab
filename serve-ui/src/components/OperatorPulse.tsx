import { useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, apiFetch } from "../lib/api";
import { useWsEvents } from "../lib/ws-provider";
import type { OperatorPulse as OperatorPulseModel, QualityGateDecision } from "../types";

interface OpsSnapshot {
  daemon?: { runtime_status?: string };
  background_sessions?: {
    items?: Array<{ status?: string }>;
  };
}

interface NotificationsSummary {
  counts?: {
    unread?: number;
    action_required?: number;
  };
}

export function OperatorPulse() {
  const queryClient = useQueryClient();
  const bootstrapQ = useQuery({ queryKey: ["bootstrap"], queryFn: api.bootstrap, refetchInterval: 15000 });
  const opsQ = useQuery<OpsSnapshot>({
    queryKey: ["ops-snapshot", "pulse"],
    queryFn: () => apiFetch<OpsSnapshot>("/api/ops/snapshot?sessions_limit=30&notifications_limit=5&decisions_limit=5"),
    refetchInterval: 15000,
  });
  const notificationsQ = useQuery<NotificationsSummary>({
    queryKey: ["notifications-list"],
    queryFn: () => apiFetch<NotificationsSummary>("/api/notifications?limit=50"),
    refetchInterval: false,
  });
  const gateQ = useQuery<QualityGateDecision>({
    queryKey: ["quality-gate", "pulse"],
    queryFn: () => api.qualityGate("all"),
    refetchInterval: 30000,
  });

  useWsEvents({
    types: [
      "approval.created",
      "approval.resolved",
      "session.created",
      "session.status",
      "session.completed",
      "session.failed",
      "notification.new",
      "notification.read",
      "notification.archived",
      "decision.emitted",
    ],
    onEvent: () => {
      queryClient.invalidateQueries({ queryKey: ["bootstrap"] });
      queryClient.invalidateQueries({ queryKey: ["ops-snapshot", "pulse"] });
      queryClient.invalidateQueries({ queryKey: ["notifications-list"] });
      queryClient.invalidateQueries({ queryKey: ["quality-gate", "pulse"] });
    },
  });

  const pulse = useMemo<OperatorPulseModel>(() => {
    const sessions = opsQ.data?.background_sessions?.items ?? [];
    return {
      pending_approvals: bootstrapQ.data?.counts.pending_approvals ?? 0,
      unread_notifications: notificationsQ.data?.counts?.unread ?? 0,
      action_required_notifications: notificationsQ.data?.counts?.action_required ?? 0,
      daemon_status: opsQ.data?.daemon?.runtime_status ?? (opsQ.isError ? "offline" : "unknown"),
      active_sessions: sessions.filter(item => ["queued", "running", "recovering", "awaiting_approval"].includes(String(item.status))).length,
      failed_sessions: sessions.filter(item => String(item.status) === "failed").length,
      latest_gate: gateQ.data?.gate ?? null,
    };
  }, [bootstrapQ.data, gateQ.data, notificationsQ.data, opsQ.data, opsQ.isError]);

  const gateTone = pulse.latest_gate === "BLOCK"
    ? "pulse-bad"
    : pulse.latest_gate === "DEGRADE" || pulse.latest_gate === "HITL"
      ? "pulse-warn"
      : "pulse-good";

  return (
    <div className="operator-pulse" aria-label="Operator pulse">
      <Link className={`pulse-chip ${pulse.pending_approvals ? "pulse-warn" : "pulse-good"}`} to="/work?tab=approvals">
        approvals {pulse.pending_approvals}
      </Link>
      <Link className={`pulse-chip ${pulse.action_required_notifications ? "pulse-warn" : ""}`} to="/autopilot">
        notices {pulse.unread_notifications}
      </Link>
      <Link className={`pulse-chip ${pulse.failed_sessions ? "pulse-bad" : pulse.active_sessions ? "pulse-live" : ""}`} to="/agents">
        agents {pulse.active_sessions}
      </Link>
      <Link className={`pulse-chip ${pulse.daemon_status === "running" ? "pulse-good" : "pulse-warn"}`} to="/autopilot">
        daemon {pulse.daemon_status}
      </Link>
      <Link className={`pulse-chip ${gateTone}`} to="/quality">
        gate {pulse.latest_gate ?? "unknown"}
      </Link>
    </div>
  );
}

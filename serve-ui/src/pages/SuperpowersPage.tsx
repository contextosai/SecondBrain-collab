import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { BackgroundAgentLauncher } from "../components/BackgroundAgentLauncher";
import { StatusBadge } from "../components/StatusBadge";
import { useToast } from "../components/Toast";
import type { SuperpowerHarnessStatus } from "../types";

const COMMAND_SHORTCUTS = [
  {
    title: "Harness Status",
    command: "sb harness list --extended",
    subtitle: "Probe Claude Code, Codex, Gemini, and detected probe-only CLIs.",
    risk: "read",
  },
  {
    title: "Auto-Route Task",
    command: "sb harness run \"explain the current workspace\"",
    subtitle: "Let SecondBrain pick the best available bridge for the task.",
    risk: "review",
  },
  {
    title: "Bridge Review",
    command: "sb harness review brain/",
    subtitle: "Run a context-aware review through the harness router.",
    risk: "read",
  },
  {
    title: "Claude Context Run",
    command: "sb claude run \"summarize active open loops\" --context \"open loops\"",
    subtitle: "Run Claude Code with SecondBrain vault context injected.",
    risk: "review",
  },
  {
    title: "Codex Suggest Review",
    command: "sb codex run \"review the current workspace for risks\" --approval-mode suggest --context \"current workspace\"",
    subtitle: "Run Codex in its read-only suggest sandbox.",
    risk: "read",
  },
  {
    title: "Durable Bridge Sessions",
    command: "sb superpowers sessions list --json",
    subtitle: "Inspect persisted bridge session aliases and workdirs.",
    risk: "read",
  },
  {
    title: "Workspace Context",
    command: "sb workspace-context status",
    subtitle: "Check the standing context block prepended to bridge calls.",
    risk: "read",
  },
];

function runnerHref(command: string) {
  return `/runner?raw=${encodeURIComponent(command)}`;
}

function statusLabel(harness: SuperpowerHarnessStatus) {
  if (harness.available && harness.capabilities.bridge_implemented) return "available";
  if (harness.available) return "probe-only";
  return "missing";
}

function statusTone(harness: SuperpowerHarnessStatus) {
  if (harness.available && harness.capabilities.bridge_implemented) return "completed";
  if (harness.available) return "queued";
  return "failed";
}

function timeAgo(epochSeconds: number) {
  if (!epochSeconds) return "never";
  const date = new Date(epochSeconds * 1000);
  return Number.isNaN(date.getTime()) ? "unknown" : date.toLocaleString();
}

export default function SuperpowersPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const statusQ = useQuery({ queryKey: ["superpowers-status"], queryFn: api.superpowersStatus, refetchInterval: 15000 });
  const [goal, setGoal] = useState("Review the current workspace and report actionable risks.");
  const [cwd, setCwd] = useState("");

  const harnesses = statusQ.data?.harnesses ?? [];
  const sessions = statusQ.data?.sessions ?? [];
  const implemented = harnesses.filter(row => row.capabilities.bridge_implemented);
  const availableImplemented = implemented.filter(row => row.available);
  const codex = harnesses.find(row => row.id === "codex");
  const claude = harnesses.find(row => row.id === "claude");

  const metrics = useMemo(() => [
    { label: "Implemented", value: implemented.length },
    { label: "Available", value: availableImplemented.length },
    { label: "Sessions", value: sessions.length },
    { label: "Commands", value: COMMAND_SHORTCUTS.length },
  ], [availableImplemented.length, implemented.length, sessions.length]);

  const launchMut = useMutation({
    mutationFn: (engine: "claude" | "codex") => api.backgroundSessionStart({
      goal: goal.trim(),
      title: `${engine} bridge: ${goal.trim().slice(0, 56)}`,
      cwd: cwd.trim() || null,
      engine,
      runner_kind: "bridge",
      provider: engine,
      model: null,
      top_k: 8,
      permission_mode: null,
      approval_mode: engine === "codex" ? "suggest" : null,
      detach: true,
      metadata: { surface: "superpowers" },
    }),
    onSuccess: (payload) => {
      addToast("Bridge session launched", "success");
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
      queryClient.invalidateQueries({ queryKey: ["superpowers-status"] });
      navigate(`/agents?session=${encodeURIComponent(payload.session.session_id)}`);
    },
    onError: error => addToast(error instanceof Error ? error.message : "Bridge launch failed", "error"),
  });

  return (
    <div className="page-grid">
      <section className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Bridge Superpowers
          </div>
          <h1>Run Claude Code and Codex with SecondBrain context, sessions, and safety controls.</h1>
          <p>Use this surface for bridge health, direct harness commands, and detached Claude/Codex background sessions.</p>
          <div className="flex-row" style={{ gap: 8, flexWrap: "wrap", marginTop: 16 }}>
            <Link className="btn btn-primary" to={runnerHref("sb harness list --extended")}>Check harnesses</Link>
            <Link className="btn btn-ghost" to="/agents">Open bridge runs</Link>
            <Link className="btn btn-ghost" to="/runner">Open CLI runner</Link>
          </div>
        </div>
        <div className="metrics-grid">
          {metrics.map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{metric.value}</div>
            </div>
          ))}
        </div>
      </section>

      <section className="card" style={{ gridColumn: "1 / -1" }}>
        <div className="card-header">
          <h2>Launch Bridge Session</h2>
        </div>
        <div className="card-body">
          <div className="form-grid">
            <label className="form-field span-2">
              <span className="form-label">Goal</span>
              <textarea value={goal} onChange={event => setGoal(event.target.value)} rows={3} />
            </label>
            <label className="form-field">
              <span className="form-label">Working directory</span>
              <input value={cwd} onChange={event => setCwd(event.target.value)} placeholder="Optional cwd" />
            </label>
          </div>
          <div className="flex-row" style={{ gap: 8, flexWrap: "wrap", marginTop: 12 }}>
            <button
              className="btn btn-primary"
              disabled={launchMut.isPending || !goal.trim() || claude?.available === false}
              onClick={() => launchMut.mutate("claude")}
            >
              Launch Claude bridge
            </button>
            <button
              className="btn btn-primary"
              disabled={launchMut.isPending || !goal.trim() || codex?.available === false}
              onClick={() => launchMut.mutate("codex")}
            >
              Launch Codex suggest
            </button>
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Harnesses</h2>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {harnesses.map(harness => (
              <div key={harness.id} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{harness.label}</div>
                  <div className="list-item-sub">
                    {harness.binary_path || harness.install_hint} {harness.version ? `- ${harness.version}` : ""}
                  </div>
                  <div className="list-item-sub">{harness.best_for}</div>
                </div>
                <StatusBadge value={statusTone(harness)} label={statusLabel(harness)} />
              </div>
            ))}
            {!harnesses.length && !statusQ.isLoading && (
              <div className="empty small">No harness status available.</div>
            )}
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Commands</h2>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {COMMAND_SHORTCUTS.map(shortcut => (
              <Link key={shortcut.command} className="list-item interactive" to={runnerHref(shortcut.command)}>
                <div className="list-item-main">
                  <div className="list-item-title">{shortcut.title}</div>
                  <div className="list-item-sub">{shortcut.subtitle}</div>
                  <div className="list-item-sub mono">{shortcut.command}</div>
                </div>
                <StatusBadge value={shortcut.risk === "read" ? "completed" : "queued"} label={shortcut.risk} />
              </Link>
            ))}
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Durable Sessions</h2>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {sessions.slice(0, 12).map(session => (
              <div key={`${session.bridge}:${session.name}`} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{session.bridge}/{session.name}</div>
                  <div className="list-item-sub">{session.session_id || "pending"} - {session.work_dir || "no workdir"}</div>
                  <div className="list-item-sub">last used {timeAgo(session.last_used_at)}</div>
                </div>
              </div>
            ))}
            {!sessions.length && <div className="empty small">No durable bridge sessions recorded yet.</div>}
          </div>
        </div>
      </section>

      <div>
        <BackgroundAgentLauncher compact />
      </div>
    </div>
  );
}

import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { useWsEvents } from "../lib/ws-provider";

export default function CognitionPage() {
  const queryClient = useQueryClient();
  const q = useQuery({ queryKey: ["cognition-summary"], queryFn: api.cognitionSummary });
  // Realtime: cognition summary reflects decisions, agent activity, and
  // session outcomes — invalidate when any of those change.
  useWsEvents({
    types: [
      "decision.emitted",
      "session.completed",
      "session.failed",
      "notification.new",
    ],
    onEvent: () => queryClient.invalidateQueries({ queryKey: ["cognition-summary"] }),
  });
  const data = q.data;
  const layers = data?.layers ?? [];
  const [selectedId, setSelectedId] = useState<string>("prana");

  const selected = useMemo(
    () => layers.find(layer => String(layer.id) === selectedId) ?? layers[0],
    [layers, selectedId],
  );

  return (
    <div className="page-grid">
      <div className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Cognition
          </div>
          <h1>{String(data?.current?.cognition_summary?.headline ?? "Expose the full Antahkarana workspace.")}</h1>
          <p>
            Track the current self-state, active goals, guardrails, memory effects, and the latest cognitive trace in one place.
          </p>
        </div>
        <div className="metrics-grid">
          {[
            { label: "Registered layers", value: data?.registered_layers.length ?? 0 },
            { label: "Active goals", value: data?.active_goals.length ?? 0 },
            { label: "Pending actions", value: data?.pending_actions.length ?? 0 },
            { label: "Uncertainty", value: data?.current?.uncertainty ?? "—" },
          ].map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{String(metric.value)}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="split-layout" style={{ gridColumn: "1 / -1", minHeight: 720 }}>
        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Layers</h2></div>
          <div className="card-body" style={{ flex: 1, overflow: "auto" }}>
            <div className="list-stack">
              {layers.map(layer => (
                <button
                  key={String(layer.id)}
                  className={`list-item interactive ${String(selected?.id) === String(layer.id) ? "selected" : ""}`}
                  onClick={() => setSelectedId(String(layer.id))}
                >
                  <div className="list-item-main">
                    <div className="list-item-title">{String(layer.name)} · {String(layer.label)}</div>
                    <div className="list-item-sub">{String(layer.influence)}</div>
                  </div>
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Current Run and Self-State</h2></div>
          <div style={{ flex: 1, overflow: "auto", padding: 16 }}>
            <div className="list-stack">
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Current focus</div>
                  <div className="list-item-sub">{String(data?.current?.focus_state?.focus_content ?? "No active focus topic.")}</div>
                </div>
                <span className="badge badge-info">{String(data?.current?.focus_state?.attention_state ?? "open")}</span>
              </div>
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Guardrails</div>
                  <div className="list-item-sub">{String(data?.current?.guardrail_status?.reason ?? "No active block.")}</div>
                </div>
                <span className={`badge badge-${String(data?.current?.guardrail_status?.state ?? "clear") === "blocked" ? "error" : "ok"}`}>
                  {String(data?.current?.guardrail_status?.state ?? "clear")}
                </span>
              </div>
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Identity</div>
                  <div className="list-item-sub">
                    {String(data?.identity?.name ?? "Unnamed self-model")}
                    {" · "}
                    {((data?.identity?.roles as string[] | undefined) ?? []).join(", ") || "No active roles"}
                  </div>
                </div>
                <span className="badge badge-info">{((data?.identity?.themes as string[] | undefined) ?? []).length} themes</span>
              </div>
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Reflection</div>
                  <div className="list-item-sub">
                    quality {String(data?.reflection?.quality ?? "—")} · coherence {String(data?.reflection?.coherence ?? "—")}
                  </div>
                </div>
                <span className="badge badge-info">{String(data?.reflection?.uncertainty ?? "—")} uncertainty</span>
              </div>
            </div>

            <div className="card" style={{ marginTop: 16 }}>
              <div className="card-header"><h2>{String(selected?.name ?? "Layer")} Details</h2></div>
              <div className="card-body">
                <div style={{ marginBottom: 10, color: "var(--text-muted)" }}>{String(selected?.influence ?? "")}</div>
                <pre className="json-block" style={{ margin: 0 }}>
                  {JSON.stringify(selected?.health ?? {}, null, 2)}
                </pre>
              </div>
            </div>
          </div>
        </div>

        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Trace and Interventions</h2></div>
          <div style={{ flex: 1, overflow: "auto", padding: 16 }}>
            <div className="list-stack">
              {((data?.pending_actions ?? []) as Array<Record<string, unknown>>).slice(0, 4).map((row, i) => (
                <div key={String(row.id ?? i)} className="list-item">
                  <div className="list-item-main">
                    <div className="list-item-title">{String(row.description ?? "Pending action")}</div>
                    <div className="list-item-sub">{String(row.due_date ?? "No due date")}</div>
                  </div>
                  <span className="badge badge-pending">{String(row.status ?? "pending")}</span>
                </div>
              ))}
              {((data?.regrets ?? []) as Array<Record<string, unknown>>).slice(0, 3).map((row, i) => (
                <div key={`regret-${i}`} className="list-item">
                  <div className="list-item-main">
                    <div className="list-item-title">{String(row.lesson ?? "Regret")}</div>
                    <div className="list-item-sub">{String(row.input_summary ?? "")}</div>
                  </div>
                  <span className="badge badge-error">regret</span>
                </div>
              ))}
            </div>
            <pre className="json-block" style={{ marginTop: 16 }}>
              {JSON.stringify(data?.trace ?? [], null, 2)}
            </pre>
          </div>
        </div>
      </div>
    </div>
  );
}

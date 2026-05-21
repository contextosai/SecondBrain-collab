import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { useWsEvents } from "../lib/ws-provider";
import type { CognitionLayer } from "../types";

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function asString(value: unknown, fallback = ""): string {
  const text = String(value ?? "").trim();
  return text || fallback;
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.map(item => String(item)).filter(Boolean) : [];
}

function statusLabel(value: unknown): string {
  return asString(value, "unknown").replace(/_/g, " ");
}

function layerName(layer?: CognitionLayer): string {
  return asString(layer?.display_name ?? layer?.name ?? layer?.id, "Layer");
}

function layerSubtitle(layer?: CognitionLayer): string {
  const label = asString(layer?.label);
  const status = statusLabel(layer?.source_status);
  return [label, status].filter(Boolean).join(" · ");
}

function metricValue(value: unknown, fallback = "—"): string {
  return value === null || value === undefined || value === "" ? fallback : String(value);
}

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
  const current = asRecord(data?.current);
  const cognitionSummary = asRecord(current.cognition_summary);
  const focusState = asRecord(current.focus_state);
  const guardrailStatus = asRecord(current.guardrail_status);
  const identity = asRecord(data?.identity);
  const reflection = asRecord(data?.reflection);

  const selected = useMemo(
    () => layers.find(layer => String(layer.id) === selectedId) ?? layers[0],
    [layers, selectedId],
  );
  const selectedHealth = asRecord(selected?.health);
  const selectedEvents = selected?.recent_events ?? [];

  return (
    <div className="page-grid">
      <div className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Cognition
          </div>
          <h1>{asString(cognitionSummary.headline, "Antahkarana runtime responsibility map.")}</h1>
          <p>
            Inspect source intake, focus, identity, goals, judgment, guardrails, outcome ledger, memory, witness audit, and pressure signals in one operator view.
          </p>
        </div>
        <div className="metrics-grid">
          {[
            { label: "Runtime surfaces", value: layers.length || data?.registered_layers.length || 0 },
            { label: "Active goals", value: data?.active_goals.length ?? 0 },
            { label: "Pending actions", value: data?.pending_actions.length ?? 0 },
            { label: "Audit uncertainty", value: current.uncertainty ?? "—" },
          ].map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{metricValue(metric.value)}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="split-layout" style={{ gridColumn: "1 / -1", minHeight: 720 }}>
        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Runtime Responsibilities</h2></div>
          <div className="card-body" style={{ flex: 1, overflow: "auto" }}>
            <div className="list-stack">
              {layers.map(layer => (
                <button
                  key={String(layer.id)}
                  className={`list-item interactive ${String(selected?.id) === String(layer.id) ? "selected" : ""}`}
                  onClick={() => setSelectedId(String(layer.id))}
                >
                  <div className="list-item-main">
                    <div className="list-item-title">{layerName(layer)}</div>
                    <div className="list-item-sub">{layerSubtitle(layer)}</div>
                  </div>
                  <span className="badge badge-info">{asString(layer.id)}</span>
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Current Run</h2></div>
          <div style={{ flex: 1, overflow: "auto", padding: 16 }}>
            <div className="list-stack">
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Focus / Dharana-Dhyana</div>
                  <div className="list-item-sub">{asString(focusState.focus_content, "No active focus topic.")}</div>
                </div>
                <span className="badge badge-info">{asString(focusState.attention_state, "open")}</span>
              </div>
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Guard / Viveka</div>
                  <div className="list-item-sub">{asString(guardrailStatus.reason, "No active block.")}</div>
                </div>
                <span className={`badge badge-${String(guardrailStatus.state ?? "clear") === "blocked" ? "error" : "ok"}`}>
                  {asString(guardrailStatus.state, "clear")}
                </span>
              </div>
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Identity / Ahamkara</div>
                  <div className="list-item-sub">
                    {asString(identity.name, "Unnamed identity frame")}
                    {" · "}
                    {asStringArray(identity.roles).join(", ") || "No active roles"}
                  </div>
                </div>
                <span className="badge badge-info">{asStringArray(identity.themes).length} themes</span>
              </div>
              <div className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">Witness/Sakshi Audit</div>
                  <div className="list-item-sub">
                    quality {metricValue(reflection.quality)} · coherence {metricValue(reflection.coherence)}
                  </div>
                </div>
                <span className="badge badge-info">{metricValue(reflection.uncertainty)} uncertainty</span>
              </div>
            </div>

            <div style={{ marginTop: 18 }}>
              <h2 style={{ marginBottom: 8 }}>{layerName(selected)}</h2>
              <div className="list-stack" style={{ marginBottom: 12 }}>
                <div className="list-item">
                  <div className="list-item-main">
                    <div className="list-item-title">{asString(selected?.label, "Runtime responsibility")}</div>
                    <div className="list-item-sub">{asString(selected?.runtime_responsibility ?? selected?.influence)}</div>
                  </div>
                  <span className="badge badge-info">{statusLabel(selected?.source_status)}</span>
                </div>
              </div>
              <pre className="json-block" style={{ margin: 0 }}>
                {JSON.stringify(selectedHealth, null, 2)}
              </pre>
              {selectedEvents.length > 0 ? (
                <div className="list-stack" style={{ marginTop: 12 }}>
                  {selectedEvents.slice(0, 3).map((event, i) => (
                    <div key={`${String(selected?.id)}-${i}`} className="list-item">
                      <div className="list-item-main">
                        <div className="list-item-title">{asString(event.kind, "layer event")}</div>
                        <div className="list-item-sub">
                          {asString(event.source_display_name ?? event.source, "source")}
                          {" -> "}
                          {asString(event.target_display_name ?? event.target, "target")}
                        </div>
                      </div>
                      <span className="badge badge-info">{metricValue(event.confidence)}</span>
                    </div>
                  ))}
                </div>
              ) : null}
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
                    <div className="list-item-title">{asString(row.description, "Pending action")}</div>
                    <div className="list-item-sub">{asString(row.due_date, "No due date")}</div>
                  </div>
                  <span className="badge badge-pending">{asString(row.status, "pending")}</span>
                </div>
              ))}
              {((data?.regrets ?? []) as Array<Record<string, unknown>>).slice(0, 3).map((row, i) => (
                <div key={`regret-${i}`} className="list-item">
                  <div className="list-item-main">
                    <div className="list-item-title">{asString(row.lesson, "Regret")}</div>
                    <div className="list-item-sub">{asString(row.input_summary)}</div>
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

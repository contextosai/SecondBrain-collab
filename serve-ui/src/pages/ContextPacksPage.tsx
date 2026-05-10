import { useEffect, useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import type { ContextPackDecisionRef, ContextPackDetail, ContextPackRelevantFact, ContextPackSummary } from "../types";

export default function ContextPacksPage() {
  const [params, setParams] = useSearchParams();
  const requestedPackId = params.get("pack")?.trim() ?? "";
  const packsQ = useQuery({ queryKey: ["context-packs"], queryFn: api.contextPacks });
  const packs = packsQ.data?.packs ?? [];

  useEffect(() => {
    if (requestedPackId || !packs.length) return;
    const nextParams = new URLSearchParams(params);
    nextParams.set("pack", packs[0].pack_id);
    setParams(nextParams, { replace: true });
  }, [packs, params, requestedPackId, setParams]);

  const selectedPackId = requestedPackId || packs[0]?.pack_id || null;
  const selectedSummary = useMemo(
    () => packs.find(pack => pack.pack_id === selectedPackId) ?? null,
    [packs, selectedPackId],
  );

  const detailQ = useQuery({
    queryKey: ["context-pack", selectedPackId],
    queryFn: async () => {
      const response = await api.contextPack(selectedPackId!);
      return response.pack;
    },
    enabled: Boolean(selectedPackId),
  });

  const metrics = useMemo(() => ({
    packs: packs.length,
    durableFacts: packs.reduce((total, pack) => total + pack.durable_fact_count, 0),
    openLoops: packs.reduce((total, pack) => total + pack.open_loop_count, 0),
    conflicts: packs.reduce((total, pack) => total + pack.conflict_count, 0),
  }), [packs]);

  function updateRoute(packId: string | null) {
    const nextParams = new URLSearchParams(params);
    const normalizedPackId = packId?.trim();
    if (normalizedPackId) nextParams.set("pack", normalizedPackId);
    else nextParams.delete("pack");
    setParams(nextParams, { replace: true });
  }

  return (
    <div className="page-grid">
      <div className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Context Packs
          </div>
          <h1>Inspect persisted working sets, decision context, and task scaffolds without leaving the shared workspace.</h1>
          <p>This surface is read-only for now. The native mac app still owns pack creation, import, export, and manual editing.</p>
        </div>
        <div className="metrics-grid">
          {[
            { label: "Packs", value: metrics.packs },
            { label: "Durable facts", value: metrics.durableFacts },
            { label: "Open loops", value: metrics.openLoops },
            { label: "Conflicts", value: metrics.conflicts },
          ].map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{metric.value}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="split-layout" style={{ gridColumn: "1 / -1", minHeight: 720 }}>
        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header">
            <h2>Saved Packs</h2>
          </div>
          <div className="card-body" style={{ flex: 1, overflow: "auto" }}>
            <div className="list-stack">
              {packs.map(pack => (
                <button
                  key={pack.pack_id}
                  className={`list-item interactive ${selectedPackId === pack.pack_id ? "selected" : ""}`}
                  onClick={() => updateRoute(pack.pack_id)}
                >
                  <div className="list-item-main">
                    <div className="list-item-title">{pack.intent}</div>
                    <div className="list-item-sub">
                      {formatTimestamp(pack.created_at)} - {pack.pack_strategy} - {pack.durable_fact_count} facts - {pack.open_loop_count} loops
                    </div>
                  </div>
                  <div className="list-item-sub">{pack.web_mode}</div>
                </button>
              ))}
              {!packs.length && !packsQ.isLoading && (
                <div className="empty">
                  <span className="empty-icon">[]</span>
                  No persisted context packs yet.
                </div>
              )}
            </div>
          </div>
        </div>

        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header">
            <h2>Pack Detail</h2>
          </div>
          <div style={{ flex: 1, overflow: "auto", padding: 16 }}>
            {detailQ.isLoading && selectedPackId ? (
              <div className="empty">
                <span className="empty-icon">...</span>
                Loading pack detail...
              </div>
            ) : detailQ.isError ? (
              <div className="empty">
                <span className="empty-icon">!</span>
                Unable to load the selected context pack.
              </div>
            ) : detailQ.data ? (
              <ContextPackDetailView pack={detailQ.data} summary={selectedSummary} />
            ) : (
              <div className="empty">
                <span className="empty-icon">[]</span>
                Select a pack to inspect its context, routing hints, and suggested plan.
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function ContextPackDetailView({
  pack,
  summary,
}: {
  pack: ContextPackDetail;
  summary: ContextPackSummary | null;
}) {
  return (
    <div style={{ display: "grid", gap: 16 }}>
      <div className="list-stack">
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">{pack.intent}</div>
            <div className="list-item-sub">
              {formatTimestamp(pack.created_at)} - {pack.pack_strategy} - {pack.web_mode} web mode
            </div>
          </div>
          <div className="list-item-sub">{pack.pack_id}</div>
        </div>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Routing hints</div>
            <div className="list-item-sub">
              {pack.routing_hints
                ? `${pack.routing_hints.suggested_agent ?? "no agent"} - ${pack.routing_hints.reason || "no rationale"}`
                : "No routing hints attached"}
            </div>
          </div>
        </div>
        <div className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">Policy controls</div>
            <div className="list-item-sub">
              {pack.allowed_actions.join(", ") || "No explicit actions"} - {pack.success_criteria.length} success criteria
            </div>
          </div>
        </div>
      </div>

      <div className="split-layout" style={{ minHeight: 420 }}>
        <div className="card" style={{ overflow: "hidden" }}>
          <div className="card-header"><h2>Durable Context</h2></div>
          <div className="card-body">
            <SectionList
              title={`Facts (${summary?.durable_fact_count ?? pack.durable_facts.length})`}
              rows={pack.durable_facts.map(fact => ({
                title: fact.category || fact.memory_id,
                body: fact.text,
                meta: fact.evidence_refs.join(", ") || "No explicit evidence refs",
              }))}
              empty="No durable facts captured."
            />
            <SectionList
              title={`Decisions (${summary?.decision_count ?? pack.prior_decisions.length})`}
              rows={pack.prior_decisions.map(decision => decisionRow(decision))}
              empty="No prior decisions captured."
            />
          </div>
        </div>

        <div className="card" style={{ overflow: "hidden" }}>
          <div className="card-header"><h2>Active Work</h2></div>
          <div className="card-body">
            <SectionList
              title={`Open loops (${summary?.open_loop_count ?? pack.open_loops.length})`}
              rows={pack.open_loops.map((loop, index) => ({
                title: `Loop ${index + 1}`,
                body: loop,
              }))}
              empty="No open loops tracked."
            />
            <SectionList
              title={`Suggested plan (${summary?.suggested_step_count ?? pack.suggested_plan.length})`}
              rows={pack.suggested_plan.map(step => ({
                title: step.title,
                body: step.dependencies.length
                  ? `Depends on ${step.dependencies.join(", ")}`
                  : "No dependencies",
                meta: `${step.risk_level} risk${step.tool_requirements.length ? ` - tools ${step.tool_requirements.join(", ")}` : ""}`,
              }))}
              empty="No suggested plan attached."
            />
          </div>
        </div>
      </div>

      <div className="split-layout" style={{ minHeight: 320 }}>
        <div className="card" style={{ overflow: "hidden" }}>
          <div className="card-header"><h2>Evidence</h2></div>
          <div className="card-body">
            <SectionList
              title={`Evidence (${summary?.evidence_count ?? pack.evidence.length})`}
              rows={pack.evidence.map(fact => relevantFactRow(fact))}
              empty="No evidence snippets attached."
            />
          </div>
        </div>

        <div className="card" style={{ overflow: "hidden" }}>
          <div className="card-header"><h2>Conflicts and Raw</h2></div>
          <div className="card-body">
            <SectionList
              title={`Conflicts (${summary?.conflict_count ?? pack.conflicts.length})`}
              rows={pack.conflicts.map(conflict => ({
                title: conflict.artifact_id || "Conflict",
                body: conflict.text,
                meta: `score ${conflict.score}`,
              }))}
              empty="No conflicts detected."
            />
            <pre className="json-block" style={{ marginTop: 16 }}>{JSON.stringify(pack, null, 2)}</pre>
          </div>
        </div>
      </div>
    </div>
  );
}

function SectionList({
  title,
  rows,
  empty,
}: {
  title: string;
  rows: Array<{ title: string; body: string; meta?: string }>;
  empty: string;
}) {
  return (
    <div style={{ display: "grid", gap: 12, marginBottom: 16 }}>
      <div className="muted" style={{ fontSize: "0.78rem", textTransform: "uppercase", letterSpacing: "0.06em" }}>{title}</div>
      {rows.length ? rows.map((row, index) => (
        <div key={`${title}-${index}`} className="list-item">
          <div className="list-item-main">
            <div className="list-item-title">{row.title}</div>
            <div className="list-item-sub">{row.body}</div>
            {row.meta ? (
              <div className="list-item-sub" style={{ marginTop: 6 }}>{row.meta}</div>
            ) : null}
          </div>
        </div>
      )) : (
        <div className="empty">
          <span className="empty-icon">[]</span>
          {empty}
        </div>
      )}
    </div>
  );
}

function decisionRow(decision: ContextPackDecisionRef) {
  return {
    title: decision.title || decision.decision_id,
    body: decision.rationale || "No rationale captured.",
    meta: decision.source_path || undefined,
  };
}

function relevantFactRow(fact: ContextPackRelevantFact) {
  return {
    title: `${fact.path} - ${fact.anchor}`,
    body: fact.text,
    meta: `score ${fact.score}`,
  };
}

function formatTimestamp(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

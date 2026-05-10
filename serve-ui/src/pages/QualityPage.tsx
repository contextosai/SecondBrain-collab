import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { StatusBadge } from "../components/StatusBadge";
import { useWsEvents } from "../lib/ws-provider";

function pct(value: number | null | undefined) {
  if (value == null || Number.isNaN(value)) return "—";
  return `${Math.round(value * 100)}%`;
}

function num(value: number | null | undefined) {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toFixed(2);
}

export default function QualityPage() {
  const [params, setParams] = useSearchParams();
  const queryClient = useQueryClient();
  const summaryQ = useQuery({ queryKey: ["quality-summary"], queryFn: api.qualitySummary });
  const runsQ = useQuery({ queryKey: ["quality-runs"], queryFn: api.qualityRuns });
  const suitesQ = useQuery({ queryKey: ["quality-suites"], queryFn: api.qualitySuites });
  // Realtime: new runs / completions / decisions invalidate the relevant query.
  useWsEvents({
    types: [
      "session.completed",
      "session.failed",
      "decision.emitted",
    ],
    onEvent: () => {
      queryClient.invalidateQueries({ queryKey: ["quality-runs"] });
      queryClient.invalidateQueries({ queryKey: ["quality-summary"] });
    },
  });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const requestedRunId = params.get("run")?.trim() ?? "";

  useEffect(() => {
    if (requestedRunId) {
      if (selectedId !== requestedRunId) setSelectedId(requestedRunId);
      return;
    }
    if (!selectedId && runsQ.data?.runs?.length) {
      const firstRunId = runsQ.data.runs[0].quality_run_id;
      setSelectedId(firstRunId);
      const nextParams = new URLSearchParams(params);
      nextParams.set("run", firstRunId);
      setParams(nextParams, { replace: true });
    }
  }, [params, requestedRunId, runsQ.data, selectedId, setParams]);

  const detailQ = useQuery({
    queryKey: ["quality-run", selectedId],
    queryFn: () => api.qualityRun(selectedId!),
    enabled: Boolean(selectedId),
  });

  const selected = detailQ.data?.summary;
  function selectRun(runId: string) {
    const nextParams = new URLSearchParams(params);
    nextParams.set("run", runId);
    setParams(nextParams, { replace: true });
  }
  const metricCards = useMemo(() => ([
    { label: "Overall", value: num(summaryQ.data?.cards.overall_score) },
    { label: "Gate", value: String(summaryQ.data?.cards.gate ?? "—") },
    { label: "Failure rate", value: pct(summaryQ.data?.cards.failure_rate) },
    { label: "p95 latency", value: summaryQ.data?.cards.p95_latency_ms != null ? `${summaryQ.data.cards.p95_latency_ms}ms` : "—" },
  ]), [summaryQ.data]);

  return (
    <div className="page-grid">
      <div className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Eval Cockpit
          </div>
          <h1>{String(summaryQ.data?.latest_gate?.gate ?? "HITL")} is the current release gate.</h1>
          <p>
            Runtime traces, eval suites, grounded reasoning, autotune, and conversation improvement are joined here for regression triage.
          </p>
        </div>
        <div className="metrics-grid">
          {metricCards.map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{metric.value}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2>Gate Reasons</h2>
          <StatusBadge value={String(summaryQ.data?.latest_gate?.gate ?? "unknown")} />
        </div>
        <div className="card-body">
          <div className="list-stack">
            {(summaryQ.data?.latest_gate?.reasons ?? []).slice(0, 6).map((reason, index) => (
              <div key={`${reason}-${index}`} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{reason}</div>
                  <div className="list-item-sub">
                    failure {pct(summaryQ.data?.latest_gate?.failure_rate)} · blocked {pct(summaryQ.data?.latest_gate?.blocked_rate)}
                  </div>
                </div>
              </div>
            ))}
            {!summaryQ.data?.latest_gate?.reasons?.length && (
              <div className="empty"><span className="empty-icon">✓</span>No gate reasons reported.</div>
            )}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2>Top Regressions</h2>
          <span className="muted" style={{ fontSize: "0.8rem" }}>{summaryQ.data?.counts.regressions ?? 0}</span>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {(summaryQ.data?.top_regressions ?? []).slice(0, 6).map((item, index) => (
              <div key={String(item.id ?? index)} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{String(item.title ?? item.id ?? "Regression")}</div>
                  <div className="list-item-sub">
                    {String(item.kind ?? "run")} · {String(item.route ?? item.lane ?? item.task_family ?? "global")}
                  </div>
                </div>
                <StatusBadge value={String(item.status ?? "unknown")} />
              </div>
            ))}
            {!summaryQ.data?.top_regressions?.length && (
              <div className="empty"><span className="empty-icon">✓</span>No active regressions ranked yet.</div>
            )}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2>Coverage Matrix</h2>
          <span className="muted" style={{ fontSize: "0.8rem" }}>{summaryQ.data?.counts.coverage_gaps ?? 0} gaps</span>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {(summaryQ.data?.coverage ?? []).map(row => (
              <div key={`${row.surface}:${row.route_or_lane}`} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{row.surface} · {row.route_or_lane}</div>
                  <div className="list-item-sub">{row.source_of_truth}</div>
                </div>
                <span className={`badge badge-${row.coverage_gap ? "error" : "ok"}`}>
                  {row.coverage_gap ? "gap" : "covered"}
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="split-layout" style={{ gridColumn: "1 / -1", minHeight: 760 }}>
        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header">
            <h2>Quality Runs</h2>
            <span className="muted" style={{ fontSize: "0.8rem" }}>{runsQ.data?.runs.length ?? 0}</span>
          </div>
          <div className="card-body" style={{ flex: 1, overflow: "auto" }}>
            <div className="list-stack">
              {(runsQ.data?.runs ?? []).map(run => (
                <button
                  key={run.quality_run_id}
                  className={`list-item interactive ${selectedId === run.quality_run_id ? "selected" : ""}`}
                  onClick={() => selectRun(run.quality_run_id)}
                >
                  <div className="list-item-main">
                    <div className="list-item-title">{run.title}</div>
                    <div className="list-item-sub">
                      {run.ref.source_kind} · {run.ref.route ?? run.ref.lane ?? run.ref.trace_id ?? run.latest_update}
                    </div>
                  </div>
                  <div style={{ display: "grid", gap: 6, justifyItems: "end" }}>
                    <StatusBadge value={run.status} />
                    <span className="badge badge-info">{num(run.overall_score)}</span>
                  </div>
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Run Detail</h2></div>
          <div style={{ flex: 1, overflow: "auto", padding: 16 }}>
            {selected ? (
              <div className="list-stack">
                <div className="list-item">
                  <div className="list-item-main">
                    <div className="list-item-title">{selected.title}</div>
                    <div className="list-item-sub">{selected.subtitle || "Unified quality summary"}</div>
                  </div>
                  <StatusBadge value={selected.gate ?? selected.status} />
                </div>

                <div className="metrics-grid">
                  <div className="metric">
                    <div className="metric-label">Score</div>
                    <div className="metric-value">{num(selected.overall_score)}</div>
                  </div>
                  <div className="metric">
                    <div className="metric-label">Faithfulness</div>
                    <div className="metric-value">{num(selected.dimensions.faithfulness)}</div>
                  </div>
                  <div className="metric">
                    <div className="metric-label">Retrieval</div>
                    <div className="metric-value">{num(selected.dimensions.retrieval_quality)}</div>
                  </div>
                  <div className="metric">
                    <div className="metric-label">Latency p95</div>
                    <div className="metric-value">
                      {selected.dimensions.latency_p95_ms != null ? `${Math.round(selected.dimensions.latency_p95_ms)}ms` : "—"}
                    </div>
                  </div>
                </div>

                <div className="card">
                  <div className="card-header"><h2>Drill Down</h2></div>
                  <div className="card-body">
                    <div className="flex-row" style={{ gap: 8, flexWrap: "wrap" }}>
                      {selected.ref.session_id && (
                        <Link className="btn btn-ghost btn-sm" to={`/conversations/${selected.ref.session_id}`}>
                          Open session
                        </Link>
                      )}
                      {selected.ref.trace_id && (
                        <Link className="btn btn-ghost btn-sm" to={`/quality?run=${encodeURIComponent(`trace:${selected.ref.trace_id}`)}`}>
                          Open trace
                        </Link>
                      )}
                      {selected.ref.run_id && (
                        <Link className="btn btn-ghost btn-sm" to={`/quality?run=${encodeURIComponent(selected.quality_run_id)}`}>
                          Open run
                        </Link>
                      )}
                    </div>
                  </div>
                </div>

                <div className="card">
                  <div className="card-header"><h2>Signals</h2></div>
                  <div className="card-body">
                    <div className="list-stack">
                      <div className="list-item">
                        <div className="list-item-main">
                          <div className="list-item-title">Source kinds</div>
                          <div className="list-item-sub">{selected.source_kinds.join(", ") || "—"}</div>
                        </div>
                        <span className="badge badge-info">{selected.signal_count} signals</span>
                      </div>
                      <div className="list-item">
                        <div className="list-item-main">
                          <div className="list-item-title">Timeline counts</div>
                          <div className="list-item-sub">
                            {selected.event_count} events · {selected.tool_call_count} tool calls · {selected.approvals_count} approvals
                          </div>
                        </div>
                      </div>
                      <div className="list-item">
                        <div className="list-item-main">
                          <div className="list-item-title">Regression flags</div>
                          <div className="list-item-sub">{selected.regression_flags.join(", ") || "No regression flags"}</div>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>

                {!!detailQ.data?.eval_outcomes?.length && (
                  <div className="card">
                    <div className="card-header"><h2>Eval Outcomes</h2></div>
                    <div className="card-body">
                      <div className="list-stack">
                        {detailQ.data.eval_outcomes.map((item, index) => (
                          <div key={String(item.signal_id ?? index)} className="list-item">
                            <div className="list-item-main">
                              <div className="list-item-title">{String(item.name ?? "eval")}</div>
                              <div className="list-item-sub">{String(item.metadata?.label ?? item.status ?? "")}</div>
                            </div>
                            <span className="badge badge-info">{num(Number(item.score ?? 0))}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                )}

                {!!detailQ.data?.suite && (
                  <div className="card">
                    <div className="card-header"><h2>Suite Artifact</h2></div>
                    <div className="card-body">
                      {"cases" in detailQ.data.suite ? (
                        <div className="list-stack">
                          {((detailQ.data.suite.cases as Array<Record<string, unknown>>) ?? []).slice(0, 8).map((item, index) => (
                            <div key={String(item.case_id ?? index)} className="list-item">
                              <div className="list-item-main">
                                <div className="list-item-title">{String(item.case_id ?? "case")}</div>
                                <div className="list-item-sub">{String(item.status ?? "")}</div>
                              </div>
                              <StatusBadge value={String(item.status ?? "unknown")} />
                            </div>
                          ))}
                        </div>
                      ) : (
                        <pre className="json-block" style={{ margin: 0 }}>
                          {JSON.stringify(detailQ.data.suite, null, 2)}
                        </pre>
                      )}
                    </div>
                  </div>
                )}

                {!!detailQ.data?.improvement && (
                  <div className="card">
                    <div className="card-header"><h2>Improvement</h2></div>
                    <div className="card-body">
                      <pre className="json-block" style={{ margin: 0 }}>
                        {JSON.stringify(detailQ.data.improvement, null, 2)}
                      </pre>
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="empty"><span className="empty-icon">◎</span>Select a quality run to inspect.</div>
            )}
          </div>
        </div>
      </div>

      <div className="card" style={{ gridColumn: "1 / -1" }}>
        <div className="card-header">
          <h2>Suite Health</h2>
          <span className="muted" style={{ fontSize: "0.8rem" }}>{suitesQ.data?.suites.length ?? 0}</span>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {(suitesQ.data?.suites ?? []).map(suite => (
              <div key={suite.suite_id} className="list-item">
                <div className="list-item-main">
                  <div className="list-item-title">{suite.suite_name}</div>
                  <div className="list-item-sub">
                    {suite.family} · {suite.coverage_targets.join(", ") || "global"} · {suite.passed}/{suite.total} passing
                  </div>
                </div>
                <div style={{ display: "grid", gap: 6, justifyItems: "end" }}>
                  <StatusBadge value={suite.status} />
                  <span className="badge badge-info">{num(suite.avg_score)}</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

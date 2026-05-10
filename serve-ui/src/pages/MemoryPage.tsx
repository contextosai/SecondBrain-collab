import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { StatusBadge } from "../components/StatusBadge";
import { WorkspaceNotice } from "../components/WorkspaceNotice";
import { useToast } from "../components/Toast";

type TierKey = "long_term" | "working_memory" | "episodes" | "episodic_events";
type Row = Record<string, unknown>;
type MemoryData = Partial<Record<TierKey, Row[]>> & {
  review_queue?: Row[];
  stats?: Row;
};

const TIERS: Array<{ key: TierKey; label: string; shortLabel: string }> = [
  { key: "long_term", label: "Durable memory", shortLabel: "Durable" },
  { key: "working_memory", label: "Working memory", shortLabel: "Working" },
  { key: "episodes", label: "Episodes", shortLabel: "Episodes" },
  { key: "episodic_events", label: "Timeline", shortLabel: "Timeline" },
];

const RESOLVED_REVIEW_STATUSES = new Set(["applied", "rejected"]);

export default function MemoryPage() {
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const [params, setParams] = useSearchParams();
  const [tier, setTier] = useState<TierKey>("long_term");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draftContent, setDraftContent] = useState("");
  const [reviewRationale, setReviewRationale] = useState("");

  const memQ = useQuery({ queryKey: ["memory"], queryFn: api.memory });
  const memory = memQ.data as MemoryData | undefined;
  const requestedTier = params.get("tier")?.trim() ?? "";
  const requestedItemId = params.get("item")?.trim() ?? "";
  const selectedReviewId = params.get("review")?.trim() || null;
  const reviews = memory?.review_queue ?? [];
  const actionableReviews = reviews.filter(row => !RESOLVED_REVIEW_STATUSES.has(reviewStatus(row)));

  const reviewDetailQ = useQuery({
    queryKey: ["memory-review", selectedReviewId],
    queryFn: async () => (await api.memoryReview(selectedReviewId!)).proposal,
    enabled: Boolean(selectedReviewId && !reviews.some(row => reviewId(row) === selectedReviewId)),
  });
  const selectedReview = selectedReviewId
    ? reviews.find(row => reviewId(row) === selectedReviewId) ?? reviewDetailQ.data ?? null
    : null;

  const rows = useMemo(
    () => (memory?.[tier] ?? []),
    [memory, tier],
  );
  const selected = useMemo(() => {
    if (!selectedId || selectedReviewId) return null;
    return rows.find(row => memoryRowId(row) === selectedId) ?? null;
  }, [rows, selectedId, selectedReviewId]);

  const counts = {
    long_term: memory?.long_term?.length ?? 0,
    working_memory: memory?.working_memory?.length ?? 0,
    episodes: memory?.episodes?.length ?? 0,
    episodic_events: memory?.episodic_events?.length ?? 0,
    review_queue: actionableReviews.length,
  };

  const redactMut = useMutation({
    mutationFn: (id: string) => api.redactMemory(id),
    onSuccess: () => {
      addToast("Memory entry redacted", "success");
      queryClient.invalidateQueries({ queryKey: ["memory"] });
    },
  });
  const updateMut = useMutation({
    mutationFn: (body: unknown) => api.updateMemory(body),
    onSuccess: () => {
      addToast("Memory updated", "success");
      queryClient.invalidateQueries({ queryKey: ["memory"] });
    },
  });
  const approveReviewMut = useMutation({
    mutationFn: ({ proposalId, apply }: { proposalId: string; apply: boolean }) =>
      api.approveMemoryReview(proposalId, {
        reviewer: "operator",
        rationale: reviewRationale.trim() || null,
        apply,
      }),
    onSuccess: (_, variables) => {
      addToast(variables.apply ? "Memory approved and applied" : "Memory review approved", "success");
      setReviewRationale("");
      invalidateReviews();
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Memory review approval failed", "error"),
  });
  const rejectReviewMut = useMutation({
    mutationFn: (proposalId: string) =>
      api.rejectMemoryReview(proposalId, {
        reviewer: "operator",
        rationale: reviewRationale.trim() || null,
      }),
    onSuccess: () => {
      addToast("Memory review rejected", "info");
      setReviewRationale("");
      invalidateReviews();
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Memory review rejection failed", "error"),
  });
  const applyReviewMut = useMutation({
    mutationFn: (proposalId: string) => api.applyMemoryReview(proposalId),
    onSuccess: () => {
      addToast("Approved memory applied", "success");
      invalidateReviews();
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Memory apply failed", "error"),
  });

  useEffect(() => {
    const normalizedTier = isTierKey(requestedTier) ? requestedTier : null;
    const normalizedItemId = selectedReviewId ? null : requestedItemId || null;
    const resolved = findMemorySelection(memory, normalizedItemId);

    if (resolved?.tier && tier !== resolved.tier) {
      setTier(resolved.tier);
    } else if (!resolved && normalizedTier && tier !== normalizedTier) {
      setTier(normalizedTier);
    }

    if (selectedId !== normalizedItemId) {
      setSelectedId(normalizedItemId);
    }

    setDraftContent(resolved ? readDraftContent(resolved.row) : "");
  }, [memory, requestedItemId, requestedTier, selectedId, selectedReviewId, tier]);

  function invalidateReviews() {
    queryClient.invalidateQueries({ queryKey: ["memory"] });
    queryClient.invalidateQueries({ queryKey: ["memory-review", selectedReviewId] });
    queryClient.invalidateQueries({ queryKey: ["bootstrap"] });
  }

  function updateRoute(next: { tier?: TierKey | null; item?: string | null; review?: string | null }) {
    const nextParams = new URLSearchParams(params);
    if (next.review) {
      nextParams.set("review", next.review);
      nextParams.delete("item");
    } else if (next.review === null) {
      nextParams.delete("review");
    }

    if (next.tier) nextParams.set("tier", next.tier);
    else if (next.tier === null) nextParams.delete("tier");

    if (next.item) {
      nextParams.set("item", next.item.trim());
      nextParams.delete("review");
    } else if (next.item === null) {
      nextParams.delete("item");
    }

    setParams(nextParams, { replace: true });
  }

  function redactSelected(memoryId: string) {
    if (!window.confirm(`Redact memory entry ${memoryId}? This replaces its content locally.`)) return;
    redactMut.mutate(memoryId);
  }

  const busyReview = approveReviewMut.isPending || rejectReviewMut.isPending || applyReviewMut.isPending;

  return (
    <div className="memory-page">
      <section className="memory-header">
        <div>
          <div className="section-eyebrow">Memory</div>
          <h1>Review proposed memories, then inspect the store.</h1>
          <p>Pending reviews are the primary workflow; raw store state is tucked behind diagnostics.</p>
        </div>
        <div className="memory-summary-strip" aria-label="Memory summary">
          {[
            ["Review", counts.review_queue],
            ["Durable", counts.long_term],
            ["Working", counts.working_memory],
            ["Timeline", counts.episodic_events],
          ].map(([label, value]) => (
            <div key={String(label)} className={label === "Review" && Number(value) > 0 ? "tone-warn" : ""}>
              <span>{label}</span>
              <strong>{String(value)}</strong>
            </div>
          ))}
        </div>
      </section>

      {memQ.isError && (
        <WorkspaceNotice title="Memory store is unavailable" tone="error">
          Start or reconnect the local daemon, then retry this workspace.
        </WorkspaceNotice>
      )}

      <div className="memory-layout">
        <section className="card memory-rail">
          <div className="card-header">
            <h2>Pending Review</h2>
            <span className={`badge ${actionableReviews.length ? "badge-pending" : "badge-ok"}`}>
              {actionableReviews.length}
            </span>
          </div>
          <div className="memory-review-list">
            {actionableReviews.length ? actionableReviews.slice(0, 6).map((row, index) => (
              <button
                key={reviewId(row) || index}
                type="button"
                className={`memory-review-row ${selectedReviewId === reviewId(row) ? "selected" : ""}`}
                onClick={() => updateRoute({ review: reviewId(row) })}
              >
                <div>
                  <strong>{reviewTitle(row)}</strong>
                  <span>{reviewItems(row).length} proposed writes - {String(row.surface ?? "memory")}</span>
                </div>
                <StatusBadge value={reviewStatus(row)} />
              </button>
            )) : (
              <div className="empty small">No pending memory reviews.</div>
            )}
          </div>

          <div className="memory-tier-switcher" aria-label="Memory tiers">
            {TIERS.map(item => (
              <button
                key={item.key}
                className={tier === item.key && !selectedReviewId ? "active" : ""}
                onClick={() => updateRoute({ tier: item.key, item: null, review: null })}
              >
                <span>{item.shortLabel}</span>
                <strong>{String(memory?.[item.key]?.length ?? 0)}</strong>
              </button>
            ))}
          </div>

          <div className="memory-card-list">
            {rows.map((row, i) => {
              const id = memoryRowId(row) || String(i);
              return (
                <button
                  key={id}
                  className={`memory-card-row ${selectedId === id && !selectedReviewId ? "selected" : ""}`}
                  onClick={() => updateRoute({ tier, item: id, review: null })}
                >
                  <div>
                    <strong>{memoryRowTitle(row)}</strong>
                    <span>{memoryRowSubtitle(row)}</span>
                  </div>
                  <StatusBadge value={String(row.status ?? row.memory_kind ?? "stored")} />
                </button>
              );
            })}
            {!rows.length && (
              <div className="empty small">No entries in this tier.</div>
            )}
          </div>
        </section>

        <section className="card memory-workspace">
          {reviewDetailQ.isLoading && selectedReviewId ? (
            <div className="empty">Loading memory review.</div>
          ) : selectedReview ? (
            <MemoryReviewDetail
              review={selectedReview}
              rationale={reviewRationale}
              setRationale={setReviewRationale}
              pending={busyReview}
              onApproveApply={() => approveReviewMut.mutate({ proposalId: reviewId(selectedReview), apply: true })}
              onApprove={() => approveReviewMut.mutate({ proposalId: reviewId(selectedReview), apply: false })}
              onReject={() => rejectReviewMut.mutate(reviewId(selectedReview))}
              onApply={() => applyReviewMut.mutate(reviewId(selectedReview))}
            />
          ) : selected ? (
            <MemoryDetail
              row={selected}
              draftContent={draftContent}
              setDraftContent={setDraftContent}
              updating={updateMut.isPending}
              redacting={redactMut.isPending}
              onSave={() => updateMut.mutate({ memory_id: selected.memory_id, content: draftContent })}
              onTogglePin={() => updateMut.mutate({ memory_id: selected.memory_id, pinned: !selected.pinned })}
              onMarkOutdated={() => updateMut.mutate({ memory_id: selected.memory_id, status: "deprecated" })}
              onRedact={() => redactSelected(String(selected.memory_id))}
            />
          ) : (
            <div className="empty">
              Select a pending review or memory entry to inspect the detail workflow.
            </div>
          )}
        </section>

        <aside className="card memory-governance">
          <div className="card-header"><h2>Governance</h2></div>
          <div className="memory-governance-body">
            <div className="kv-grid compact">
              <KV label="Durable">{String(counts.long_term)}</KV>
              <KV label="Working">{String(counts.working_memory)}</KV>
              <KV label="Episodes">{String(counts.episodes)}</KV>
              <KV label="Pending">{String(counts.review_queue)}</KV>
            </div>
            <section className="detail-section">
              <h3>Review Flow</h3>
              <ol className="memory-flow-list">
                <li>Inspect proposed statements and provenance.</li>
                <li>Check contradictions before applying durable writes.</li>
                <li>Approve once, approve and apply, or reject with rationale.</li>
              </ol>
            </section>
            <details className="diagnostic-details">
              <summary>Memory store stats</summary>
              <pre className="json-block">{JSON.stringify(memory?.stats ?? {}, null, 2)}</pre>
            </details>
          </div>
        </aside>
      </div>
    </div>
  );
}

function MemoryReviewDetail({
  review,
  rationale,
  setRationale,
  pending,
  onApproveApply,
  onApprove,
  onReject,
  onApply,
}: {
  review: Row;
  rationale: string;
  setRationale: (value: string) => void;
  pending: boolean;
  onApproveApply: () => void;
  onApprove: () => void;
  onReject: () => void;
  onApply: () => void;
}) {
  const status = reviewStatus(review);
  const items = reviewItems(review);
  const contradictions = reviewContradictions(review);
  const appliedIds = asStringList(review.applied_memory_ids);
  const done = RESOLVED_REVIEW_STATUSES.has(status);
  const canApply = status === "approved";

  return (
    <div className="memory-detail">
      <div className="memory-detail-head">
        <div>
          <div className="section-eyebrow">Pending Review</div>
          <h2>{reviewTitle(review)}</h2>
          <p>{String(review.rationale ?? review.decision_right ?? "Review proposed durable-memory writes before they enter recall.")}</p>
        </div>
        <StatusBadge value={status} />
      </div>

      <div className="memory-review-steps" aria-label="Memory review workflow">
        <div className="active"><strong>1</strong><span>Proposed writes</span></div>
        <div className={contradictions.length ? "warn" : "active"}><strong>2</strong><span>Contradictions</span></div>
        <div className={done ? "active" : ""}><strong>3</strong><span>Decision</span></div>
      </div>

      <section className="detail-section">
        <h3>Proposed Memory Writes</h3>
        <div className="memory-statement-list">
          {items.map((item, index) => (
            <article key={`${String(item.statement ?? "statement")}-${index}`} className="memory-statement">
              <div>
                <strong>{String(item.statement ?? "No statement text recorded.")}</strong>
                <span>
                  {String(item.memory_type ?? "memory")} - confidence {String(item.confidence ?? "-")}
                </span>
              </div>
              <div className="memory-chip-row">
                {String(item.scope ?? "") && <span>{String(item.scope)}</span>}
                {item.requires_user_approval ? <span>approval required</span> : <span>auto-applicable</span>}
                {asStringList(item.provenance).slice(0, 2).map(ref => <span key={ref}>{ref}</span>)}
              </div>
            </article>
          ))}
          {!items.length && <div className="empty small">No proposed write items were recorded.</div>}
        </div>
      </section>

      {contradictions.length > 0 && (
        <section className="detail-section">
          <h3>Contradictions</h3>
          <div className="memory-statement-list">
            {contradictions.map((row, index) => (
              <article key={index} className="memory-statement tone-warn">
                <strong>{String(row.reason ?? row.statement ?? "Potential contradiction")}</strong>
                <span>{String(row.memory_id ?? row.category ?? "existing memory")}</span>
              </article>
            ))}
          </div>
        </section>
      )}

      <section className="detail-section">
        <h3>Decision Rationale</h3>
        <textarea
          value={rationale}
          onChange={event => setRationale(event.target.value)}
          rows={4}
          placeholder="Optional note for the approval log"
          disabled={done}
        />
      </section>

      <div className="memory-action-bar">
        {status === "approved" && (
          <button className="btn btn-primary" disabled={pending} onClick={onApply}>
            Apply approved memory
          </button>
        )}
        {status === "pending_review" && (
          <>
            <button className="btn btn-primary" disabled={pending} onClick={onApproveApply}>
              Approve and apply
            </button>
            <button className="btn btn-ghost" disabled={pending} onClick={onApprove}>
              Approve only
            </button>
            <button className="btn btn-danger" disabled={pending} onClick={onReject}>
              Reject
            </button>
          </>
        )}
        {done && (
          <span className="memory-action-note">
            {status === "applied" ? `${appliedIds.length} memory entries applied.` : "Review was rejected."}
          </span>
        )}
      </div>

      <details className="diagnostic-details">
        <summary>Raw review proposal</summary>
        <pre className="json-block">{JSON.stringify(review, null, 2)}</pre>
      </details>
    </div>
  );
}

function MemoryDetail({
  row,
  draftContent,
  setDraftContent,
  updating,
  redacting,
  onSave,
  onTogglePin,
  onMarkOutdated,
  onRedact,
}: {
  row: Row;
  draftContent: string;
  setDraftContent: (value: string) => void;
  updating: boolean;
  redacting: boolean;
  onSave: () => void;
  onTogglePin: () => void;
  onMarkOutdated: () => void;
  onRedact: () => void;
}) {
  const editable = "memory_id" in row;
  return (
    <div className="memory-detail">
      <div className="memory-detail-head">
        <div>
          <div className="section-eyebrow">Memory Detail</div>
          <h2>{memoryRowTitle(row)}</h2>
          <p>kind {String(row.memory_kind ?? "memory")} - confidence {String(row.confidence ?? "-")}</p>
        </div>
        <StatusBadge value={String(row.status ?? "active")} />
      </div>

      <div className="memory-content-panel">
        {String(row.content ?? row.summary ?? "No memory content recorded.")}
      </div>

      <div className="kv-grid">
        <KV label="Source refs">{formatList(asStringList(row.source_refs), "No explicit source refs")}</KV>
        <KV label="Conflicts">{formatList(asStringList(row.conflicts_with), "No known contradictions")}</KV>
        <KV label="Last reinforced">{String(row.last_reinforced_at ?? "-")}</KV>
        <KV label="Pinned">{row.pinned ? "yes" : "no"}</KV>
      </div>

      {editable && (
        <section className="detail-section">
          <h3>Correction</h3>
          <textarea
            value={draftContent}
            onChange={event => setDraftContent(event.target.value)}
            rows={7}
          />
          <div className="memory-action-bar">
            <button className="btn btn-primary" onClick={onSave} disabled={updating}>
              Save correction
            </button>
            <button className="btn btn-ghost" onClick={onTogglePin} disabled={updating}>
              {row.pinned ? "Unpin" : "Pin"}
            </button>
            <button className="btn btn-ghost" onClick={onMarkOutdated} disabled={updating}>
              Mark outdated
            </button>
            <button className="btn btn-danger" onClick={onRedact} disabled={redacting}>
              Redact
            </button>
          </div>
        </section>
      )}

      <details className="diagnostic-details">
        <summary>Raw memory payload</summary>
        <pre className="json-block">{JSON.stringify(row, null, 2)}</pre>
      </details>
    </div>
  );
}

function KV({ label, children }: { label: string; children: string }) {
  return (
    <div className="kv-item">
      <span>{label}</span>
      <strong>{children}</strong>
    </div>
  );
}

function isTierKey(value: string): value is TierKey {
  return TIERS.some(item => item.key === value);
}

function asStringList(value: unknown): string[] {
  return Array.isArray(value) ? value.map(item => String(item ?? "").trim()).filter(Boolean) : [];
}

function asRecordList(value: unknown): Row[] {
  return Array.isArray(value)
    ? value.filter((item): item is Row => Boolean(item) && typeof item === "object" && !Array.isArray(item))
    : [];
}

function formatList(values: string[], fallback: string) {
  return values.length ? values.join(", ") : fallback;
}

function memoryRowId(row: Row) {
  return String(row.memory_id ?? row.episode_id ?? row.event_id ?? row.key ?? "");
}

function memoryRowTitle(row: Row) {
  return String(row.title ?? row.summary ?? row.key ?? "Memory");
}

function memoryRowSubtitle(row: Row) {
  return String(row.summary ?? row.content ?? row.memory_kind ?? "No summary recorded.");
}

function readDraftContent(row: Row) {
  return String(row.content ?? row.summary ?? "");
}

function reviewId(row: Row) {
  return String(row.proposal_id ?? "");
}

function reviewStatus(row: Row) {
  return String(row.status ?? "pending_review");
}

function reviewTitle(row: Row) {
  return String(row.task_id ?? row.proposal_id ?? "Memory review proposal");
}

function reviewItems(row: Row) {
  return asRecordList(row.items);
}

function reviewContradictions(row: Row) {
  const metadata = row.metadata && typeof row.metadata === "object" && !Array.isArray(row.metadata)
    ? row.metadata as Row
    : {};
  return asRecordList(metadata.contradictions);
}

function findMemorySelection(
  memory: MemoryData | undefined,
  itemId: string | null,
): { tier: TierKey; row: Row } | null {
  if (!memory || !itemId) return null;
  for (const tier of TIERS) {
    const rows = memory[tier.key] ?? [];
    const row = rows.find(candidate => memoryRowId(candidate) === itemId);
    if (row) return { tier: tier.key, row };
  }
  return null;
}

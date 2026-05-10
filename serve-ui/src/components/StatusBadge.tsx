const MAP: Record<string, string> = {
  ready: "badge-ok", ok: "badge-ok",
  completed: "badge-ok", approved: "badge-ok", success: "badge-ok", active: "badge-ok",
  pending: "badge-pending", running: "badge-pending", warming: "badge-pending", attention: "badge-pending", degraded: "badge-pending",
  error: "badge-error", failed: "badge-error",
  denied: "badge-error", missing: "badge-error", stale: "badge-unknown", unknown: "badge-unknown",
};

export function StatusBadge({ value, label }: { value: string | null | undefined; label?: string }) {
  const v = String(value ?? "unknown").toLowerCase();
  const cls = MAP[v] ?? "badge-unknown";
  return <span className={`badge ${cls}`}>{label ?? v}</span>;
}

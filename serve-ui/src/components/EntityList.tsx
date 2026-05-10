import type { ReactNode } from "react";
import { StatusBadge } from "./StatusBadge";

export interface EntityListRow {
  id: string;
  title: ReactNode;
  subtitle?: ReactNode;
  status?: string;
  meta?: ReactNode;
}

export function EntityList({
  rows,
  selectedId,
  empty,
  onSelect,
}: {
  rows: EntityListRow[];
  selectedId?: string | null;
  empty: ReactNode;
  onSelect: (id: string) => void;
}) {
  if (!rows.length) {
    return <div className="empty">{empty}</div>;
  }
  return (
    <div className="list-stack">
      {rows.map(row => (
        <button
          key={row.id}
          type="button"
          className={`list-item interactive ${selectedId === row.id ? "selected" : ""}`}
          onClick={() => onSelect(row.id)}
        >
          <div className="list-item-main">
            <div className="list-item-title">{row.title}</div>
            {row.subtitle ? <div className="list-item-sub">{row.subtitle}</div> : null}
            {row.meta ? <div className="list-item-sub">{row.meta}</div> : null}
          </div>
          {row.status ? <StatusBadge value={row.status} /> : null}
        </button>
      ))}
    </div>
  );
}

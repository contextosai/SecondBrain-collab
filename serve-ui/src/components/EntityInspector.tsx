import type { ReactNode } from "react";

export function EntityInspector({
  title,
  subtitle,
  actions,
  children,
  empty,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
  empty?: ReactNode;
}) {
  return (
    <div className="entity-inspector">
      <div className="entity-inspector-head">
        <div>
          <h2>{title}</h2>
          {subtitle ? <div className="muted">{subtitle}</div> : null}
        </div>
        {actions ? <div className="entity-inspector-actions">{actions}</div> : null}
      </div>
      <div className="entity-inspector-body">
        {children ?? empty ?? <div className="empty">Select an item to inspect.</div>}
      </div>
    </div>
  );
}

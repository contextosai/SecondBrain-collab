import type { ReactNode } from "react";

export function WorkspaceNotice({
  title,
  children,
  tone = "warning",
  action,
}: {
  title: string;
  children?: ReactNode;
  tone?: "warning" | "error" | "info";
  action?: ReactNode;
}) {
  return (
    <div className={`workspace-notice workspace-notice-${tone}`}>
      <div>
        <strong>{title}</strong>
        {children ? <div className="workspace-notice-body">{children}</div> : null}
      </div>
      {action ? <div className="workspace-notice-action">{action}</div> : null}
    </div>
  );
}

import { useState } from "react";
import type { ToolCallRow } from "../types";

const STATUS_CLASS: Record<string, string> = {
  ok: "badge-ok", completed: "badge-ok", success: "badge-ok",
  error: "badge-error", failed: "badge-error",
  pending: "badge-pending",
};

export function ToolCallCard({ toolCall }: { toolCall: ToolCallRow }) {
  const [open, setOpen] = useState(false);
  const cls = STATUS_CLASS[toolCall.status] ?? "badge-pending";

  return (
    <div className={`tool-call ${open ? "open" : ""}`}>
      <button className="tool-call-btn" onClick={() => setOpen(v => !v)} aria-expanded={open}>
        <span className="tool-call-name">{toolCall.tool_name}</span>
        {toolCall.latency_ms != null && (
          <span className="tool-call-ms">{toolCall.latency_ms}ms</span>
        )}
        <span className={`badge ${cls}`}>{toolCall.status}</span>
        <span className="tool-call-chevron">▼</span>
      </button>

      {open && (
        <>
          {toolCall.tool_args_json != null && (
            <div className="tool-call-section">
              <div className="tool-call-label">Arguments</div>
              <pre className="json-block" style={{ borderRadius: 8 }}>
                {JSON.stringify(toolCall.tool_args_json, null, 2)}
              </pre>
            </div>
          )}
          {toolCall.tool_result_json != null && (
            <div className="tool-call-section">
              <div className="tool-call-label">Result</div>
              <pre className="json-block" style={{ borderRadius: 8 }}>
                {JSON.stringify(toolCall.tool_result_json, null, 2)}
              </pre>
            </div>
          )}
        </>
      )}
    </div>
  );
}

import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { buildArgv } from "../lib/command";
import type { CliCommand, ChatStreamEnvelope } from "../types";

export default function CommandRunnerPage() {
  const [params]  = useSearchParams();
  const schemaQ   = useQuery({ queryKey: ["cli-schema"], queryFn: api.cliSchema });
  const [search, setSearch]       = useState("");
  const [mode, setMode]           = useState<"structured" | "raw">("structured");
  const [selected, setSelected]   = useState<CliCommand | null>(null);
  const [values, setValues]       = useState<Record<string, unknown>>({});
  const [rawCmd, setRaw]          = useState("sb ");
  const [output, setOutput]       = useState("");

  useEffect(() => {
    const req = params.get("command");
    const raw = params.get("raw");
    if (raw) {
      setMode("raw");
      setRaw(raw);
      return;
    }
    if (!req || !schemaQ.data) return;
    const match = schemaQ.data.commands.find(c => c.path_str === req);
    if (match) {
      setMode("structured");
      setSelected(match);
    } else if (req.trim()) {
      setMode("raw");
      setRaw(req);
    }
  }, [params, schemaQ.data]);

  useEffect(() => { setValues({}); }, [selected?.path_str]);

  const filtered = useMemo(() => {
    const all = schemaQ.data?.commands ?? [];
    const low = search.toLowerCase();
    return all.filter(c => c.path_str.toLowerCase().includes(low)).slice(0, 40);
  }, [schemaQ.data, search]);

  const runMut = useMutation({
    mutationFn: async () => {
      setOutput("");
      if (mode === "raw") {
        await api.cliRunStream({ command: rawCmd, stream: true, timeout_s: 600 }, appendOutput);
      } else {
        if (!selected) throw new Error("Select a command first.");
        const argv = buildArgv(selected, values);
        await api.cliRunStream({ argv, stream: true, timeout_s: 600 }, appendOutput);
      }
    },
  });

  function appendOutput(ev: ChatStreamEnvelope) {
    setOutput(cur => {
      const p = ev.payload ?? {};
      if (ev.type === "output")    return `${cur}${String(p.text ?? "")}`;
      if (ev.type === "started")   return `${cur}▶ pid ${p.pid ?? "?"}\n`;
      if (ev.type === "completed") return `${cur}\n${Number(p.exit_code) === 0 ? "✓" : "✗"} exit ${p.exit_code} (${p.duration_ms}ms)\n`;
      if (ev.type === "timeout")   return `${cur}\n✗ timeout after ${p.timeout_s}s\n`;
      return cur;
    });
  }

  return (
    <div style={{ display: "grid", gridTemplateColumns: "minmax(240px,300px) minmax(0,1fr) minmax(300px,380px)", gap: 18, height: "100%", minHeight: 0 }}>
      {/* Command library */}
      <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div className="card-header">
          <h2>Library</h2>
          <div className="seg">
            <button className={mode === "structured" ? "active" : ""} onClick={() => setMode("structured")}>Form</button>
            <button className={mode === "raw"        ? "active" : ""} onClick={() => setMode("raw")}>Raw</button>
          </div>
        </div>
        <div style={{ padding: "0 12px 8px" }}>
          <input
            type="search"
            style={{ width: "100%", fontSize: "0.85rem" }}
            value={search}
            onChange={e => setSearch(e.target.value)}
            placeholder="Filter commands…"
          />
        </div>
        <div style={{ flex: 1, overflow: "auto", padding: "0 12px 12px" }}>
          {schemaQ.isPending ? (
            <div className="empty">
              <span className="empty-icon">…</span>
              Loading command library…
            </div>
          ) : schemaQ.error ? (
            <div className="empty">
              <span className="empty-icon">⚠</span>
              {String((schemaQ.error as Error).message || "Failed to load CLI schema.")}
            </div>
          ) : filtered.length ? (
            <div className="list-stack">
              {filtered.map(c => (
                <button
                  key={c.path_str}
                  className={`list-item interactive ${selected?.path_str === c.path_str ? "selected" : ""}`}
                  onClick={() => setSelected(c)}
                >
                  <div className="list-item-main">
                    <div className="list-item-title mono" style={{ fontSize: "0.82rem" }}>{c.path_str}</div>
                    <div className="list-item-sub">{c.description}</div>
                  </div>
                </button>
              ))}
            </div>
          ) : (
            <div className="empty">
              <span className="empty-icon">⌘</span>
              No commands match this filter.
            </div>
          )}
        </div>
      </div>

      {/* Editor */}
      <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div className="card-header"><h2>Command Editor</h2></div>
        <div style={{ flex: 1, overflow: "auto" }}>
          {mode === "raw" ? (
            <div style={{ padding: "0 16px 16px" }}>
              <textarea
                style={{ width: "100%", minHeight: 200, fontFamily: "var(--font-mono)", fontSize: "0.85rem" }}
                value={rawCmd}
                onChange={e => setRaw(e.target.value)}
                placeholder="sb --help"
              />
              <div className="muted" style={{ fontSize: "0.78rem", marginTop: 8 }}>
                Use raw mode for direct commands such as <code>sb --help</code>.
              </div>
            </div>
          ) : selected ? (
            <div className="form-grid">
              <div className="cmd-summary">
                <strong className="mono">{selected.path_str}</strong>
                <div className="muted" style={{ fontSize: "0.82rem", marginTop: 4 }}>{selected.description}</div>
              </div>
              {selected.flags.map(f => (
                <label key={f.name} className="form-field">
                  <span className="form-label">{f.flags[0]}</span>
                  {f.is_bool_flag ? (
                    <input
                      type="checkbox"
                      checked={Boolean(values[f.name])}
                      onChange={e => setValues(v => ({ ...v, [f.name]: e.target.checked }))}
                    />
                  ) : (
                    <input
                      type="text"
                      value={String(values[f.name] ?? "")}
                      onChange={e => setValues(v => ({ ...v, [f.name]: e.target.value }))}
                      placeholder={f.help}
                    />
                  )}
                </label>
              ))}
              {selected.arguments.map(a => (
                <label key={a.name} className="form-field">
                  <span className="form-label">{a.name}</span>
                  <input
                    type="text"
                    value={String(values[a.name] ?? "")}
                    onChange={e => setValues(v => ({ ...v, [a.name]: e.target.value }))}
                    placeholder={a.help}
                  />
                </label>
              ))}
            </div>
          ) : (
            <div className="empty">
              <span className="empty-icon">⌨</span>
              Select a command to generate a form.
            </div>
          )}
        </div>
        <div style={{ padding: "12px 16px", borderTop: "1px solid var(--border)" }}>
          <button
            className="btn btn-primary"
            onClick={() => runMut.mutate()}
            disabled={runMut.isPending || (mode === "raw" ? !rawCmd.trim() : !selected)}
          >
            {runMut.isPending ? "Running…" : "▶ Run"}
          </button>
        </div>
      </div>

      {/* Output */}
      <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div className="card-header"><h2>Output</h2></div>
        {runMut.error && (
          <div style={{ padding: "8px 16px", background: "rgba(184,50,62,0.08)", color: "var(--danger)", fontSize: "0.84rem", borderBottom: "1px solid rgba(184,50,62,0.2)" }}>
            {String((runMut.error as Error).message)}
          </div>
        )}
        <pre className="console-out" style={{ flex: 1, margin: 0, borderRadius: 0 }}>
          {output || "Run a command to see output here."}
        </pre>
      </div>
    </div>
  );
}

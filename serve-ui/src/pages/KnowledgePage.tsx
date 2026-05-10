import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { MarkdownBlock } from "../components/MarkdownBlock";
import { useToast } from "../components/Toast";
import type { KnowledgeConvertTarget } from "../types";

const DEFAULT_SOURCES = ["docs", "chats", "decisions", "events"];
const CONVERSION_ACTIONS: Array<{ target: KnowledgeConvertTarget; label: string }> = [
  { target: "memory", label: "Create memory" },
  { target: "wiki", label: "Create wiki page" },
  { target: "task", label: "Create task" },
  { target: "decision", label: "Create decision note" },
];

export default function KnowledgePage() {
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedPageSlug, setSelectedPageSlug] = useState<string | null>(null);
  const [ingestSource, setIngestSource] = useState("");
  const [typeFilter, setTypeFilter] = useState("");

  const statsQ = useQuery({ queryKey: ["wiki-stats"], queryFn: api.wikiStats });
  const pagesQ = useQuery({
    queryKey: ["wiki-pages", typeFilter],
    queryFn: () => api.wikiPages({ type: typeFilter || undefined }),
  });
  const searchMut = useMutation({
    mutationFn: (q: string) => api.search(q, DEFAULT_SOURCES),
    onSuccess: () => {
      setSelectedId(null);
      setSelectedPageSlug(null);
    },
  });
  const itemQ = useQuery({
    queryKey: ["knowledge-item", selectedId],
    queryFn: () => api.item(selectedId!),
    enabled: Boolean(selectedId),
  });
  const pageQ = useQuery({
    queryKey: ["wiki-page", selectedPageSlug],
    queryFn: () => api.wikiPage(selectedPageSlug!),
    enabled: Boolean(selectedPageSlug),
  });
  const ingestMut = useMutation({
    mutationFn: () => api.wikiIngest(ingestSource),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["wiki-pages"] });
      queryClient.invalidateQueries({ queryKey: ["wiki-stats"] });
      addToast("Knowledge source ingested", "success");
      setIngestSource("");
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Ingest failed", "error"),
  });
  const convertMut = useMutation({
    mutationFn: (target: KnowledgeConvertTarget) => api.knowledgeConvert({ item_id: selectedId!, target }),
    onSuccess: (result) => {
      if (result.target === "wiki") {
        queryClient.invalidateQueries({ queryKey: ["wiki-pages"] });
        queryClient.invalidateQueries({ queryKey: ["wiki-stats"] });
      }
      if (result.target === "memory") {
        queryClient.invalidateQueries({ queryKey: ["memory"] });
      }
      addToast(`Created ${result.target}`, "success");
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Conversion failed", "error"),
  });

  const results = searchMut.data?.results ?? [];
  const pages = pagesQ.data?.pages ?? [];
  const requestedQuery = params.get("q")?.trim() ?? "";
  const requestedItemId = params.get("item")?.trim() ?? "";
  const requestedPageSlug = params.get("page")?.trim() ?? "";

  useEffect(() => {
    setQuery(requestedQuery);
  }, [requestedQuery]);

  useEffect(() => {
    setSelectedId(requestedItemId || null);
    setSelectedPageSlug(requestedPageSlug || null);
  }, [requestedItemId, requestedPageSlug]);

  useEffect(() => {
    if (!requestedQuery) return;
    if (searchMut.variables === requestedQuery && (searchMut.isPending || searchMut.isSuccess)) return;
    searchMut.mutate(requestedQuery);
  }, [requestedQuery, searchMut]);

  function updateRoute(next: { q?: string | null; item?: string | null; page?: string | null }) {
    const nextParams = new URLSearchParams(params);
    for (const [key, value] of Object.entries(next)) {
      const normalized = value?.trim();
      if (normalized) nextParams.set(key, normalized);
      else nextParams.delete(key);
    }
    setParams(nextParams, { replace: true });
  }

  return (
    <div className="page-grid">
      <div className="hero-card" style={{ gridColumn: "1 / -1" }}>
        <div>
          <div className="muted" style={{ fontSize: "0.8rem", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6 }}>
            Knowledge
          </div>
          <h1>Capture, organize, inspect, and retrieve your personal corpus.</h1>
          <p>Ingest files, search across sources, understand why something matched, and turn retrieval into durable context.</p>
        </div>
        <div className="metrics-grid">
          {[
            { label: "Wiki pages", value: pagesQ.data?.total ?? statsQ.data?.total ?? 0 },
            { label: "Docs indexed", value: statsQ.data?.by_type?.source ?? 0 },
            { label: "Decisions", value: statsQ.data?.by_type?.decision ?? 0 },
            { label: "Search sources", value: DEFAULT_SOURCES.length },
          ].map(metric => (
            <div key={metric.label} className="metric">
              <div className="metric-label">{metric.label}</div>
              <div className="metric-value">{metric.value}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="card-header"><h2>Capture</h2></div>
        <div className="card-body">
          <div className="list-stack">
            <input
              type="text"
              placeholder="Paste a file path, URL, or source to ingest…"
              value={ingestSource}
              onChange={e => setIngestSource(e.target.value)}
            />
            <button
              className="btn btn-primary btn-sm"
              onClick={() => ingestMut.mutate()}
              disabled={!ingestSource.trim() || ingestMut.isPending}
            >
              {ingestMut.isPending ? "Ingesting…" : "Ingest into Knowledge"}
            </button>
            {ingestMut.data && (
              <div className="empty" style={{ alignItems: "flex-start" }}>
                <strong>{ingestMut.data.source_title}</strong>
                <span>{ingestMut.data.pages_created.length} created · {ingestMut.data.pages_updated.length} updated</span>
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header"><h2>Corpus Health</h2></div>
        <div className="card-body">
          <div className="list-stack">
            <div className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">Vault</div>
                <div className="list-item-sub">Local-first source of truth for documents and notes.</div>
              </div>
              <span className="badge badge-ok">ready</span>
            </div>
            <div className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">Promoted knowledge</div>
                <div className="list-item-sub">Indexed and retrieval-ready material surfaced by search and chat.</div>
              </div>
              <span className="badge badge-info">indexed</span>
            </div>
            <div className="list-item">
              <div className="list-item-main">
                <div className="list-item-title">Source freshness</div>
                <div className="list-item-sub">Recent wiki ingest and runtime events will appear as recent or live matches.</div>
              </div>
              <span className="badge badge-pending">hybrid</span>
            </div>
          </div>
        </div>
      </div>

      <div className="split-layout" style={{ gridColumn: "1 / -1" }}>
        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header">
            <h2>Retrieve</h2>
            {results.length > 0 && <span className="muted" style={{ fontSize: "0.8rem" }}>{results.length} results</span>}
          </div>
          <div style={{ padding: "0 12px 10px" }}>
            <form
              style={{ display: "flex", gap: 8 }}
              onSubmit={e => {
                e.preventDefault();
                const nextQuery = query.trim();
                if (!nextQuery) return;
                updateRoute({ q: nextQuery, item: null, page: null });
              }}
            >
              <input
                type="search"
                style={{ flex: 1 }}
                value={query}
                onChange={e => setQuery(e.target.value)}
                placeholder="Search docs, chats, decisions, and runtime events…"
              />
              <button className="btn btn-primary btn-sm" type="submit" disabled={searchMut.isPending}>
                {searchMut.isPending ? "…" : "Search"}
              </button>
            </form>
          </div>
          <div style={{ flex: 1, overflow: "auto", padding: "0 12px 12px" }}>
            <div className="list-stack">
              {results.map(result => (
                <button
                  key={result.item_id}
                  className={`list-item interactive ${selectedId === result.item_id ? "selected" : ""}`}
                  onClick={() => updateRoute({ q: query.trim() || requestedQuery || null, item: result.item_id, page: null })}
                >
                  <div className="list-item-main">
                    <div className="list-item-title">{result.title}</div>
                    <div className="list-item-sub">{result.snippet}</div>
                    {(result.why_matched || result.source_freshness) && (
                      <div style={{ fontSize: "0.72rem", color: "var(--text-subtle)", marginTop: 4 }}>
                        {result.why_matched}
                        {result.source_freshness ? ` · freshness: ${result.source_freshness}` : ""}
                      </div>
                    )}
                  </div>
                  <span className="badge badge-info" style={{ flexShrink: 0 }}>{result.source_type}</span>
                </button>
              ))}
              {searchMut.isSuccess && !results.length && (
                <div className="empty"><span className="empty-icon">🔍</span>No matches for this query.</div>
              )}
              {!searchMut.isSuccess && (
                <div className="empty">
                  <span className="empty-icon">🔎</span>
                  Search explanations include why a result matched, its promoted state, and what you can do next.
                </div>
              )}
            </div>
          </div>
        </div>

        <div className="card" style={{ display: "flex", flexDirection: "column", overflow: "hidden" }}>
          <div className="card-header"><h2>Inspect</h2></div>
          <div style={{ flex: 1, overflow: "auto", padding: "0 18px 18px" }}>
            {itemQ.data ? (
              (() => {
                const item = itemQ.data;
                const payload = item.payload ?? item;
                const content = payload.content ?? payload.text ?? payload.body ?? payload.rationale;
                const availableActions = CONVERSION_ACTIONS.filter(action =>
                  !item.actions_available?.length || item.actions_available.includes(action.label),
                );
                return typeof content === "string"
                  ? (
                    <>
                      <div className="list-stack" style={{ marginBottom: 14 }}>
                        <div className="list-item">
                          <div className="list-item-main">
                            <div className="list-item-title">{item.title}</div>
                            <div className="list-item-sub">
                              {item.source_type}
                              {typeof payload.source_path === "string" ? ` · ${payload.source_path}` : ""}
                              {typeof payload.session_id === "string" ? ` · session ${payload.session_id}` : ""}
                            </div>
                          </div>
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 14 }}>
                        {availableActions.map(action => (
                          <button
                            key={action.target}
                            className="btn btn-primary btn-sm"
                            onClick={() => convertMut.mutate(action.target)}
                            disabled={convertMut.isPending}
                          >
                            {convertMut.isPending ? "Working…" : action.label}
                          </button>
                        ))}
                      </div>
                      <MarkdownBlock content={content} />
                      {!!item.actions_available?.length && (
                        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 12 }}>
                          {item.actions_available.map(action => (
                            <span key={action} className="badge badge-info">{action}</span>
                          ))}
                        </div>
                      )}
                    </>
                  )
                  : <pre className="json-block">{JSON.stringify(itemQ.data, null, 2)}</pre>;
              })()
            ) : pageQ.data ? (
              <>
                <div className="list-stack" style={{ marginBottom: 14 }}>
                  <div className="list-item">
                    <div className="list-item-main">
                      <div className="list-item-title">{pageQ.data.title}</div>
                      <div className="list-item-sub">
                        {pageQ.data.type}
                        {pageQ.data.sources.length ? ` · ${pageQ.data.sources.join(", ")}` : ""}
                      </div>
                    </div>
                  </div>
                </div>
                <MarkdownBlock content={pageQ.data.body} />
                {!!pageQ.data.tags.length && (
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 12 }}>
                    {pageQ.data.tags.map(tag => (
                      <span key={tag} className="badge badge-info">{tag}</span>
                    ))}
                  </div>
                )}
              </>
            ) : (
              <div className="empty">
                <span className="empty-icon">📄</span>
                Select a search result to inspect the retrieved content and its available next actions.
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="card" style={{ gridColumn: "1 / -1" }}>
        <div className="card-header">
          <h2>Organize</h2>
          <select value={typeFilter} onChange={e => setTypeFilter(e.target.value)} style={{ minWidth: 180 }}>
            <option value="">All page types</option>
            <option value="note">Notes</option>
            <option value="source">Sources</option>
            <option value="decision">Decisions</option>
            <option value="task">Tasks</option>
          </select>
        </div>
        <div className="card-body">
          <div className="list-stack">
            {pages.slice(0, 8).map(page => (
              <button
                key={page.slug}
                className={`list-item interactive ${selectedPageSlug === page.slug ? "selected" : ""}`}
                onClick={() => updateRoute({ q: query.trim() || requestedQuery || null, item: null, page: page.slug })}
              >
                <div className="list-item-main">
                  <div className="list-item-title">{page.title}</div>
                  <div className="list-item-sub">{page.type} · {page.sources.join(", ") || "local source"}</div>
                </div>
                <span className="badge badge-ok">{page.tags.length} tags</span>
              </button>
            ))}
            {!pages.length && (
              <div className="empty"><span className="empty-icon">📚</span>No wiki pages yet.</div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

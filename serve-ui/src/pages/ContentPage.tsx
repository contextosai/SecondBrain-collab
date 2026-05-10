import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ApiError, api } from "../lib/api";
import { MarkdownBlock } from "../components/MarkdownBlock";
import { MarkdownEditor } from "../components/MarkdownEditor";
import { useToast } from "../components/Toast";
import type {
  ContentArtifactKind,
  ContentArtifactSummary,
  ContentConflictDetail,
  ContentDiagnostic,
  ContentValidationResult,
} from "../types";

const KIND_LABELS: Record<ContentArtifactKind, string> = {
  skill: "SKILL.md",
  workflow_skill: "Workflow skill",
  prompt_spec: "Prompt spec",
  marketing_prompt: "Marketing prompt",
  template_markdown: "Template",
};

type Panel = "validation" | "preview" | "diff" | "history" | "compare";

interface ConflictState {
  message: string;
  currentHash?: string;
  currentContent?: string;
  candidateContent: string;
}

export default function ContentPage() {
  const { addToast } = useToast();
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [kindFilter, setKindFilter] = useState("");
  const [query, setQuery] = useState("");
  const [content, setContent] = useState("");
  const [validation, setValidation] = useState<ContentValidationResult | null>(null);
  const [validatedContent, setValidatedContent] = useState<string | null>(null);
  const [panel, setPanel] = useState<Panel>("validation");
  const [commitMessage, setCommitMessage] = useState("");
  const [conflict, setConflict] = useState<ConflictState | null>(null);

  const selectedId = params.get("artifact") ?? "";
  const artifactsQ = useQuery({ queryKey: ["content-artifacts"], queryFn: api.contentArtifacts });
  const artifacts = artifactsQ.data?.artifacts ?? [];

  useEffect(() => {
    if (!selectedId && artifacts[0]) {
      setParams(new URLSearchParams({ artifact: artifacts[0].artifact_id }), { replace: true });
    }
  }, [artifacts, selectedId, setParams]);

  const detailQ = useQuery({
    queryKey: ["content-artifact", selectedId],
    queryFn: () => api.contentArtifact(selectedId),
    enabled: Boolean(selectedId),
  });

  const diffQ = useQuery({
    queryKey: ["content-diff", selectedId],
    queryFn: () => api.contentDiff(selectedId),
    enabled: Boolean(selectedId) && panel === "diff",
  });

  const historyQ = useQuery({
    queryKey: ["content-history", selectedId],
    queryFn: () => api.contentHistory(selectedId),
    enabled: Boolean(selectedId) && panel === "history",
  });

  const filteredArtifacts = useMemo(() => {
    const low = query.trim().toLowerCase();
    return artifacts.filter(artifact => {
      if (kindFilter && artifact.kind !== kindFilter) return false;
      if (!low) return true;
      return [artifact.title, artifact.path, KIND_LABELS[artifact.kind]]
        .join(" ")
        .toLowerCase()
        .includes(low);
    });
  }, [artifacts, kindFilter, query]);

  const isDirty = Boolean(detailQ.data && content !== detailQ.data.content);
  const activeValidation = isDirty ? validation : validation ?? detailQ.data?.validation ?? null;
  const diagnostics = activeValidation?.diagnostics ?? [];
  const isValidated = validatedContent === content && activeValidation?.status !== "error";
  const displayedStatus = activeValidation?.status ?? (isDirty ? "warning" : "valid");
  const displayedStatusLabel = activeValidation?.status ?? (isDirty ? "unvalidated" : "valid");

  useEffect(() => {
    if (!detailQ.data) return;
    setContent(detailQ.data.content);
    setValidation(detailQ.data.validation);
    setValidatedContent(detailQ.data.content);
    setCommitMessage(`Version ${detailQ.data.title}`);
    setConflict(null);
  }, [detailQ.data?.artifact_id, detailQ.data?.base_hash]);

  useEffect(() => {
    if (!isDirty) return undefined;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [isDirty]);

  useEffect(() => {
    if (!conflict && panel === "compare") {
      setPanel("validation");
    }
  }, [conflict, panel]);

  const validateMut = useMutation({
    mutationFn: () => api.contentValidate(selectedId, content),
    onSuccess: result => {
      setValidation(result);
      setValidatedContent(content);
      setConflict(null);
      addToast(result.status === "error" ? "Validation failed" : "Validation complete", result.status === "error" ? "error" : "success");
    },
    onError: error => {
      const parsed = validationFromError(error);
      if (parsed) {
        setValidation(parsed);
        setValidatedContent(content);
      }
      addToast(error instanceof Error ? error.message : "Validation failed", "error");
    },
  });

  const saveMut = useMutation({
    mutationFn: () => api.contentSave(selectedId, {
      content,
      base_hash: detailQ.data?.base_hash ?? "",
    }),
    onSuccess: result => {
      queryClient.setQueryData(["content-artifact", selectedId], result);
      queryClient.invalidateQueries({ queryKey: ["content-artifacts"] });
      queryClient.invalidateQueries({ queryKey: ["content-diff", selectedId] });
      setContent(result.content);
      setValidation(result.validation);
      setValidatedContent(result.content);
      setConflict(null);
      addToast("Content saved", "success");
    },
    onError: error => {
      const parsed = validationFromError(error);
      if (parsed) {
        setValidation(parsed);
        setPanel("validation");
      }
      if (error instanceof ApiError && error.status === 409) {
        setConflict(conflictFromError(error, content));
        setPanel("compare");
      }
      addToast(error instanceof Error ? error.message : "Save failed", "error");
    },
  });

  const versionMut = useMutation({
    mutationFn: () => api.contentVersion(selectedId, commitMessage.trim()),
    onSuccess: result => {
      queryClient.invalidateQueries({ queryKey: ["content-artifacts"] });
      queryClient.invalidateQueries({ queryKey: ["content-artifact", selectedId] });
      queryClient.invalidateQueries({ queryKey: ["content-history", selectedId] });
      queryClient.invalidateQueries({ queryKey: ["content-diff", selectedId] });
      addToast(result.committed ? "Version created" : result.message || "No changes to version", result.committed ? "success" : "info");
    },
    onError: error => addToast(error instanceof Error ? error.message : "Version failed", "error"),
  });

  function selectArtifact(artifact: ContentArtifactSummary) {
    if (artifact.artifact_id === selectedId) return;
    if (!canDiscardDirtyState()) return;
    setParams(new URLSearchParams({ artifact: artifact.artifact_id }), { replace: true });
    setValidation(null);
    setValidatedContent(null);
    setPanel("validation");
  }

  function updateContent(next: string) {
    setContent(next);
    if (next !== validatedContent) {
      setValidation(null);
    }
    setConflict(null);
  }

  function canDiscardDirtyState() {
    return !isDirty || window.confirm("Discard unsaved content changes?");
  }

  function discardChanges() {
    if (!detailQ.data) return;
    setContent(detailQ.data.content);
    setValidation(detailQ.data.validation);
    setValidatedContent(detailQ.data.content);
    setConflict(null);
  }

  function reloadArtifact() {
    if (!selectedId || !canDiscardDirtyState()) return;
    discardChanges();
    detailQ.refetch();
  }

  function previewContent() {
    if (!detailQ.data) return "";
    if (activeValidation?.preview !== undefined) return activeValidation.preview;
    if (isDirty) return detailQ.data.language === "markdown" ? content : "";
    return detailQ.data.preview || content;
  }

  const panels: Panel[] = conflict
    ? ["validation", "preview", "diff", "history", "compare"]
    : ["validation", "preview", "diff", "history"];

  return (
    <div className="content-page">
      <section className="agent-strip compact">
        <div>
          <div className="section-eyebrow">Content</div>
          <h1>Versioned source editor for skills and prompts.</h1>
        </div>
        <div className="content-actions">
          <button
            className="btn btn-ghost btn-sm"
            onClick={reloadArtifact}
            disabled={!selectedId || detailQ.isFetching}
          >
            Reload
          </button>
          <button
            className="btn btn-ghost btn-sm"
            onClick={discardChanges}
            disabled={!isDirty}
          >
            Discard
          </button>
          <button
            className="btn btn-ghost btn-sm"
            onClick={() => validateMut.mutate()}
            disabled={!selectedId || validateMut.isPending}
          >
            {validateMut.isPending ? "Validating..." : "Validate"}
          </button>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => saveMut.mutate()}
            disabled={!selectedId || !isDirty || !isValidated || saveMut.isPending}
            title={!isValidated && isDirty ? "Validate this content before saving." : undefined}
          >
            {saveMut.isPending ? "Saving..." : "Save"}
          </button>
        </div>
      </section>

      <div className="content-editor-grid">
        <aside className="content-artifacts-panel">
          <div className="content-filter-row">
            <input
              type="search"
              value={query}
              onChange={event => setQuery(event.target.value)}
              placeholder="Filter content..."
            />
            <select value={kindFilter} onChange={event => setKindFilter(event.target.value)}>
              <option value="">All</option>
              {Object.entries(KIND_LABELS).map(([kind, label]) => (
                <option key={kind} value={kind}>{label}</option>
              ))}
            </select>
          </div>
          <div className="content-artifact-list">
            {filteredArtifacts.map(artifact => (
              <button
                key={artifact.artifact_id}
                className={`content-artifact-row ${artifact.artifact_id === selectedId ? "selected" : ""}`}
                onClick={() => selectArtifact(artifact)}
              >
                <span className="content-artifact-title">{artifact.title}</span>
                <span className="content-artifact-path">{artifact.path}</span>
                <span className="content-artifact-meta">
                  <span className={`badge ${badgeClass(artifact.validation.status)}`}>
                    {artifact.validation.status}
                  </span>
                  <span>{KIND_LABELS[artifact.kind]}</span>
                </span>
              </button>
            ))}
            {!filteredArtifacts.length && (
              <div className="empty small">No editable artifacts match this filter.</div>
            )}
          </div>
        </aside>

        <section className="content-source-panel">
          {detailQ.data ? (
            <>
              <div className="content-source-header">
                <div>
                  <h2>{detailQ.data.title}</h2>
                  <div className="muted">{detailQ.data.path}</div>
                </div>
                <div className="content-source-status">
                  {isDirty && <span className="badge badge-pending">dirty</span>}
                  {detailQ.data.git_status && <span className="badge badge-info">{detailQ.data.git_status}</span>}
                  <span className={`badge ${badgeClass(displayedStatus)}`}>
                    {displayedStatusLabel}
                  </span>
                </div>
              </div>
              {conflict && (
                <div className="content-conflict" role="alert">
                  <div className="content-conflict-main">
                    <strong>Save conflict.</strong> {conflict.message}
                    {conflict.currentHash && <span className="muted"> Current hash {conflict.currentHash.slice(0, 12)}.</span>}
                  </div>
                  <div className="content-conflict-actions">
                    <button className="btn btn-ghost btn-sm" onClick={() => setPanel("compare")}>
                      Compare draft
                    </button>
                    <button className="btn btn-ghost btn-sm" onClick={reloadArtifact}>
                      Reload disk version
                    </button>
                  </div>
                </div>
              )}
              <MarkdownEditor
                value={content}
                language={detailQ.data.language}
                diagnostics={diagnostics}
                onChange={updateContent}
              />
            </>
          ) : detailQ.isLoading ? (
            <div className="empty">Loading content...</div>
          ) : (
            <div className="empty">Select a skill or prompt artifact.</div>
          )}
        </section>

        <aside className="content-inspector-panel">
          <div className="content-tabs" role="tablist">
            {panels.map(tab => (
              <button
                key={tab}
                className={panel === tab ? "active" : ""}
                onClick={() => setPanel(tab)}
              >
                {tab}
              </button>
            ))}
          </div>
          <div className="content-inspector-body">
            {panel === "validation" && (
              <ValidationPanel diagnostics={diagnostics} status={displayedStatus} dirty={!activeValidation && isDirty} />
            )}
            {panel === "preview" && detailQ.data && (
              <PreviewPanel
                language={detailQ.data.language}
                preview={previewContent()}
              />
            )}
            {panel === "diff" && (
              <pre className="content-diff-block">
                {diffQ.isLoading ? "Loading diff..." : diffQ.data?.diff || "No working-tree diff for this artifact."}
              </pre>
            )}
            {panel === "history" && (
              <div className="list-stack">
                <div className="content-version-box">
                  <input
                    value={commitMessage}
                    onChange={event => setCommitMessage(event.target.value)}
                    placeholder="Commit message"
                  />
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() => versionMut.mutate()}
                    disabled={!selectedId || isDirty || !commitMessage.trim() || versionMut.isPending}
                    title={isDirty ? "Save or discard edits before creating a version." : undefined}
                  >
                    {versionMut.isPending ? "Creating..." : "Create version"}
                  </button>
                </div>
                {(historyQ.data?.history ?? []).map(commit => (
                  <div className="list-item" key={commit.hash}>
                    <div className="list-item-main">
                      <div className="list-item-title">{commit.subject}</div>
                      <div className="list-item-sub">
                        {commit.short_hash} · {commit.author} · {commit.authored_at}
                      </div>
                    </div>
                  </div>
                ))}
                {historyQ.isLoading && <div className="empty small">Loading history...</div>}
                {historyQ.isSuccess && !historyQ.data.history.length && (
                  <div className="empty small">No git history for this artifact.</div>
                )}
              </div>
            )}
            {panel === "compare" && <ComparePanel conflict={conflict} />}
          </div>
        </aside>
      </div>
    </div>
  );
}

function ValidationPanel({
  diagnostics,
  status,
  dirty,
}: {
  diagnostics: ContentDiagnostic[];
  status: "valid" | "warning" | "error";
  dirty?: boolean;
}) {
  if (dirty) {
    return (
      <div className="empty">
        <span className={`badge ${badgeClass(status)}`}>unvalidated</span>
        Content changed since the last validation.
      </div>
    );
  }
  if (!diagnostics.length) {
    return (
      <div className="empty">
        <span className={`badge ${badgeClass(status)}`}>{status}</span>
        No validation diagnostics.
      </div>
    );
  }
  return (
    <div className="list-stack">
      {diagnostics.map((item, index) => (
        <div className="list-item" key={`${item.rule}-${index}`}>
          <div className="list-item-main">
            <div className="list-item-title">{item.rule}</div>
            <div className="list-item-sub">
              {item.path}
              {item.line ? `:${item.line}` : ""} · {item.message}
            </div>
          </div>
          <span className={`badge ${item.severity === "error" ? "badge-error" : "badge-pending"}`}>
            {item.severity}
          </span>
        </div>
      ))}
    </div>
  );
}

function PreviewPanel({
  language,
  preview,
}: {
  language: "markdown" | "yaml";
  preview: string;
}) {
  if (language === "markdown") {
    return <MarkdownBlock content={preview} />;
  }
  return <pre className="content-preview-block">{preview || "Validate to preview parsed prompt content."}</pre>;
}

function ComparePanel({ conflict }: { conflict: ConflictState | null }) {
  if (!conflict?.currentContent) {
    return (
      <div className="empty">
        Conflict comparison is unavailable. Reload the artifact to inspect the current disk version.
      </div>
    );
  }
  return (
    <pre className="content-diff-block">
      {buildLineComparison(conflict.currentContent, conflict.candidateContent)}
    </pre>
  );
}

function buildLineComparison(diskContent: string, draftContent: string) {
  const diskLines = splitLines(diskContent);
  const draftLines = splitLines(draftContent);
  const cellCount = diskLines.length * draftLines.length;
  if (cellCount > 120000) {
    return [
      "Disk version:",
      ...diskLines.map(line => `- ${line}`),
      "",
      "Draft version:",
      ...draftLines.map(line => `+ ${line}`),
    ].join("\n");
  }

  const table = Array.from({ length: diskLines.length + 1 }, () => Array<number>(draftLines.length + 1).fill(0));
  for (let i = diskLines.length - 1; i >= 0; i -= 1) {
    for (let j = draftLines.length - 1; j >= 0; j -= 1) {
      table[i][j] = diskLines[i] === draftLines[j]
        ? table[i + 1][j + 1] + 1
        : Math.max(table[i + 1][j], table[i][j + 1]);
    }
  }

  const rows: string[] = [];
  let diskIndex = 0;
  let draftIndex = 0;
  while (diskIndex < diskLines.length && draftIndex < draftLines.length) {
    if (diskLines[diskIndex] === draftLines[draftIndex]) {
      rows.push(`  ${diskLines[diskIndex]}`);
      diskIndex += 1;
      draftIndex += 1;
    } else if (table[diskIndex + 1][draftIndex] >= table[diskIndex][draftIndex + 1]) {
      rows.push(`- ${diskLines[diskIndex]}`);
      diskIndex += 1;
    } else {
      rows.push(`+ ${draftLines[draftIndex]}`);
      draftIndex += 1;
    }
  }
  while (diskIndex < diskLines.length) {
    rows.push(`- ${diskLines[diskIndex]}`);
    diskIndex += 1;
  }
  while (draftIndex < draftLines.length) {
    rows.push(`+ ${draftLines[draftIndex]}`);
    draftIndex += 1;
  }
  return rows.join("\n");
}

function splitLines(content: string) {
  return content.replace(/\n$/, "").split("\n");
}

function badgeClass(status: "valid" | "warning" | "error") {
  if (status === "error") return "badge-error";
  if (status === "warning") return "badge-pending";
  return "badge-ok";
}

function conflictFromError(error: ApiError, candidateContent: string): ConflictState {
  const fallback = "This artifact changed on disk. Reload it before saving.";
  try {
    const parsed = JSON.parse(error.body) as { detail?: Partial<ContentConflictDetail> };
    const detail = parsed.detail;
    if (detail?.status === "conflict") {
      return {
        message: detail.message || fallback,
        currentHash: detail.current_hash,
        currentContent: detail.current_content,
        candidateContent,
      };
    }
  } catch {
    // Keep the generic conflict path when the response body is not structured JSON.
  }
  return { message: fallback, candidateContent };
}

function validationFromError(error: unknown): ContentValidationResult | null {
  if (!(error instanceof ApiError)) return null;
  try {
    const parsed = JSON.parse(error.body) as { detail?: { diagnostics?: ContentDiagnostic[] } };
    const diagnostics = parsed.detail?.diagnostics;
    if (!Array.isArray(diagnostics)) return null;
    return {
      artifact_id: "",
      status: diagnostics.some(item => item.severity === "error") ? "error" : "warning",
      diagnostics,
      preview: "",
    };
  } catch {
    return null;
  }
}

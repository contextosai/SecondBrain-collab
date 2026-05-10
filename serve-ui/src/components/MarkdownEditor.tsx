import { useEffect, useMemo, useRef } from "react";
import { EditorState, type Extension } from "@codemirror/state";
import { EditorView, basicSetup } from "codemirror";
import { markdown } from "@codemirror/lang-markdown";
import { yaml } from "@codemirror/lang-yaml";
import { linter, lintGutter, type Diagnostic as CmDiagnostic } from "@codemirror/lint";
import type { ContentDiagnostic } from "../types";

export function MarkdownEditor({
  value,
  language,
  diagnostics,
  onChange,
}: {
  value: string;
  language: "markdown" | "yaml";
  diagnostics: ContentDiagnostic[];
  onChange: (value: string) => void;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const onChangeRef = useRef(onChange);

  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);

  const diagnosticKey = useMemo(
    () => diagnostics.map(item => `${item.severity}:${item.line ?? ""}:${item.rule}:${item.message}`).join("\n"),
    [diagnostics],
  );

  useEffect(() => {
    if (!hostRef.current) return;
    viewRef.current?.destroy();

    const extensions: Extension[] = [
      basicSetup,
      language === "yaml" ? yaml() : markdown(),
      lintGutter(),
      linter(view => diagnosticsToCodeMirror(view, diagnostics)),
      EditorView.lineWrapping,
      EditorView.contentAttributes.of({ "aria-label": "Source editor" }),
      EditorView.updateListener.of(update => {
        if (update.docChanged) onChangeRef.current(update.state.doc.toString());
      }),
      EditorView.theme({
        "&": {
          height: "100%",
          minHeight: "520px",
          backgroundColor: "var(--surface)",
          color: "var(--text)",
          fontFamily: "var(--font-mono)",
          fontSize: "13px",
        },
        ".cm-scroller": {
          fontFamily: "var(--font-mono)",
          overflow: "auto",
        },
        ".cm-gutters": {
          backgroundColor: "var(--surface-elev)",
          color: "var(--text-subtle)",
          borderRight: "1px solid var(--border)",
        },
        ".cm-activeLine, .cm-activeLineGutter": {
          backgroundColor: "var(--accent-soft)",
        },
        ".cm-selectionBackground": {
          backgroundColor: "rgba(14, 116, 144, 0.22) !important",
        },
      }),
    ];

    viewRef.current = new EditorView({
      parent: hostRef.current,
      state: EditorState.create({ doc: value, extensions }),
    });

    return () => {
      viewRef.current?.destroy();
      viewRef.current = null;
    };
  }, [diagnosticKey, diagnostics, language]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const current = view.state.doc.toString();
    if (current === value) return;
    view.dispatch({
      changes: { from: 0, to: current.length, insert: value },
    });
  }, [value]);

  return <div ref={hostRef} className="content-editor-host" />;
}

function diagnosticsToCodeMirror(
  view: EditorView,
  diagnostics: ContentDiagnostic[],
): CmDiagnostic[] {
  return diagnostics.map(item => {
    const safeLine = Math.min(Math.max(item.line ?? 1, 1), view.state.doc.lines);
    const line = view.state.doc.line(safeLine);
    return {
      from: line.from,
      to: Math.min(line.to, line.from + 1),
      severity: item.severity,
      message: `${item.rule}: ${item.message}`,
    };
  });
}

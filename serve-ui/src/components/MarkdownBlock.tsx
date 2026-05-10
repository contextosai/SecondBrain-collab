import { marked } from "marked";

const SAFE_URL_PROTOCOLS = new Set(["http:", "https:", "mailto:", "tel:"]);

function escapeHtml(html: string) {
  const el = document.createElement("div");
  el.textContent = html;
  return el.innerHTML;
}

function safeMarkdownUrl(raw: string): string | null {
  const trimmed = String(raw ?? "").trim();
  const collapsed = trimmed.replace(/[\u0000-\u001F\u007F\s]+/g, "");
  if (!collapsed) return null;
  if (collapsed.startsWith("#") || collapsed.startsWith("./") || collapsed.startsWith("../")) {
    return trimmed;
  }
  if (collapsed.startsWith("/") && !collapsed.startsWith("//")) {
    return trimmed;
  }
  const hasExplicitTarget = /^[a-z][a-z0-9+.-]*:/i.test(collapsed) || collapsed.startsWith("//");
  if (!hasExplicitTarget) {
    return trimmed;
  }
  try {
    const parsed = new URL(collapsed, window.location.origin);
    return SAFE_URL_PROTOCOLS.has(parsed.protocol) ? collapsed : null;
  } catch {
    return null;
  }
}

function renderInlineMarkdown(text: string) {
  return marked.parseInline(text, { async: false, breaks: true, gfm: true }) as string;
}

marked.use({
  renderer: {
    html(token) { return escapeHtml(token.text); },
    code(token) {
      return `<pre class="code-block"><code>${escapeHtml(token.text)}</code></pre>`;
    },
    link(token) {
      const href = safeMarkdownUrl(token.href);
      const label = renderInlineMarkdown(token.text);
      if (!href) return `<span>${label}</span>`;
      const title = token.title ? ` title="${escapeHtml(token.title)}"` : "";
      return `<a href="${escapeHtml(href)}"${title}>${label}</a>`;
    },
    image(token) {
      const src = safeMarkdownUrl(token.href);
      if (!src) return escapeHtml(token.text);
      const title = token.title ? ` title="${escapeHtml(token.title)}"` : "";
      return `<img src="${escapeHtml(src)}" alt="${escapeHtml(token.text)}"${title}>`;
    },
  },
});

export function MarkdownBlock({ content }: { content: string }) {
  const html = marked.parse(content || "", { async: false, breaks: true, gfm: true }) as string;
  return <div className="md" dangerouslySetInnerHTML={{ __html: html }} />;
}

import { Component, lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import type { ErrorInfo, FormEvent, ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { api, clearStoredServeToken, getStoredServeToken, isAuthError, setStoredServeToken } from "./lib/api";
import { HANDLED_EVENT_TYPES } from "./lib/chat";
import type { CliCommand } from "./types";
// Eager — core daily-use pages hit on app boot or within the first interaction.
import HomePage from "./pages/HomePage";
import AgentCockpitPage from "./pages/AgentCockpitPage";
import ChatPage from "./pages/ChatPage";
import AutopilotPage from "./pages/AutopilotPage";
// Lazy — lower-frequency pages; shaves the first-load bundle.
const WorkPage = lazy(() => import("./pages/WorkPage"));
const AgentsPage = lazy(() => import("./pages/AgentsPage"));
const SuperpowersPage = lazy(() => import("./pages/SuperpowersPage"));
const ApprovalsPage = lazy(() => import("./pages/ApprovalsPage"));
const KnowledgePage = lazy(() => import("./pages/KnowledgePage"));
const ContentPage = lazy(() => import("./pages/ContentPage"));
const WorkforcesPage = lazy(() => import("./pages/WorkforcesPage"));
const CognitionPage = lazy(() => import("./pages/CognitionPage"));
const MemoryPage = lazy(() => import("./pages/MemoryPage"));
const ContextPacksPage = lazy(() => import("./pages/ContextPacksPage"));
const CommandRunnerPage = lazy(() => import("./pages/CommandRunnerPage"));
const DiagnosticsPage = lazy(() => import("./pages/DiagnosticsPage"));
const SettingsPage = lazy(() => import("./pages/SettingsPage"));
const QualityPage = lazy(() => import("./pages/QualityPage"));
import { ToastProvider } from "./components/Toast";
import { ConnectionBadge } from "./components/ConnectionBadge";
import { NotificationsBell } from "./components/NotificationsBell";
import { NotificationsDrawer } from "./components/NotificationsDrawer";
import { OperatorPulse } from "./components/OperatorPulse";
import { KeyboardShortcutsModal } from "./components/KeyboardShortcutsModal";
import { WsProvider } from "./lib/ws-provider";
import { useHotkeys } from "./lib/useHotkeys";
import { useUiStore } from "./stores/ui-store";

type NavItem = { to: string; label: string; icon: string; shortcut?: string; external?: boolean };

const HOME_NAV_ITEM: NavItem = { to: "/", label: "Home", icon: "HM" };

const PRIMARY_NAV_ITEMS: NavItem[] = [
  { to: "/agent",          label: "Cockpit",    icon: "CP", shortcut: "1" },
  { to: "/conversations",  label: "Chat",       icon: "CH", shortcut: "2" },
  { to: "/agents",         label: "Agent Runs", icon: "AR", shortcut: "3" },
  { to: "/entities",       label: "Entities",   icon: "EN", shortcut: "4" },
  { to: "/approvals",      label: "Approvals",  icon: "AP", shortcut: "5" },
  { to: "/automations",    label: "Automations", icon: "AU", shortcut: "6" },
  { to: "/workforces",     label: "Workforces", icon: "WF" },
  { to: "/knowledge",      label: "Knowledge",  icon: "KN", shortcut: "7" },
  { to: "/content",        label: "Content",    icon: "CT", shortcut: "8" },
  { to: "/memory",         label: "Memory",     icon: "MM", shortcut: "9" },
  { to: "/quality",        label: "Quality",    icon: "QA" },
  { to: "/settings",       label: "Settings",   icon: "ST" },
];

const UTILITY_NAV_ITEMS: NavItem[] = [
  { to: "/context-packs", label: "Context Packs", icon: "CP" },
  { to: "/diagnostics", label: "Diagnostics", icon: "DX" },
  { to: "/superpowers",   label: "Superpowers", icon: "SP" },
  { to: "/cognition",     label: "Cognition", icon: "CG" },
  { to: "/runner",        label: "CLI Runner", icon: "CLI" },
  { to: "/docs-site/", label: "Docs", icon: "DOC", external: true },
];

const ALL_NAV_ITEMS: NavItem[] = [HOME_NAV_ITEM, ...PRIMARY_NAV_ITEMS, ...UTILITY_NAV_ITEMS];

const DARK_KEY = "sb_dark_v2";

function externalHref(to: string) {
  if (/^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(to)) return to;
  if (typeof window === "undefined") return to;
  return new URL(to, window.location.origin).toString();
}

function openExternalNav(to: string) {
  window.open(externalHref(to), "_blank", "noopener,noreferrer");
}

function workforceRedirectTarget(search: string) {
  const params = new URLSearchParams(search);
  const next = new URLSearchParams();
  const id = params.get("id");
  const tab = params.get("tab");
  if (id) next.set("id", id);
  if (tab) next.set("tab", tab);
  const query = next.toString();
  return `/workforces${query ? `?${query}` : ""}`;
}

function routeMatches(pathname: string, target: string) {
  if (target === "/") return pathname === "/" || pathname === "/home" || pathname === "/today";
  if (target === "/agent") return pathname === "/agent";
  if (target === "/entities") return pathname === "/entities" || pathname === "/work";
  return pathname === target || pathname.startsWith(`${target}/`);
}

function navClass(pathname: string, item: NavItem, isActive = false, base = "nav-link") {
  return `${base} ${isActive || routeMatches(pathname, item.to) ? "active" : ""}`.trim();
}

function AutomationsRoute() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  if (params.get("mode") === "workforces") {
    return <Navigate to={workforceRedirectTarget(location.search)} replace />;
  }
  return <AutopilotPage />;
}

function OperationsRoute() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  if (params.get("mode") === "workforces") {
    return <Navigate to={workforceRedirectTarget(location.search)} replace />;
  }
  return <Navigate to="/automations" replace />;
}

function AuthGate({
  message,
  pending,
  onSubmit,
}: {
  message: string;
  pending: boolean;
  onSubmit: (token: string, remember: boolean) => void;
}) {
  const [token, setToken] = useState(() => getStoredServeToken());
  const [showToken, setShowToken] = useState(false);
  const [remember, setRemember] = useState(false);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSubmit(token, remember);
  }

  return (
    <div className="auth-gate">
      <div className="auth-shell" role="main" aria-labelledby="auth-title">
        <section className="auth-intro">
          <img className="auth-logo" src="/secondbrain-logo-256.png" alt="" aria-hidden="true" />
          <div>
            <div className="auth-kicker">SecondBrain</div>
            <h1 id="auth-title">Sign in to your SecondBrain</h1>
            <p>Enter the local serve token to unlock this private workspace.</p>
          </div>
        </section>
        <form className="auth-panel" onSubmit={handleSubmit}>
          <div className="auth-field">
            <label htmlFor="serve-token">Serve token</label>
            <div className="auth-token-row">
              <input
                id="serve-token"
                autoFocus
                value={token}
                onChange={(event) => setToken(event.target.value)}
                type={showToken ? "text" : "password"}
                spellCheck={false}
                autoComplete="off"
              />
              <button
                className="btn btn-ghost btn-sm"
                type="button"
                onClick={() => setShowToken(value => !value)}
                aria-pressed={showToken}
              >
                {showToken ? "Hide" : "Show"}
              </button>
            </div>
          </div>
          <label className="auth-remember">
            <input
              type="checkbox"
              checked={remember}
              onChange={(event) => setRemember(event.target.checked)}
            />
            <span>Remember this browser</span>
          </label>
          {message && <div className="auth-error" role="alert">{message}</div>}
          <button className="btn btn-primary auth-submit" type="submit" disabled={pending}>
            {pending ? "Checking token..." : "Sign in"}
          </button>
        </form>
      </div>
    </div>
  );
}

class RouteErrorBoundary extends Component<
  { children: ReactNode; resetKey: string },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("[route-boundary]", error, info.componentStack);
  }

  componentDidUpdate(prevProps: { resetKey: string }) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="route-error">
        <div className="route-error-kicker">Surface failed</div>
        <h2>This cockpit view could not render.</h2>
        <p>{this.state.error.message || "A frontend error interrupted this route."}</p>
        <div className="route-error-actions">
          <button className="btn btn-primary" onClick={() => this.setState({ error: null })}>
            Retry
          </button>
          <Link className="btn btn-ghost" to="/">Back to Home</Link>
        </div>
      </div>
    );
  }
}

function useDarkMode() {
  const [dark, setDark] = useState(() => localStorage.getItem(DARK_KEY) !== "0");
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    localStorage.setItem(DARK_KEY, dark ? "1" : "0");
  }, [dark]);
  return [dark, setDark] as const;
}

function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const [q, setQ] = useState("");

  const schemaQuery = useQuery({
    queryKey: ["cli-schema"],
    queryFn: api.cliSchema,
    enabled: open,
  });
  const projectsQ = useQuery({ queryKey: ["projects", "palette"], queryFn: api.projects, enabled: open });
  const tasksQ = useQuery({ queryKey: ["tasks", "palette"], queryFn: () => api.tasks(), enabled: open });
  const decisionsQ = useQuery({ queryKey: ["decisions", "palette"], queryFn: () => api.decisions(), enabled: open });
  const sessionsQ = useQuery({ queryKey: ["sessions", "palette"], queryFn: api.sessions, enabled: open });
  const packsQ = useQuery({ queryKey: ["context-packs", "palette"], queryFn: api.contextPacks, enabled: open });
  const runsQ = useQuery({ queryKey: ["quality-runs", "palette"], queryFn: api.qualityRuns, enabled: open });

  const filtered = useMemo(() => {
    const commands: CliCommand[] = schemaQuery.data?.commands ?? [];
    const low = q.toLowerCase();
    const navHits = ALL_NAV_ITEMS
      .filter(i => i.label.toLowerCase().includes(low))
      .map(i => ({
      type: "nav" as const, key: i.to, label: i.label, sub: i.to, external: i.external === true,
      }));
    const entityHits = [
      ...(projectsQ.data?.projects ?? []).map(item => ({
        type: "entity" as const,
        key: `/work?tab=projects&id=${encodeURIComponent(item.project_id)}`,
        label: item.name,
        sub: `project · ${item.status}`,
      })),
      ...(tasksQ.data?.tasks ?? []).map(item => ({
        type: "entity" as const,
        key: `/work?tab=tasks&id=${encodeURIComponent(item.task_ref)}`,
        label: item.title,
        sub: `task · ${item.source} · ${item.status}`,
      })),
      ...(decisionsQ.data?.decisions ?? []).map(item => ({
        type: "entity" as const,
        key: `/work?tab=decisions&id=${encodeURIComponent(item.decision_ref)}`,
        label: item.title,
        sub: `decision · ${item.source}`,
      })),
      ...((sessionsQ.data?.sessions ?? []) as Array<Record<string, unknown>>).map(item => ({
        type: "entity" as const,
        key: `/conversations/${encodeURIComponent(String(item.session_id ?? ""))}`,
        label: String(item.title ?? item.session_id ?? "chat"),
        sub: `chat · ${String(item.provider ?? "")}`,
      })),
      ...(packsQ.data?.packs ?? []).map(item => ({
        type: "entity" as const,
        key: `/context-packs?pack=${encodeURIComponent(item.pack_id)}`,
        label: item.intent,
        sub: `context pack · ${item.pack_strategy}`,
      })),
      ...(runsQ.data?.runs ?? []).map(item => ({
        type: "entity" as const,
        key: `/quality?run=${encodeURIComponent(item.quality_run_id)}`,
        label: item.title,
        sub: `quality · ${item.status}`,
      })),
    ].filter(item => `${item.label} ${item.sub}`.toLowerCase().includes(low)).slice(0, 24);
    const cmdHits = commands.filter(c => c.path_str.toLowerCase().includes(low))
      .slice(0, 18).map(c => ({
        type: "cmd" as const, key: c.path_str, label: c.path_str, sub: c.description,
      }));
    return [...navHits, ...entityHits, ...cmdHits];
  }, [decisionsQ.data, packsQ.data, projectsQ.data, runsQ.data, schemaQuery.data, sessionsQ.data, tasksQ.data, q]);

  useEffect(() => { if (!open) setQ(""); }, [open]);

  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="palette-backdrop" onClick={onClose}>
      <div className="palette-box" onClick={e => e.stopPropagation()}>
        <input
          autoFocus
          className="palette-input"
          value={q}
          onChange={e => setQ(e.target.value)}
          placeholder="Jump to a page or run a command…"
        />
        <div className="palette-list">
          {filtered.map(item => (
            <button
              key={item.key}
              className="palette-item"
              onClick={() => {
                if (item.type === "nav" && item.external) openExternalNav(item.key);
                else if (item.type === "nav" || item.type === "entity") navigate(item.key);
                else navigate(`/runner?command=${encodeURIComponent(item.key)}`);
                onClose();
              }}
            >
              <strong>{item.label}</strong>
              <span>{item.sub}</span>
            </button>
          ))}
          {!filtered.length && (
            <div className="empty" style={{ padding: 24 }}>No results</div>
          )}
        </div>
      </div>
    </div>
  );
}

function RunDrawer() {
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["runs-drawer"], queryFn: api.runs, refetchInterval: 12000 });
  const qualityQ = useQuery({ queryKey: ["quality-runs-drawer"], queryFn: api.qualityRuns, refetchInterval: 12000 });
  const runs = qualityQ.data?.runs ?? q.data?.runs ?? [];

  return (
    <div className="run-drawer">
      <div className="run-drawer-header">
        <h3>Recent Runs</h3>
        <button className="btn btn-ghost btn-sm" onClick={() => setOpen(v => !v)}>
          {open ? "Hide" : "Show"}
        </button>
      </div>
      {open && (
        <div className="run-drawer-body">
          {runs.slice(0, 8).map((r, i) => {
            const status = String(r.status ?? "unknown");
            const cls = `badge-${status}`;
            return (
              <div key={String(r.quality_run_id ?? r.run_id ?? r.trace_id ?? i)} className="run-chip">
                <span style={{ maxWidth: 140, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {String(r.title ?? r.goal ?? r.run_id ?? r.trace_id ?? "run")}
                </span>
                <span className={`badge ${cls}`}>{status}</span>
              </div>
            );
          })}
          {!runs.length && <span className="muted" style={{ fontSize: "0.8rem" }}>No recent runs.</span>}
        </div>
      )}
    </div>
  );
}

export default function App() {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const [dark, setDark] = useDarkMode();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [authMessage, setAuthMessage] = useState("");
  const [signedOut, setSignedOut] = useState(false);
  const streamContractChecked = useRef(false);

  const bootstrapQ = useQuery({
    queryKey: ["bootstrap"],
    queryFn: api.bootstrap,
    enabled: !signedOut,
    refetchInterval: 15000,
  });

  // One-time startup: diff server's STREAM_EVENT_TYPES against what the UI handles
  useEffect(() => {
    if (!bootstrapQ.data || streamContractChecked.current) return;
    streamContractChecked.current = true;
    api.streamEvents().then(({ event_types }) => {
      const serverOnly = event_types.filter(t => !HANDLED_EVENT_TYPES.has(t));
      const clientOnly = [...HANDLED_EVENT_TYPES].filter(t => !event_types.includes(t));
      if (serverOnly.length)
        console.warn("[stream-contract] server emits types the UI doesn't handle:", serverOnly);
      if (clientOnly.length)
        console.info("[stream-contract] UI handles types the server doesn't emit:", clientOnly);
    }).catch(() => { /* server may not support the endpoint yet */ });
  }, [bootstrapQ.data]);

  useEffect(() => {
    if (bootstrapQ.data && !signedOut) setAuthMessage("");
  }, [bootstrapQ.data, signedOut]);

  async function handleAuthSubmit(rawToken: string, remember: boolean) {
    const token = setStoredServeToken(rawToken, { remember });
    if (!token) {
      setAuthMessage("Enter the serve token.");
      return;
    }
    setAuthMessage("");
    const result = await bootstrapQ.refetch();
    if (result.error && isAuthError(result.error)) {
      setAuthMessage("Token was not accepted.");
      return;
    }
    setSignedOut(false);
  }

  function handleLogout() {
    clearStoredServeToken();
    streamContractChecked.current = false;
    setPaletteOpen(false);
    setAuthMessage("Signed out. Enter your token to continue.");
    setSignedOut(true);
    queryClient.clear();
  }

  const pendingApprovals = bootstrapQ.data?.counts.pending_approvals ?? 0;
  const isChatRoute = location.pathname.startsWith("/chat") || location.pathname.startsWith("/conversations");

  // Current page label for topbar
  const pageLabel = ALL_NAV_ITEMS.find(i => routeMatches(location.pathname, i.to))?.label ?? "SecondBrain";

  // ── Keyboard shortcuts ─────────────────────────────────────────────
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const toggleNotificationsDrawer = useUiStore((s) => s.toggleNotificationsDrawer);

  // Mod-number shortcuts: ⌘1…⌘9 jump to primary nav items with a
  // shortcut attribute. Preserved so muscle-memory still works.
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      if (!mod) return;
      if (/^[1-9]$/.test(e.key)) {
        const item = [...PRIMARY_NAV_ITEMS, ...UTILITY_NAV_ITEMS].filter(row => row.shortcut)[Number(e.key) - 1];
        if (item) {
          e.preventDefault();
          if (item.external) openExternalNav(item.to);
          else navigate(item.to);
        }
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [navigate]);

  useHotkeys([
    { keys: "mod+k", label: "Open command palette", group: "Global",
      handler: () => setPaletteOpen(true) },
    { keys: "?", label: "Show keyboard shortcuts", group: "Global",
      handler: () => setShortcutsOpen(true) },
    { keys: ".", label: "Toggle notifications drawer", group: "Global",
      handler: () => toggleNotificationsDrawer() },
    { keys: "n", label: "New conversation", group: "Navigation",
      handler: () => navigate("/conversations") },
    { keys: "g t", label: "Go to Cockpit", group: "Navigation",
      handler: () => navigate("/agent") },
    { keys: "g c", label: "Go to Conversations", group: "Navigation",
      handler: () => navigate("/conversations") },
    { keys: "g o", label: "Go to Automations", group: "Navigation",
      handler: () => navigate("/automations") },
    { keys: "g w", label: "Go to Workforces", group: "Navigation",
      handler: () => navigate("/workforces") },
    { keys: "g a", label: "Go to Approvals", group: "Navigation",
      handler: () => navigate("/approvals") },
    { keys: "g k", label: "Go to Knowledge", group: "Navigation",
      handler: () => navigate("/knowledge") },
    { keys: "g e", label: "Go to Content", group: "Navigation",
      handler: () => navigate("/content") },
    { keys: "g m", label: "Go to Memory", group: "Navigation",
      handler: () => navigate("/memory") },
    { keys: "g p", label: "Go to Packs", group: "Navigation",
      handler: () => navigate("/context-packs") },
    { keys: "g s", label: "Go to Settings", group: "Navigation",
      handler: () => navigate("/settings") },
  ]);

  if (signedOut || isAuthError(bootstrapQ.error)) {
    return (
      <ToastProvider>
        <AuthGate
          message={
            authMessage ||
            (signedOut
              ? "Signed out. Enter your token to continue."
              : "Enter the token from the local serve auth file.")
          }
          pending={bootstrapQ.isFetching}
          onSubmit={handleAuthSubmit}
        />
      </ToastProvider>
    );
  }

  return (
    <ToastProvider>
      <WsProvider invalidateAllOnResume>
      <div className="shell">
        {/* ── Sidebar ── */}
        <aside className="sidebar">
          <Link className="brand" to="/" aria-label="Open SecondBrain home">
            <img className="brand-mark" src="/secondbrain-logo-256.png" alt="" aria-hidden="true" />
            <div>
              <div className="brand-name">SecondBrain</div>
              <div className="brand-sub">Cognitive OS</div>
            </div>
          </Link>

          <nav className="nav">
            {PRIMARY_NAV_ITEMS.map(item => item.external ? (
              <a
                key={item.to}
                href={externalHref(item.to)}
                target="_blank"
                rel="noopener noreferrer"
                className="nav-link"
              >
                <span className="nav-icon" aria-hidden>{item.icon}</span>
                <span className="nav-label">{item.label}</span>
                {item.shortcut && <kbd>⌘{item.shortcut}</kbd>}
              </a>
            ) : (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.to === "/agent"}
                className={({ isActive }) => navClass(location.pathname, item, isActive)}
              >
                <span className="nav-icon" aria-hidden>{item.icon}</span>
                <span className="nav-label">{item.label}</span>
                {item.to === "/approvals" && pendingApprovals > 0 && (
                  <span className="nav-badge">{pendingApprovals}</span>
                )}
                {item.shortcut && <kbd>⌘{item.shortcut}</kbd>}
              </NavLink>
            ))}
          </nav>

          <div className="sidebar-foot" style={{ marginTop: -4 }}>
            <div className="muted" style={{ fontSize: "0.72rem", textTransform: "uppercase", letterSpacing: "0.06em", padding: "0 6px" }}>
              Utilities
            </div>
            <div className="nav">
              {UTILITY_NAV_ITEMS.map(item => item.external ? (
                <a key={item.to} href={externalHref(item.to)} target="_blank" rel="noopener noreferrer" className="nav-link">
                  <span className="nav-icon" aria-hidden>{item.icon}</span>
                  <span className="nav-label">{item.label}</span>
                  {item.shortcut && <kbd>⌘{item.shortcut}</kbd>}
                </a>
              ) : (
                <NavLink
                  key={item.to}
                  to={item.to}
                  className={({ isActive }) => navClass(location.pathname, item, isActive)}
                >
                  <span className="nav-icon" aria-hidden>{item.icon}</span>
                  <span className="nav-label">{item.label}</span>
                  {item.shortcut && <kbd>⌘{item.shortcut}</kbd>}
                </NavLink>
              ))}
            </div>
          </div>

          <div className="sidebar-foot">
            <div className="sidebar-foot-row">
              <button
                className="btn btn-ghost btn-sm btn-pill"
                style={{ flex: 1 }}
                onClick={() => setPaletteOpen(true)}
              >
                ⌘K Search
              </button>
              <button
                className="btn btn-icon"
                onClick={() => setDark(d => !d)}
                title={dark ? "Light mode" : "Dark mode"}
              >
                {dark ? "☀" : "☾"}
              </button>
            </div>
            <button
              className="btn btn-ghost btn-sm btn-pill sidebar-logout"
              onClick={handleLogout}
            >
              Log out
            </button>
            <div className="sidebar-ver">
              {bootstrapQ.isError
                ? "⚠ daemon unreachable"
                : `v${bootstrapQ.data?.service.schema_version ?? "…"}`}
            </div>
          </div>
        </aside>

        {/* ── Main content ── */}
        <div className="content">
          {/* Topbar — hidden on chat (chat has its own header) */}
          {!isChatRoute && (
            <header className="topbar">
              <div className="topbar-left">
                <div className="topbar-eyebrow">SecondBrain</div>
                <div className="topbar-title">{pageLabel}</div>
              </div>
              <div className="topbar-right">
                <OperatorPulse />
                <ConnectionBadge />
                <NotificationsBell />
                <button
                  className="btn btn-ghost btn-sm"
                  aria-label="Open command palette"
                  title="Open command palette"
                  onClick={() => setPaletteOpen(true)}
                >
                  ⌘K
                </button>
                {pendingApprovals > 0 && (
                  <span className="badge badge-pending">{pendingApprovals} pending</span>
                )}
              </div>
            </header>
          )}

          {!isChatRoute && (
            <nav className="mobile-nav" aria-label="Primary cockpit sections">
              {PRIMARY_NAV_ITEMS.slice(0, 6).map(item => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  className={({ isActive }) => navClass(location.pathname, item, isActive, "mobile-nav-link")}
                >
                  <span className="mobile-nav-icon" aria-hidden>{item.icon}</span>
                  <span>{item.label}</span>
                </NavLink>
              ))}
            </nav>
          )}

          <main className={`page-content${isChatRoute ? " chat-view" : ""}`}>
            <RouteErrorBoundary resetKey={location.pathname}>
              <Suspense fallback={<div className="empty small">Loading…</div>}>
                <Routes>
                  <Route path="/" element={<HomePage />} />
                  <Route path="/home" element={<Navigate to="/" replace />} />
                  <Route path="/today" element={<Navigate to="/" replace />} />
                  <Route path="/agent" element={<AgentCockpitPage />} />
                  <Route path="/conversations" element={<ChatPage />} />
                  <Route path="/conversations/:sessionId" element={<ChatPage />} />
                  <Route path="/entities" element={<WorkPage />} />
                  <Route path="/work" element={<WorkPage />} />
                  <Route path="/autopilot" element={<AutopilotPage />} />
                  <Route path="/automations" element={<AutomationsRoute />} />
                  <Route path="/workforces" element={<WorkforcesPage />} />
                  <Route path="/agents" element={<AgentsPage />} />
                  <Route path="/superpowers" element={<SuperpowersPage />} />
                  <Route path="/approvals" element={<ApprovalsPage />} />
                  <Route path="/knowledge" element={<KnowledgePage />} />
                  <Route path="/content" element={<ContentPage />} />
                  <Route path="/cognition" element={<CognitionPage />} />
                  <Route path="/memory" element={<MemoryPage />} />
                  <Route path="/context-packs" element={<ContextPacksPage />} />
                  <Route path="/diagnostics" element={<DiagnosticsPage />} />
                  <Route path="/quality" element={<QualityPage />} />
                  <Route path="/runner" element={<CommandRunnerPage />} />
                  <Route path="/settings" element={<SettingsPage />} />

                  <Route path="/chat" element={<Navigate to="/conversations" replace />} />
                  <Route path="/chat/:sessionId" element={<ChatPage />} />
                  <Route path="/search" element={<Navigate to="/knowledge" replace />} />
                  <Route path="/packs" element={<Navigate to="/context-packs" replace />} />
                  <Route path="/wiki" element={<Navigate to="/knowledge" replace />} />
                  <Route path="/runs" element={<Navigate to="/quality" replace />} />
                  <Route path="/actions" element={<Navigate to="/approvals" replace />} />
                  <Route path="/operations" element={<OperationsRoute />} />
                </Routes>
              </Suspense>
            </RouteErrorBoundary>
          </main>

          {!isChatRoute && <RunDrawer />}
        </div>
      </div>

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
      <NotificationsDrawer />
      <KeyboardShortcutsModal open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
      </WsProvider>
    </ToastProvider>
  );
}
